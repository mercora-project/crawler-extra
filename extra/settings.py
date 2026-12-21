import os
from dotenv import load_dotenv
from extra.services.contracts import get_store_id

load_dotenv()

STORE_NAME = "extra"
BOT_NAME = "extra"

SPIDER_MODULES = ["extra.spiders"]
NEWSPIDER_MODULE = "extra.spiders"

ROBOTSTXT_OBEY = False
USER_AGENT = None
DEFAULT_REQUEST_HEADERS = {
    "Accept": "application/json, */*;q=0.8",
    "Accept-Language": "en-SA,en;q=0.9",
}

TWISTED_REACTOR = "twisted.internet.asyncioreactor.AsyncioSelectorReactor"

CURL_CFFI_IMPERSONATE = "chrome"
PROXY_ENV_VAR = "MERCORA_PROXY_SA"
PROXY_ROTATE_EVERY = 50
SESSION_WARMUP_ENABLED = False
SESSION_WARMUP_URL = None
DOWNLOAD_TIMEOUT = 20

CONCURRENT_REQUESTS = 4
CONCURRENT_REQUESTS_PER_DOMAIN = 4
DOWNLOAD_DELAY = 0.25
DOWNLOAD_DELAY_JITTER = 0.5

AUTOTHROTTLE_ENABLED = True
AUTOTHROTTLE_START_DELAY = 0.25
AUTOTHROTTLE_MAX_DELAY = 30.0
AUTOTHROTTLE_TARGET_CONCURRENCY = 4.0

RETRY_ENABLED = True
RETRY_TIMES = 4
RETRY_HTTP_CODES = [403, 429, 500, 502, 503, 504]
RETRY_BACKOFF_BASE = 2.0
RETRY_BACKOFF_MAX = 30.0

DOWNLOADER_MIDDLEWARES = {
    "scrapy.downloadermiddlewares.httpcompression.HttpCompressionMiddleware": None,
    "extra.middlewares.CurlCffiDownloaderMiddleware": 543,
}

ITEM_PIPELINES = {
    "extra.pipelines.RedisIngestionPipeline": 400,
}

SAVE_TO_REDIS = True
PUSH_TO_BACKEND_QUEUE = True
REDIS_HOST = os.getenv("REDIS_HOST", "localhost")
REDIS_PORT = int(os.getenv("REDIS_PORT", "6379"))
REDIS_DB = int(os.getenv("REDIS_DB", "0"))
REDIS_KEY_PREFIX = "mercora"
BACKEND_QUEUE_KEY = "mercora:scraped_listings_queue"

UNBXD_PAGE_SIZE = 100
UNBXD_SKU_BATCH_SIZE = 40
UNBXD_FIELDS = (
    "uniqueId,productCode,nameEn,nameAr,title,brandEn,brandAr,modelNumber,barCode,"
    "sellingPrice,price,wasPrice,currency,discount,priceValueDiscountPercentage,"
    "inStockFlag,available,isDiscontinued,comingSoon,preorder,isMarketPlaceItem,"
    "soldByFacet,offersCount,rating,numberOfReviews,condition,allCategoriesEn,"
    "categoryPath,imageUrl,productMediaUrls,productUrl,urlEn,topXClassifAttributsEn,"
    "yearOfWarranty,soldQuantity"
)

DEFAULT_COUNTRIES = ["sa"]
MAX_PAGES_PER_CATEGORY = int(os.getenv("MAX_PAGES_PER_CATEGORY", "0"))
MAX_CONSECUTIVE_EMPTY_PAGES = 2
CRAWL_SUBCATEGORIES = False
MAX_SUBCATEGORY_DEPTH = 0
QUEUE_IDLE_TIMEOUT = 0.0
DAEMON_MAX_RUNTIME_SECONDS = int(os.getenv("DAEMON_MAX_RUNTIME_SECONDS", "172800"))
DAEMON_POLL_INTERVAL_SECONDS = float(os.getenv("DAEMON_POLL_INTERVAL_SECONDS", "2.0"))
SEEN_RESET_IDLE_SECONDS = int(os.getenv("SEEN_RESET_IDLE_SECONDS", "180"))

COUNTRIES = {
    "sa": {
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
    },
    "bh": {
        "code": "bh",
        "name": "eXtra (BH)",
        "prefix": "en-bh",
        "domain": "extra.com",
        "storefront_base": "https://www.extra.com/en-bh",
        "currency": "BHD",
        "accept_language": "en-BH,en;q=0.9",
        "api_key": "72883ca2a4420a7c7ca07cefda404539",
        "site_key": "ss-unbxd-auk-extra-bahrain-en-prod11541714990628",
        "store_id": get_store_id("extra", "bh"),
    },
    "om": {
        "code": "om",
        "name": "eXtra (OM)",
        "prefix": "en-om",
        "domain": "extra.com",
        "storefront_base": "https://www.extra.com/en-om",
        "currency": "OMR",
        "accept_language": "en-OM,en;q=0.9",
        "api_key": "01964c78eef601834b169349d8ba778f",
        "site_key": "ss-unbxd-auk-extra-oman-en-prod11541714990855",
        "store_id": get_store_id("extra", "om"),
    },
}

IGNORED_BRANDS = {"generic", "unbranded", "no brand", "oem", "unknown", "other"}
CATEGORIES = {}

LOG_LEVEL = "INFO"
FEED_EXPORT_ENCODING = "utf-8"
