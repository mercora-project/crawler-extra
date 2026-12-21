import json

from scrapy.crawler import Crawler
from scrapy.http import Request, TextResponse
from scrapy.utils.project import get_project_settings

from extra.parsers import (
    UNBXD_PAGE_SIZE,
    build_unbxd_category_url,
    build_unbxd_search_url,
    calculate_page_offsets,
    extract_category_code,
    parse_unbxd_probe_total,
)
from extra.spiders.category_url_spider import CategoryUrlSpider


def test_pagination_math_and_max_pages_cap():
    offsets = calculate_page_offsets(35888, page_size=UNBXD_PAGE_SIZE)
    assert len(offsets) == 359
    assert offsets[0] == 0
    assert offsets[1] == 100
    assert offsets[-1] == 35800

    capped = calculate_page_offsets(35888, page_size=UNBXD_PAGE_SIZE, max_pages=3)
    assert capped == [0, 100, 200]
    assert calculate_page_offsets(0, page_size=UNBXD_PAGE_SIZE) == []


def test_extract_category_code_variants():
    assert extract_category_code("https://www.extra.com/en-sa/mobiles-tablets/mobiles/c/2-212-1") == "2-212-1"
    assert extract_category_code("https://www.extra.com/en-bh/appliances/c/3-101") == "3-101"
    assert extract_category_code("2-212-1") == "2-212-1"
    assert extract_category_code("https://www.extra.com/en-sa/apple-iphone/p/100462499") is None


def test_parse_unbxd_probe_total():
    assert parse_unbxd_probe_total(json.dumps({"response": {"numberOfProducts": 35888}})) == 35888
    assert parse_unbxd_probe_total("not json") == 0
    assert parse_unbxd_probe_total("") == 0


def test_country_mapping_all_and_single(monkeypatch):
    monkeypatch.setenv("SCRAPY_SETTINGS_MODULE", "extra.settings")
    settings = get_project_settings()
    crawler = Crawler(CategoryUrlSpider, settings)

    spider_default = CategoryUrlSpider.from_crawler(crawler, save_to_redis="false")
    assert [c["code"] for c in spider_default.target_countries] == ["sa"]

    spider_all = CategoryUrlSpider.from_crawler(crawler, countries="all", max_pages="2", save_to_redis="false")
    assert [c["code"] for c in spider_all.target_countries] == ["sa", "bh", "om"]

    sa = spider_all.countries_map["sa"]
    cat_url = build_unbxd_category_url(sa, "2-212-1", start=100, rows=100)
    assert "search.unbxd.io" in cat_url
    assert sa["api_key"] in cat_url
    assert sa["site_key"] in cat_url
    assert "start=100" in cat_url
    assert "categories%3A%222-212-1%22" in cat_url

    probe_req = spider_all._build_probe_request(sa, cat_code="2-212-1")
    probe_resp = TextResponse(
        url=probe_req.url,
        body=json.dumps({"response": {"numberOfProducts": 350}}),
        encoding="utf-8",
        request=probe_req,
    )
    items = list(spider_all.parse_probe(probe_resp))
    assert len(items) == 2
    assert items[0].country_code == "sa"
    assert items[0].currency == "SAR"
    assert items[0].category_id == "2-212-1"
    assert "start=0" in items[0].url
    assert "start=100" in items[1].url
    assert not hasattr(items[0], "specifications")
    assert not hasattr(items[0], "seller_name")


def test_build_unbxd_search_url_includes_expected_params(monkeypatch):
    monkeypatch.setenv("SCRAPY_SETTINGS_MODULE", "extra.settings")
    settings = get_project_settings()
    om = settings.getdict("COUNTRIES")["om"]
    url = build_unbxd_search_url(om, start=200, rows=100)
    assert om["api_key"] in url
    assert om["site_key"] in url
    assert "version=V2" in url
    assert "facet=false" in url
    assert "rows=100" in url
    assert "start=200" in url


def test_category_urls_daemon_stays_alive_and_consumes_start_url_trigger(monkeypatch):
    from unittest.mock import MagicMock
    import pytest
    from scrapy.exceptions import DontCloseSpider

    monkeypatch.setenv("SCRAPY_SETTINGS_MODULE", "extra.settings")
    settings = get_project_settings()
    crawler = Crawler(CategoryUrlSpider, settings)

    spider = CategoryUrlSpider.from_crawler(crawler, countries="bh", save_to_redis="true")
    mock_svc = MagicMock()
    mock_svc.get_start_url_key.return_value = "mercora:extra:start_url"
    mock_svc.pop_start_job.side_effect = [None, {"country": "om"}]
    spider.redis_service = mock_svc
    spider.daemon_mode = True
    spider.daemon_poll_interval = 0.0
    spider.crawler.engine = MagicMock()

    with pytest.raises(DontCloseSpider):
        spider.spider_idle()
    assert spider.crawler.engine.crawl.call_count == 0

    with pytest.raises(DontCloseSpider):
        spider.spider_idle()
    assert spider.crawler.engine.crawl.call_count == 1
    assert spider.active_job_countries == ["om"]

    one_shot_spider = CategoryUrlSpider.from_crawler(crawler, countries="bh", one_shot="true")
    assert one_shot_spider.daemon_mode is False
    assert one_shot_spider.spider_idle() is None

    dry_spider = CategoryUrlSpider.from_crawler(crawler, countries="bh", save_to_redis="false")
    assert dry_spider.daemon_mode is False
    assert dry_spider.spider_idle() is None
