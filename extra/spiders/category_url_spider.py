import logging
import time
from typing import Any, Dict, List, Optional, Tuple
import scrapy
from scrapy import signals
from scrapy.exceptions import DontCloseSpider

from extra.items import DiscoveredUrlItem
from extra.parsers import (
    UNBXD_PAGE_SIZE,
    build_unbxd_category_url,
    build_unbxd_search_url,
    calculate_page_offsets,
    extract_category_code,
    make_batch_sku,
    parse_unbxd_probe_total,
)
from extra.services.redis_service import RedisService

logger = logging.getLogger("eXtraCategoryUrlSpider")


def _parse_bool(val: Optional[str]) -> Optional[bool]:
    if val is None:
        return None
    return str(val).lower() in ("true", "1", "yes")


class CategoryUrlSpider(scrapy.Spider):
    name = "category_urls"
    allowed_domains = ["search.unbxd.io", "extra.com"]

    def __init__(
        self,
        countries: Optional[str] = None,
        categories: Optional[str] = None,
        urls: Optional[str] = None,
        max_pages: Optional[str] = None,
        save_to_redis: Optional[str] = None,
        daemon: Optional[str] = None,
        one_shot: Optional[str] = None,
        *args,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        self._countries_arg = countries
        self._categories_arg = [c.strip() for c in categories.split(",") if c.strip()] if categories else []
        self._urls_arg = [u.strip() for u in urls.split(",") if u.strip()] if urls else []
        self._max_pages_arg = int(max_pages) if max_pages is not None else None
        self.save_to_redis = _parse_bool(save_to_redis)
        self._daemon_arg = _parse_bool(daemon)
        self._one_shot_arg = bool(_parse_bool(one_shot)) if one_shot is not None else False
        self.has_initial_seed = bool(self._countries_arg or self._categories_arg or self._urls_arg)

        self.store_name = "extra"
        self.page_size = UNBXD_PAGE_SIZE
        self.max_pages: Optional[int] = None
        self._default_max_pages: Optional[int] = None
        self.daemon_mode = False
        self.daemon_max_runtime = 172800.0
        self.daemon_poll_interval = 2.0
        self.started_at = time.monotonic()
        self.active_job_countries: List[str] = []

        self.redis_host = "localhost"
        self.redis_port = 6379
        self.redis_db = 0
        self.redis_key_prefix = "mercora"
        self.redis_service: Optional[RedisService] = None

        self.countries_map: Dict[str, Dict[str, Any]] = {}
        self.target_countries: List[Dict[str, Any]] = []
        self.discovered_keys: set[str] = set()
        self.total_discovered = 0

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
        self.page_size = settings.getint("UNBXD_PAGE_SIZE", UNBXD_PAGE_SIZE)
        configured_max_pages = settings.getint("MAX_PAGES_PER_CATEGORY", 0)
        self._default_max_pages = configured_max_pages if configured_max_pages > 0 else None
        self.max_pages = self._max_pages_arg if self._max_pages_arg is not None else self._default_max_pages

        self.daemon_max_runtime = settings.getfloat("DAEMON_MAX_RUNTIME_SECONDS", 172800.0)
        self.daemon_poll_interval = settings.getfloat("DAEMON_POLL_INTERVAL_SECONDS", 2.0)

        self.redis_host = settings.get("REDIS_HOST", "localhost")
        self.redis_port = settings.getint("REDIS_PORT", 6379)
        self.redis_db = settings.getint("REDIS_DB", 0)
        prefix = settings.get("REDIS_KEY_PREFIX", "mercora")
        self.redis_key_prefix = prefix.split(":")[0] if ":" in prefix else prefix

        self.countries_map = settings.getdict("COUNTRIES")
        default_codes = settings.getlist("DEFAULT_COUNTRIES") or ["sa"]
        raw_codes = self._countries_arg.split(",") if self._countries_arg else default_codes
        selected_codes = self._expand_country_codes(raw_codes)
        self.target_countries = [self.countries_map[code] for code in selected_codes]

        if self.save_to_redis is not False:
            svc = RedisService(
                host=self.redis_host,
                port=self.redis_port,
                db=self.redis_db,
                key_prefix=self.redis_key_prefix,
            )
            if svc.is_connected():
                self.redis_service = svc

        if self.save_to_redis is False or self._one_shot_arg:
            self.daemon_mode = False
        elif self._daemon_arg is not None:
            self.daemon_mode = bool(self._daemon_arg)
        else:
            self.daemon_mode = self.redis_service is not None

    def _resolve_job(self, job: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], Optional[int], List[str]]:
        raw_countries = job.get("countries") or ([job["country"]] if job.get("country") else None)
        if raw_countries:
            codes = self._expand_country_codes([str(c) for c in raw_countries])
            countries = [self.countries_map[c] for c in codes]
        else:
            countries = list(self.target_countries)

        job_max_pages = int(job["max_pages"]) if job.get("max_pages") is not None else None
        raw_cats = job.get("categories") or []
        categories = [str(c).strip() for c in raw_cats if str(c).strip()] if isinstance(raw_cats, list) else []
        return countries, job_max_pages, categories

    def _unbxd_headers(self, country: Dict[str, Any]) -> Dict[str, str]:
        return {
            "Accept": "application/json, */*;q=0.8",
            "Accept-Language": country.get("accept_language", "en-SA,en;q=0.9"),
        }

    def _build_probe_request(self, country: Dict[str, Any], cat_code: Optional[str] = None) -> scrapy.Request:
        filter_expr = f'categories:"{cat_code}"' if cat_code else None
        probe_url = build_unbxd_search_url(
            country=country,
            start=0,
            rows=1,
            fields="uniqueId",
            filter_expr=filter_expr,
            facet=False,
        )
        return scrapy.Request(
            url=probe_url,
            callback=self.parse_probe,
            errback=self.handle_request_error,
            dont_filter=True,
            meta={
                "country": country,
                "cat_code": cat_code,
                "extra_headers": self._unbxd_headers(country),
            },
        )

    def _build_job_requests(self, countries: List[Dict[str, Any]], categories: Optional[List[str]] = None) -> List[scrapy.Request]:
        requests: List[scrapy.Request] = []
        cat_inputs = categories if categories else self._categories_arg

        for country in countries:
            if self._urls_arg:
                for u in self._urls_arg:
                    if "search.unbxd.io" in u:
                        requests.append(
                            scrapy.Request(
                                url=u,
                                callback=self.parse_direct_unbxd_url,
                                errback=self.handle_request_error,
                                dont_filter=True,
                                meta={"country": country, "extra_headers": self._unbxd_headers(country)},
                            )
                        )
                        continue
                    cat_code = extract_category_code(u)
                    if cat_code:
                        requests.append(self._build_probe_request(country, cat_code=cat_code))
                    else:
                        self.logger.warning("Skipping unrecognized URL in category_urls: %s", u)
                continue

            if cat_inputs:
                for raw_cat in cat_inputs:
                    cat_code = extract_category_code(raw_cat)
                    if cat_code:
                        requests.append(self._build_probe_request(country, cat_code=cat_code))
                    else:
                        self.logger.warning("Skipping unrecognized category code/URL: %s", raw_cat)
                continue

            requests.append(self._build_probe_request(country, cat_code=None))

        return requests

    async def start(self):
        start_key = (
            self.redis_service.get_start_url_key(self.store_name)
            if self.redis_service
            else f"mercora:{self.store_name}:start_url"
        )
        self.logger.info(
            "CategoryUrlSpider started | countries=%s | daemon=%s | Polling start_url key(s): [%s]",
            [c["code"] for c in self.target_countries],
            self.daemon_mode,
            start_key,
        )

        if self.has_initial_seed or not self.daemon_mode:
            if self.daemon_mode:
                self.active_job_countries = [c["code"] for c in self.target_countries]
            for req in self._build_job_requests(self.target_countries):
                yield req
            return

        job = self.redis_service.pop_start_job(self.store_name) if self.redis_service else None
        if job:
            countries, job_max_pages, categories = self._resolve_job(job)
            if countries:
                if job_max_pages is not None:
                    self.max_pages = job_max_pages
                self.active_job_countries = [c["code"] for c in countries]
                for req in self._build_job_requests(countries, categories=categories):
                    yield req
                return

        self.logger.info("Daemon waiting on %s...", start_key)

    def spider_idle(self, spider=None):
        if not self.daemon_mode:
            return

        if self.active_job_countries:
            self.logger.info(
                "Daemon job finished | Countries: %s | Total pages discovered: %d",
                self.active_job_countries,
                self.total_discovered,
            )
            self.discovered_keys.clear()
            self.total_discovered = 0
            self.max_pages = self._max_pages_arg if self._max_pages_arg is not None else self._default_max_pages
            if self.redis_service:
                for c_code in self.active_job_countries:
                    self.redis_service.reset_discovered_set(self.store_name, c_code)
            self.active_job_countries = []

        if (time.monotonic() - self.started_at) >= self.daemon_max_runtime:
            self.logger.info("Daemon max runtime (48h) reached. Exiting cleanly.")
            return

        job = self.redis_service.pop_start_job(self.store_name) if self.redis_service else None
        if job:
            countries, job_max_pages, categories = self._resolve_job(job)
            if countries:
                if job_max_pages is not None:
                    self.max_pages = job_max_pages
                self.active_job_countries = [c["code"] for c in countries]
                for req in self._build_job_requests(countries, categories=categories):
                    self.crawler.engine.crawl(req)
                raise DontCloseSpider

        if self.daemon_poll_interval > 0:
            time.sleep(self.daemon_poll_interval)
        raise DontCloseSpider

    def _emit_page_item(self, country: Dict[str, Any], page_url: str, label: str, cat_code: Optional[str]):
        c_code = country["code"]
        batch_sku = make_batch_sku(c_code, page_url)
        dedup_key = f"{c_code}:{batch_sku}"
        if dedup_key in self.discovered_keys:
            return None
        self.discovered_keys.add(dedup_key)
        self.total_discovered += 1
        return DiscoveredUrlItem(
            sku=batch_sku,
            url=page_url,
            title=label,
            category_id=cat_code or "catalog",
            category_name=f"eXtra {cat_code}" if cat_code else f"Full Catalog ({c_code.upper()})",
            country_code=c_code,
            country_prefix=country.get("prefix", f"en-{c_code}"),
            currency=country.get("currency", "SAR"),
            store_id=country.get("store_id"),
        )

    def parse_probe(self, response):
        country = response.meta["country"]
        cat_code = response.meta.get("cat_code")
        total = parse_unbxd_probe_total(response.text)
        offsets = calculate_page_offsets(total, page_size=self.page_size, max_pages=self.max_pages)

        self.logger.info(
            "Unbxd probe for country=%s category=%s: %d product(s) -> %d page(s) (page_size=%d, max_pages=%s)",
            country["code"],
            cat_code or "ALL",
            total,
            len(offsets),
            self.page_size,
            self.max_pages,
        )

        for offset in offsets:
            if cat_code:
                page_url = build_unbxd_category_url(country, cat_code=cat_code, start=offset, rows=self.page_size)
                label = f"eXtra {country['code'].upper()} cat={cat_code} offset={offset}"
            else:
                page_url = build_unbxd_search_url(country, start=offset, rows=self.page_size)
                label = f"eXtra {country['code'].upper()} catalog offset={offset}"

            item = self._emit_page_item(country, page_url, label, cat_code)
            if item is not None:
                yield item

    def parse_direct_unbxd_url(self, response):
        country = response.meta["country"]
        item = self._emit_page_item(
            country=country,
            page_url=response.url,
            label=f"eXtra {country['code'].upper()} direct Unbxd URL",
            cat_code=None,
        )
        if item is not None:
            yield item

    def handle_request_error(self, failure):
        self.logger.error("Request failed (%s): %s", failure.request.url, failure.value)
