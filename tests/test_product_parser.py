import json

from scrapy.crawler import Crawler
from scrapy.http import Request, TextResponse
from scrapy.utils.project import get_project_settings

from extra.parsers import (
    extract_country_and_sku_from_url,
    extract_valid_gtin,
    normalize_image_url,
    parse_unbxd_bool,
    parse_unbxd_product,
    parse_unbxd_response,
)
from extra.services.contracts import ProductDetail, ScrapedListingRecord, get_store_id
from extra.spiders.product_spider import ProductSpider


SA_COUNTRY = {
    "code": "sa",
    "storefront_base": "https://www.extra.com/en-sa",
    "currency": "SAR",
    "api_key": "21705619e273429e5767eea44ccb1ad5",
    "site_key": "ss-unbxd-auk-extra-saudi-en-prod11541714990488",
    "store_id": get_store_id("extra", "sa"),
}

BH_COUNTRY = {
    "code": "bh",
    "storefront_base": "https://www.extra.com/en-bh",
    "currency": "BHD",
    "api_key": "72883ca2a4420a7c7ca07cefda404539",
    "site_key": "ss-unbxd-auk-extra-bahrain-en-prod11541714990628",
    "store_id": get_store_id("extra", "bh"),
}

OM_COUNTRY = {
    "code": "om",
    "storefront_base": "https://www.extra.com/en-om",
    "currency": "OMR",
    "api_key": "01964c78eef601834b169349d8ba778f",
    "site_key": "ss-unbxd-auk-extra-oman-en-prod11541714990855",
    "store_id": get_store_id("extra", "om"),
}


def test_parse_unbxd_bool():
    assert parse_unbxd_bool("true") is True
    assert parse_unbxd_bool("TRUE") is True
    assert parse_unbxd_bool(True) is True
    assert parse_unbxd_bool("false") is False
    assert parse_unbxd_bool("FALSE") is False
    assert parse_unbxd_bool(False) is False
    assert parse_unbxd_bool(None) is False


def test_extract_valid_gtin_filters_internal_and_invalid():
    assert extract_valid_gtin(["1234562769142", "195950638318"]) == "195950638318"
    assert extract_valid_gtin(["6942138948646", "94213894864"]) == "6942138948646"
    assert extract_valid_gtin(["1234563181492"]) is None
    assert extract_valid_gtin(["0000000000000"]) is None
    assert extract_valid_gtin(["195950638319"]) is None  # bad check digit
    assert extract_valid_gtin("195951410685") == "195951410685"


def test_parse_1p_sa_iphone():
    doc = {
        "productCode": "100462499",
        "nameEn": "Apple iPhone 17 Pro Max, 256GB, Cosmic Orange",
        "nameAr": "آبل ايفون 17 برو ماكس",
        "brandEn": "apple",
        "modelNumber": "MFYA4AH/A",
        "barCode": ["1234562769142", "195950638318"],
        "price": 4999,
        "sellingPrice": 5699,
        "wasPrice": 5699,
        "currency": "SAR",
        "inStockFlag": "true",
        "available": "true",
        "isDiscontinued": "false",
        "isMarketPlaceItem": "false",
        "soldByFacet": ["OPERATOR"],
        "rating": 4.8,
        "numberOfReviews": 120,
        "condition": "NEW",
        "allCategoriesEn": ["Mobiles & Tablets", "Mobiles"],
        "imageUrl": "//media.extra.com/i/aurora/100462499_1",
        "productMediaUrls": ["//media.extra.com/i/aurora/100462499_2"],
        "urlEn": "/mobiles-tablets/mobiles/apple-iphone-17-pro-max/p/100462499",
        "yearOfWarranty": "2",
        "offersCount": 1,
    }
    item = parse_unbxd_product(doc, country=SA_COUNTRY)
    assert item is not None
    assert item["sku"] == "100462499"
    assert item["brand"] == "Apple"
    assert item["model_number"] == "MFYA4AH/A"
    assert item["current_price"] == 4999.0
    assert item["original_price"] == 5699.0
    assert item["currency"] == "SAR"
    assert item["in_stock"] is True
    assert item["seller_name"] == "eXtra"
    assert item["images"] == [
        "https://media.extra.com/i/aurora/100462499_1",
        "https://media.extra.com/i/aurora/100462499_2",
    ]
    assert item["url"] == "https://www.extra.com/en-sa/mobiles-tablets/mobiles/apple-iphone-17-pro-max/p/100462499/"

    attrs = json.loads(item["raw_attributes_json"])
    assert attrs["gtin"] == "195950638318"
    assert attrs["ean_or_upc"] == "195950638318"
    assert attrs["mpn"] == "MFYA4AH/A"
    assert attrs["is_first_party"] is True
    assert attrs["is_marketplace"] is False
    assert attrs["condition"] == "New"
    assert attrs["price_source"] == "unbxd"
    assert attrs["year_of_warranty"] == "2"

    record = ScrapedListingRecord.from_product_detail(ProductDetail(**item)).to_backend_dict()
    assert record["StoreId"] == SA_COUNTRY["store_id"]
    assert record["StoreSku"] == "100462499"
    assert record["CurrentPrice"] == 4999.0
    assert record["OriginalPrice"] == 5699.0
    assert record["InStock"] is True
    assert record["Currency"] == "SAR"


def test_parse_3p_marketplace_discounted():
    doc = {
        "uniqueId": "200123456",
        "nameEn": "Bestway Queen Airbed with Built-in Pump",
        "brandEn": "Bestway",
        "barCode": ["6942138948646", "94213894864"],
        "sellingPrice": 619,
        "price": 360,
        "wasPrice": 447,
        "currency": "SAR",
        "inStockFlag": "true",
        "isMarketPlaceItem": "true",
        "soldByFacet": ["MARKETPLACE"],
        "productUrl": "https://www.extra.com/en-sa/bestway-airbed/p/200123456",
    }
    item = parse_unbxd_product(doc, country=SA_COUNTRY)
    assert item is not None
    assert item["current_price"] == 360.0
    assert item["original_price"] == 447.0
    assert item["seller_name"] == "eXtra Marketplace"
    attrs = json.loads(item["raw_attributes_json"])
    assert attrs["gtin"] == "6942138948646"
    assert attrs["is_first_party"] is False
    assert attrs["is_marketplace"] is True


def test_parse_oos_ignores_available_true():
    doc = {
        "productCode": "100999999",
        "nameEn": "Out of Stock Gadget",
        "price": 199,
        "inStockFlag": "false",
        "available": "true",
        "isDiscontinued": "false",
    }
    item = parse_unbxd_product(doc, country=SA_COUNTRY)
    assert item is not None
    assert item["in_stock"] is False


def test_parse_bh_and_om_decimal_precision():
    bh_doc = {
        "productCode": "100470788",
        "nameEn": "BH Sample Device",
        "price": 79.9,
        "wasPrice": 554.99,
        "currency": "BHD",
        "inStockFlag": True,
        "imageUrl": "//media.extra.com/i/aurora/100470788_1",
    }
    bh_item = parse_unbxd_product(bh_doc, country=BH_COUNTRY)
    assert bh_item is not None
    assert bh_item["current_price"] == 79.9
    assert bh_item["original_price"] == 554.99
    assert bh_item["currency"] == "BHD"
    assert bh_item["images"] == ["https://media.extra.com/i/aurora/100470788_1"]

    om_doc = {
        "productCode": "100462499",
        "nameEn": "OM Sample Phone",
        "price": 459,
        "wasPrice": 553.65,
        "currency": "OMR",
        "inStockFlag": True,
    }
    om_item = parse_unbxd_product(om_doc, country=OM_COUNTRY)
    assert om_item is not None
    assert om_item["current_price"] == 459.0
    assert om_item["original_price"] == 553.65
    assert om_item["currency"] == "OMR"


def test_normalize_image_url_and_pdp_url_extraction():
    assert normalize_image_url("//media.extra.com/i/a.jpg") == "https://media.extra.com/i/a.jpg"
    assert normalize_image_url("http://media.extra.com/i/a.jpg") == "https://media.extra.com/i/a.jpg"
    assert extract_country_and_sku_from_url("https://www.extra.com/en-sa/apple/p/100528788") == ("sa", "100528788")
    assert extract_country_and_sku_from_url("https://www.extra.com/en-om/sony/p/100462499") == ("om", "100462499")


def test_targeted_sku_and_url_request_builder(monkeypatch):
    monkeypatch.setenv("SCRAPY_SETTINGS_MODULE", "extra.settings")
    settings = get_project_settings()
    crawler = Crawler(ProductSpider, settings)

    spider = ProductSpider.from_crawler(
        crawler,
        countries="sa",
        skus="100528788,100462499",
        urls="https://www.extra.com/en-bh/some-item/p/100470788",
        save_to_redis="false",
    )
    targets = spider._load_direct_targets()
    assert len(targets) == 2
    assert "uniqueId%3A%28100528788+OR+100462499%29" in targets[0]["url"]
    assert targets[0]["country_code"] == "sa"
    assert "uniqueId%3A%28100470788%29" in targets[1]["url"]
    assert targets[1]["country_code"] == "bh"

    payload = {
        "response": {
            "products": [
                {"productCode": "100462499", "nameEn": "Phone A", "price": 4999, "inStockFlag": "true"},
                {"productCode": "100462499", "nameEn": "Phone A Dup", "price": 4999, "inStockFlag": "true"},
            ]
        }
    }
    req = Request(url=targets[0]["url"], meta={"country": SA_COUNTRY})
    resp = TextResponse(url=req.url, body=json.dumps(payload), encoding="utf-8", request=req)
    yielded = list(spider.parse_pdp(resp))
    assert len(yielded) == 1
    assert yielded[0].sku == "100462499"
    assert parse_unbxd_response("bad json", country=SA_COUNTRY) == []


def test_category_path_beats_unordered_all_categories_en():
    doc = {
        "productCode": "100462499",
        "nameEn": "Apple iPhone 17 Pro Max",
        "price": 4999,
        "inStockFlag": "true",
        "allCategoriesEn": ["Mobiles", "Mobiles & Tablets", "Smartphone"],
        "categoryPath": [
            "Mobiles & Tablets",
            "Mobiles & Tablets>Mobiles",
            "Mobiles & Tablets>Mobiles>Smartphone",
        ],
    }
    item = parse_unbxd_product(doc, country=SA_COUNTRY)
    assert item is not None
    attrs = json.loads(item["raw_attributes_json"])
    assert attrs["breadcrumbs"] == ["Mobiles & Tablets", "Mobiles", "Smartphone"]
    assert attrs["category_path"] == "Mobiles & Tablets > Mobiles > Smartphone"


def test_extra_loop_b_storefront_url_and_model_number_validation(monkeypatch):
    doc = {
        "productCode": "100462499",
        "nameEn": "Sony WH-1000XM5 Wireless Headphones",
        "brandEn": "Sony",
        "modelNumber": "N/A",
        "price": 1299,
        "inStockFlag": "true",
    }
    item = parse_unbxd_product(doc, country=SA_COUNTRY)
    assert item is not None
    assert item["model_number"] == "WH-1000XM5"

    monkeypatch.setenv("SCRAPY_SETTINGS_MODULE", "extra.settings")
    settings = get_project_settings()
    crawler = Crawler(ProductSpider, settings)
    spider = ProductSpider.from_crawler(crawler, countries="sa", save_to_redis="false")
    req = spider._make_pdp_request({"sku": "batch:sa:abc", "url": "https://www.extra.com/en-bh/some-item/p/100470788", "country_code": "sa"})
    assert req is not None
    assert "search.unbxd.io" in req.url
    assert "100470788" in req.url
    assert req.meta["country"]["code"] == "bh"
