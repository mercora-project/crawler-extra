import logging
import time
from typing import Any, Dict, List, Optional
import scrapy
from scrapy import signals
from scrapy.exceptions import DontCloseSpider
from scrapy.spidermiddlewares.httperror import HttpError

from extra.items import ProductDetailItem
from extra.parsers import (
    UNBXD_SKU_BATCH_SIZE,
    build_unbxd_sku_batch_url,
    chunk_skus,
    extract_country_and_sku_from_url,
    make_batch_sku,
    parse_unbxd_response,
)
from extra.services.contracts import get_store_id
from extra.services.redis_service import RedisService

logger = logging.getLogger("eXtraProductSpider")

REDIS_BATCH_SIZE = 4


def _parse_bool(val: Optional[str]) -> Optional[bool]:
    if val is None:
        return None
    return str(val).lower() in ("true", "1", "yes")


class ProductSpider(scrapy.Spider):
    name = "products"
    allowed_domains = ["search.unbxd.io", "extra.com"]

    def __init__(
        self,
        countries: Optional[str] = None,
        sku: Optional[str] = None,
        skus: Optional[str] = None,
        url: Optional[str] = None,
        urls: Optional[str] = None,
        limit: Optional[str] = None,
        max_items: Optional[str] = None,
        idle_timeout: Optional[str] = None,
        save_to_redis: Optional[str] = None,
        push_to_backend_queue: Optional[str] = None,
        daemon: Optional[str] = None,
        *args,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        self._countries_arg = countries

        raw_skus: List[str] = []
        for raw_group in (sku, skus):
            if raw_group:
                for token in str(raw_group).split(","):
                    cleaned = token.strip()
                    if cleaned and cleaned not in raw_skus:
                        raw_skus.append(cleaned)
        self.skus_list = raw_skus

        raw_urls: List[str] = []
        for raw_group in (url, urls):
            if raw_group:
                for token in str(raw_group).split(","):
                    cleaned = token.strip()
                    if cleaned and cleaned not in raw_urls:
                        raw_urls.append(cleaned)
        self.urls_list = raw_urls

        effective_limit = limit if limit is not None else max_items
        self.max_items = int(effective_limit) if effective_limit is not None else None
        self._idle_timeout_arg = float(idle_timeout) if idle_timeout is not None else None
        self.save_to_redis = _parse_bool(save_to_redis)
        self.push_to_backend_queue = _parse_bool(push_to_backend_queue)
        self._daemon_arg = _parse_bool(daemon)

        self.store_name = "extra"
        self.sku_batch_size = UNBXD_SKU_BATCH_SIZE
        self.direct_mode = bool(self.skus_list or self.urls_list)
        self.idle_timeout = 0.0
        self.daemon_mode = False
        self.daemon_max_runtime = 172800.0
        self.daemon_poll_interval = 2.0
        self.seen_reset_idle_seconds = 180.0
        self.started_at = time.monotonic()
        self.seen_reset_done = False

        self.redis_host = "localhost"
        self.redis_port = 6379
        self.redis_db = 0
        self.redis_key_prefix = "mercora"
        self.effective_save_to_redis = True

        self.countries_map: Dict[str, Dict[str, Any]] = {}
        self.target_countries: Dict[str, Dict[str, Any]] = {}
        self.default_country: Dict[str, Any] = {
            "code": "sa",
            "name": "eXtra (SA)",
            "prefix": "en-sa",
            "domain": "extra.com",
            "storefront_base": "https://www.extra.com/en-sa",
            "currency": "SAR",
            "accept_language": "en-SA,en;q=0.9",
            "api_key": "21705619e273429e5767eea44ccb1ad5",
            "site_key": "ss-unbxd-auk-extra-saudi-en-prod11541714990488",
            "store_id": get_store_id("extra", "sa"),
        }

        self.redis_service: Optional[RedisService] = None
        self.streaming_redis = False
        self.scheduled_count = 0
        self.seen_skus: set[str] = set()
        self.seen_keys: set[tuple[str, str]] = set()
        self.emitted_keys: set[tuple[str, str]] = set()
        self.idle_since: Optional[float] = None

    @classmethod
    def from_crawler(cls, crawler, *args, **kwargs):
        spider = super().from_crawler(crawler, *args, **kwargs)
        spider._init_from_settings(crawler.settings)
        crawler.signals.connect(spider.spider_idle, signal=signals.spider_idle)
        return spider

    def _expand_country_codes(self, raw_codes: List[str]) -> List[str]:
        expanded: List[str] = []
        for raw in raw_codes:
            code = raw.strip().lower()
            if not code:
                continue
            if code == "all":
                for k in self.countries_map:
                    if k not in expanded:
                        expanded.append(k)
            elif code in self.countries_map and code not in expanded:
                expanded.append(code)
        return expanded

    def _init_from_settings(self, settings) -> None:
        self.store_name = settings.get("STORE_NAME", "extra")
        self.sku_batch_size = max(1, min(settings.getint("UNBXD_SKU_BATCH_SIZE", UNBXD_SKU_BATCH_SIZE), UNBXD_SKU_BATCH_SIZE))
        self.idle_timeout = (
            self._idle_timeout_arg
            if self._idle_timeout_arg is not None
            else settings.getfloat("QUEUE_IDLE_TIMEOUT", 0.0)
        )
        self.daemon_max_runtime = settings.getfloat("DAEMON_MAX_RUNTIME_SECONDS", 172800.0)
        self.daemon_poll_interval = settings.getfloat("DAEMON_POLL_INTERVAL_SECONDS", 2.0)
        self.seen_reset_idle_seconds = settings.getfloat("SEEN_RESET_IDLE_SECONDS", 180.0)

        if self._daemon_arg is not None:
            self.daemon_mode = bool(self._daemon_arg) and (not self.direct_mode)
        else:
            self.daemon_mode = (not self.direct_mode) and (self.max_items is None)

        self.redis_host = settings.get("REDIS_HOST", "localhost")
        self.redis_port = settings.getint("REDIS_PORT", 6379)
        self.redis_db = settings.getint("REDIS_DB", 0)
        self.redis_key_prefix = settings.get("REDIS_KEY_PREFIX", "mercora")
        self.effective_save_to_redis = (
            self.save_to_redis
            if self.save_to_redis is not None
            else settings.getbool("SAVE_TO_REDIS", True)
        )

        self.countries_map = settings.getdict("COUNTRIES")
        default_codes = settings.getlist("DEFAULT_COUNTRIES") or ["sa"]
        raw_codes = self._countries_arg.split(",") if self._countries_arg else default_codes
        selected_codes = self._expand_country_codes(raw_codes)
        self.target_countries = {code: self.countries_map[code] for code in selected_codes}
        if self.target_countries:
            self.default_country = next(iter(self.target_countries.values()))

    def _get_redis_service(self) -> Optional[RedisService]:
        if self.redis_service is None:
            key_root = self.redis_key_prefix.split(":")[0] if ":" in self.redis_key_prefix else self.redis_key_prefix
            svc = RedisService(
                host=self.redis_host,
                port=self.redis_port,
                db=self.redis_db,
                key_prefix=key_root,
            )
            if svc.is_connected():
                self.redis_service = svc
        return self.redis_service

    def _unbxd_headers(self, country: Dict[str, Any]) -> Dict[str, str]:
        return {
            "Accept": "application/json, */*;q=0.8",
            "Accept-Language": country.get("accept_language", "en-SA,en;q=0.9"),
        }

    def _make_pdp_request(self, target: Dict[str, Any]) -> Optional[scrapy.Request]:
        c_code = str(target.get("country_code") or self.default_country.get("code", "sa")).strip().lower()
        country = self.target_countries.get(c_code) or self.countries_map.get(c_code) or self.default_country

        raw_url = str(target.get("url") or "").strip()
        target_url = raw_url if "search.unbxd.io" in raw_url else ""
        if not target_url:
            raw_sku = str(target.get("sku") or "").strip()
            sku_list: List[str] = []
            if raw_sku and not raw_sku.startswith("batch:"):
                sku_list = [s.strip() for s in raw_sku.split(",") if s.strip()]
            elif raw_url:
                detected_country, detected_sku = extract_country_and_sku_from_url(raw_url)
                if detected_country and detected_country in self.countries_map:
                    c_code = detected_country
                    country = self.countries_map[c_code]
                if detected_sku:
                    sku_list = [detected_sku]
            if not sku_list:
                self.logger.warning("Could not resolve eXtra Unbxd API URL from target: %s", target)
                return None
            target_url = build_unbxd_sku_batch_url(country, sku_list)

        category = None
        if target.get("category_id") or target.get("category_name"):
            category = {"id": target.get("category_id", ""), "name": target.get("category_name", "")}

        return scrapy.Request(
            url=target_url,
            callback=self.parse_pdp,
            errback=self.handle_request_error,
            dont_filter=True,
            meta={
                "sku": target.get("sku") or "",
                "country": country,
                "category": category,
                "extra_headers": self._unbxd_headers(country),
            },
        )

    def _load_direct_targets(self) -> List[Dict[str, Any]]:
        targets: List[Dict[str, Any]] = []
        default_code = str(self.default_country.get("code", "sa")).strip().lower()

        if self.skus_list:
            for c_code in (self.target_countries or {default_code: self.default_country}):
                country = self.target_countries.get(c_code) or self.default_country
                for chunk in chunk_skus(self.skus_list, batch_size=self.sku_batch_size):
                    batch_sku = make_batch_sku(c_code, ",".join(chunk))
                    if (c_code, batch_sku) in self.seen_keys:
                        continue
                    self.seen_keys.add((c_code, batch_sku))
                    targets.append(
                        {
                            "sku": batch_sku,
                            "url": build_unbxd_sku_batch_url(country, chunk),
                            "country_code": c_code,
                        }
                    )

        skus_by_country: Dict[str, List[str]] = {}
        for raw_url in self.urls_list:
            if "search.unbxd.io" in raw_url:
                targets.append({"sku": make_batch_sku(default_code, raw_url), "url": raw_url, "country_code": default_code})
                continue
            detected_country, detected_sku = extract_country_and_sku_from_url(raw_url)
            c_code = detected_country or default_code
            if detected_sku:
                skus_by_country.setdefault(c_code, []).append(detected_sku)
            else:
                self.logger.warning("Could not extract SKU from URL: %s", raw_url)

        for c_code, sku_group in skus_by_country.items():
            country = self.countries_map.get(c_code) or self.default_country
            for chunk in chunk_skus(sku_group, batch_size=self.sku_batch_size):
                batch_sku = make_batch_sku(c_code, ",".join(chunk))
                targets.append(
                    {
                        "sku": batch_sku,
                        "url": build_unbxd_sku_batch_url(country, chunk),
                        "country_code": c_code,
                    }
                )

        return targets

    def _pop_redis_batch(self) -> List[Dict[str, Any]]:
        svc = self._get_redis_service()
        if not svc:
            return []

        remaining = (self.max_items - self.scheduled_count) if self.max_items is not None else REDIS_BATCH_SIZE
        if remaining <= 0:
            return []

        batch_limit = min(REDIS_BATCH_SIZE, remaining)
        targets: List[Dict[str, Any]] = []
        max_pops = batch_limit * 4
        pops = 0
        for c_code in self.target_countries:
            while len(targets) < batch_limit and pops < max_pops:
                popped = svc.pop_crawl_targets(self.store_name, c_code, batch_size=batch_limit - len(targets))
                if not popped:
                    break
                pops += len(popped)
                for item in popped:
                    sku = (item.get("sku") or "").strip()
                    item_country = (item.get("country_code") or c_code).strip().lower()
                    if sku and (
                        (item_country, sku) in self.seen_keys
                        or svc.is_crawled(self.store_name, item_country, sku)
                    ):
                        continue
                    if sku:
                        self.seen_skus.add(sku)
                        self.seen_keys.add((item_country, sku))
                    targets.append(item)
        return targets

    async def start(self):
        key_root = self.redis_key_prefix.split(":")[0] if ":" in self.redis_key_prefix else self.redis_key_prefix
        queue_keys = [
            f"{key_root}:{self.store_name}:{c_code}:urls_to_crawl"
            for c_code in self.target_countries
        ]
        self.logger.info(
            "ProductSpider started | countries=%s | daemon=%s | Polling urls_to_crawl key(s): %s",
            list(self.target_countries.keys()),
            self.daemon_mode,
            queue_keys,
        )

        if self.direct_mode:
            for target in self._load_direct_targets():
                if self.max_items is not None and self.scheduled_count >= self.max_items:
                    break
                req = self._make_pdp_request(target)
                if req:
                    self.scheduled_count += 1
                    yield req
            return

        svc = self._get_redis_service()
        if not svc:
            self.logger.warning("No direct SKUs/URLs provided and Redis is unavailable. Exiting.")
            return

        self.streaming_redis = True
        for target in self._pop_redis_batch():
            req = self._make_pdp_request(target)
            if req:
                self.scheduled_count += 1
                yield req

    def spider_idle(self, spider=None):
        if not self.streaming_redis:
            return
        if self.max_items is not None and self.scheduled_count >= self.max_items:
            return

        batch = self._pop_redis_batch()
        if batch:
            self.idle_since = None
            self.seen_reset_done = False
            for target in batch:
                req = self._make_pdp_request(target)
                if req:
                    self.scheduled_count += 1
                    self.crawler.engine.crawl(req)
            raise DontCloseSpider

        if self.idle_since is None:
            self.idle_since = time.monotonic()

        if not self.daemon_mode:
            if self.idle_timeout > 0:
                if (time.monotonic() - self.idle_since) < self.idle_timeout:
                    if self.daemon_poll_interval > 0:
                        time.sleep(min(self.daemon_poll_interval, self.idle_timeout))
                    raise DontCloseSpider
            self.logger.info("Queue empty; closing ProductSpider.")
            return

        if not self.seen_reset_done and (time.monotonic() - self.idle_since) >= self.seen_reset_idle_seconds:
            self.seen_skus.clear()
            self.seen_keys.clear()
            self.emitted_keys.clear()
            svc = self._get_redis_service()
            if svc:
                for c_code in self.target_countries:
                    svc.reset_crawled_set(self.store_name, c_code)
            self.seen_reset_done = True
            self.logger.info(
                "Idle for %ds; reset seen/crawled memory in Redis and RAM.",
                int(self.seen_reset_idle_seconds),
            )

        if (time.monotonic() - self.started_at) >= self.daemon_max_runtime:
            self.logger.info("Daemon max runtime (48h) reached. Exiting cleanly.")
            return

        if self.daemon_poll_interval > 0:
            time.sleep(self.daemon_poll_interval)
        raise DontCloseSpider

    def parse_pdp(self, response):
        country = response.meta["country"]
        category = response.meta.get("category")
        c_code = country["code"]

        for parsed in parse_unbxd_response(response.text, country=country, category=category):
            dedup_key = (c_code, parsed["sku"])
            if dedup_key in self.emitted_keys:
                continue
            self.emitted_keys.add(dedup_key)
            yield ProductDetailItem(**parsed)

    def handle_request_error(self, failure):
        if failure.check(HttpError):
            response = failure.value.response
            self.logger.error(
                "Request failed (status=%s, url=%s): %s",
                response.status,
                response.url,
                failure.value,
            )
            return
        self.logger.error("Request failed (%s): %s", failure.request.url, failure.value)
