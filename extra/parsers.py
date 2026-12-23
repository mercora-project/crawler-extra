from datetime import datetime, timezone
import hashlib
import json
import logging
import math
import re
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlencode

from extra.services.contracts import get_store_id
from extra.services.tools import (
    calculate_discount_percent,
    canonicalize_url,
    clean_title,
    extract_model_and_mpn,
    normalize_brand,
    normalize_specs,
    parse_price,
    validate_gtin,
)

logger = logging.getLogger("ExtraParsers")

UNBXD_BASE_URL = "https://search.unbxd.io"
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

GTIN_LENGTH_PRIORITY = (13, 12, 14, 8)
IGNORED_BRAND_VALUES = {"generic", "unbranded", "no brand", "oem", "unknown", "other", "n/a", "none"}

CATEGORY_URL_RE = re.compile(r"/c/([A-Za-z0-9_-]+)")
RAW_CATEGORY_CODE_RE = re.compile(r"^[0-9]+(?:-[0-9A-Za-z]+)*$")
PDP_URL_RE = re.compile(r"/en-(sa|bh|om)/.*?/p/(\d+)", re.IGNORECASE)
COUNTRY_PREFIX_RE = re.compile(r"/en-(sa|bh|om)(?:/|$)", re.IGNORECASE)


def parse_unbxd_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    if isinstance(value, (int, float)):
        return value != 0
    text = str(value).strip().lower()
    if text in ("true", "1", "yes", "y"):
        return True
    if text in ("false", "0", "no", "n", ""):
        return False
    return False


def extract_valid_gtin(raw_barcodes: Any) -> Optional[str]:
    if raw_barcodes is None:
        return None
    if isinstance(raw_barcodes, str):
        candidates = [raw_barcodes]
    elif isinstance(raw_barcodes, (list, tuple, set)):
        candidates = list(raw_barcodes)
    else:
        candidates = [raw_barcodes]

    valid_by_length: Dict[int, List[str]] = {length: [] for length in GTIN_LENGTH_PRIORITY}
    for cand in candidates:
        if cand is None:
            continue
        digits = re.sub(r"\D", "", str(cand))
        if len(digits) not in GTIN_LENGTH_PRIORITY:
            continue
        if digits.startswith("123456"):
            continue
        if len(set(digits)) <= 1:
            continue
        if not validate_gtin(digits):
            continue
        valid_by_length[len(digits)].append(digits)

    for length in GTIN_LENGTH_PRIORITY:
        if valid_by_length[length]:
            return valid_by_length[length][0]
    return None


def normalize_image_url(raw: Any) -> Optional[str]:
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    if text.startswith("//"):
        return f"https:{text}"
    if text.startswith("http://"):
        return "https://" + text[len("http://") :]
    if text.startswith("https://"):
        return text
    if text.startswith("/"):
        return f"https://media.extra.com{text}"
    return text


def _extract_images(doc: Dict[str, Any]) -> List[str]:
    urls: List[str] = []
    seen = set()

    def _add(val: Any) -> None:
        norm = normalize_image_url(val)
        if norm and norm not in seen:
            seen.add(norm)
            urls.append(norm)

    primary = doc.get("imageUrl")
    if isinstance(primary, list):
        for entry in primary:
            _add(entry)
    else:
        _add(primary)

    media = doc.get("productMediaUrls")
    if isinstance(media, list):
        for entry in media:
            if isinstance(entry, dict):
                _add(entry.get("url") or entry.get("src") or entry.get("imageUrl"))
            else:
                _add(entry)
    elif isinstance(media, str):
        _add(media)

    return urls


def _first_str(val: Any) -> Optional[str]:
    if isinstance(val, list):
        for item in val:
            if item is not None and str(item).strip():
                return str(item).strip()
        return None
    if val is None:
        return None
    text = str(val).strip()
    return text or None


def _extract_brand(doc: Dict[str, Any]) -> Optional[str]:
    for key in ("brandEn", "brand", "brandAr"):
        raw = _first_str(doc.get(key))
        if not raw or raw.isdigit() or raw.lower() in IGNORED_BRAND_VALUES:
            continue
        return normalize_brand(raw)
    return None


def _extract_prices(doc: Dict[str, Any]) -> Tuple[Optional[float], Optional[float]]:
    price_val = parse_price(doc.get("price"))
    selling_val = parse_price(doc.get("sellingPrice"))
    was_val = parse_price(doc.get("wasPrice"))

    current_price: Optional[float] = None
    if price_val is not None and price_val > 0:
        current_price = price_val
    elif selling_val is not None and selling_val > 0:
        current_price = selling_val

    original_price: Optional[float] = None
    if current_price is not None:
        if was_val is not None and was_val > current_price:
            original_price = was_val
        elif selling_val is not None and selling_val > current_price:
            original_price = selling_val

    return current_price, original_price


def _extract_in_stock(doc: Dict[str, Any]) -> bool:
    is_discontinued = parse_unbxd_bool(doc.get("isDiscontinued"))
    if "inStockFlag" in doc and doc.get("inStockFlag") is not None:
        return parse_unbxd_bool(doc.get("inStockFlag")) and not is_discontinued
    return parse_unbxd_bool(doc.get("available")) and not is_discontinued


def _extract_seller(doc: Dict[str, Any]) -> Tuple[bool, str]:
    is_marketplace = parse_unbxd_bool(doc.get("isMarketPlaceItem"))
    raw_sold_by = doc.get("soldByFacet") or []
    if isinstance(raw_sold_by, str):
        sold_by = {raw_sold_by.strip().upper()}
    else:
        sold_by = {str(x).strip().upper() for x in raw_sold_by if x is not None}

    if is_marketplace or ("MARKETPLACE" in sold_by and "OPERATOR" not in sold_by):
        return False, "eXtra Marketplace"
    return True, "eXtra"


def _extract_breadcrumbs(doc: Dict[str, Any]) -> List[str]:
    cat_path = doc.get("categoryPath")
    if isinstance(cat_path, list) and cat_path:
        candidates = [str(c).strip() for c in cat_path if c is not None and str(c).strip()]
        if candidates:
            deepest = max(candidates, key=lambda s: (s.count(">"), len(s)))
            parts = [part.strip() for part in deepest.split(">") if part.strip()]
            if parts:
                return parts
    elif isinstance(cat_path, str) and cat_path.strip():
        parts = [part.strip() for part in cat_path.split(">") if part.strip()]
        if parts:
            return parts

    all_cats = doc.get("allCategoriesEn")
    if isinstance(all_cats, list) and all_cats:
        cleaned = [str(c).strip() for c in all_cats if c is not None and str(c).strip()]
        if cleaned:
            return cleaned

    return []


def _parse_top_specs(raw: Any) -> Dict[str, str]:
    if not raw:
        return {}
    specs: Dict[str, Any] = {}
    if isinstance(raw, dict):
        specs = dict(raw)
    elif isinstance(raw, list):
        for entry in raw:
            if not entry:
                continue
            if isinstance(entry, dict):
                k = entry.get("name") or entry.get("key") or entry.get("label")
                v = entry.get("value") or entry.get("val")
                if k and v is not None:
                    specs[str(k)] = v
            elif isinstance(entry, str) and ":" in entry:
                k, v = entry.split(":", 1)
                if k.strip() and v.strip():
                    specs[k.strip()] = v.strip()
    return normalize_specs(specs)


def _normalize_condition(raw: Any) -> str:
    text = _first_str(raw)
    if not text:
        return "New"
    mapping = {
        "NEW": "New",
        "OPEN_BOX": "Open Box",
        "RENEWED": "Renewed",
        "REFURBISHED": "Refurbished",
        "USED": "Used",
    }
    return mapping.get(text.upper(), text.title())


def _build_product_url(doc: Dict[str, Any], storefront_base: str, sku: str) -> str:
    raw_url = _first_str(doc.get("productUrl"))
    if raw_url:
        if raw_url.startswith("//"):
            raw_url = f"https:{raw_url}"
        elif raw_url.startswith("http://"):
            raw_url = "https://" + raw_url[len("http://") :]
        elif not raw_url.startswith("https://"):
            raw_url = f"https://{raw_url.lstrip('/')}"
        return canonicalize_url(raw_url)

    url_en = _first_str(doc.get("urlEn"))
    if url_en and url_en.startswith("/"):
        return canonicalize_url(f"{storefront_base.rstrip('/')}{url_en}")
    if url_en:
        return canonicalize_url(f"{storefront_base.rstrip('/')}/{url_en.lstrip('/')}")

    return canonicalize_url(f"{storefront_base.rstrip('/')}/p/{sku}")


def _parse_rating(raw: Any) -> Optional[float]:
    if raw is None or raw == "":
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    if val <= 0:
        return None
    return round(val, 2)


def _parse_int(raw: Any) -> Optional[int]:
    if raw is None or raw == "":
        return None
    try:
        val = int(float(raw))
    except (TypeError, ValueError):
        return None
    if val < 0:
        return None
    return val


def extract_category_code(value: str) -> Optional[str]:
    if not value:
        return None
    text = value.strip()
    match = CATEGORY_URL_RE.search(text)
    if match:
        return match.group(1)
    if RAW_CATEGORY_CODE_RE.match(text):
        return text
    return None


def extract_country_and_sku_from_url(url: str) -> Tuple[Optional[str], Optional[str]]:
    if not url:
        return None, None
    match = PDP_URL_RE.search(url.strip())
    if match:
        return match.group(1).lower(), match.group(2)
    c_match = COUNTRY_PREFIX_RE.search(url.strip())
    return (c_match.group(1).lower() if c_match else None), None


def chunk_skus(skus: List[str], batch_size: int = UNBXD_SKU_BATCH_SIZE) -> List[List[str]]:
    if batch_size <= 0:
        raise ValueError("batch_size must be positive")
    deduped: List[str] = []
    seen = set()
    for raw in skus:
        sku = str(raw).strip()
        if not sku or sku in seen:
            continue
        seen.add(sku)
        deduped.append(sku)
    return [deduped[i : i + batch_size] for i in range(0, len(deduped), batch_size)]


def make_batch_sku(country_code: str, identifier: str) -> str:
    digest = hashlib.sha1(identifier.encode("utf-8")).hexdigest()[:16]
    return f"batch:{country_code.strip().lower()}:{digest}"


def build_unbxd_search_url(
    country: Dict[str, Any],
    start: int = 0,
    rows: int = UNBXD_PAGE_SIZE,
    fields: str = UNBXD_FIELDS,
    filter_expr: Optional[str] = None,
    facet: bool = False,
) -> str:
    api_key = country["api_key"]
    site_key = country["site_key"]
    params: List[Tuple[str, Any]] = [
        ("q", "*"),
        ("rows", int(rows)),
        ("start", int(start)),
        ("version", "V2"),
        ("facet", "true" if facet else "false"),
        ("fields", fields),
    ]
    if filter_expr:
        params.append(("filter", filter_expr))
    return f"{UNBXD_BASE_URL}/{api_key}/{site_key}/search?{urlencode(params)}"


def build_unbxd_sku_batch_url(
    country: Dict[str, Any],
    skus: List[str],
    fields: str = UNBXD_FIELDS,
) -> str:
    clean_skus = [str(s).strip() for s in skus if str(s).strip()]
    if not clean_skus:
        raise ValueError("skus must contain at least one SKU")
    filter_expr = f"uniqueId:({' OR '.join(clean_skus)})"
    return build_unbxd_search_url(
        country=country,
        start=0,
        rows=max(len(clean_skus), 1),
        fields=fields,
        filter_expr=filter_expr,
    )


def build_unbxd_category_url(
    country: Dict[str, Any],
    cat_code: str,
    start: int = 0,
    rows: int = UNBXD_PAGE_SIZE,
    fields: str = UNBXD_FIELDS,
) -> str:
    return build_unbxd_search_url(
        country=country,
        start=start,
        rows=rows,
        fields=fields,
        filter_expr=f'categories:"{cat_code}"',
    )


def calculate_page_offsets(total_products: int, page_size: int = UNBXD_PAGE_SIZE, max_pages: Optional[int] = None) -> List[int]:
    if total_products <= 0 or page_size <= 0:
        return []
    total_pages = math.ceil(total_products / page_size)
    if max_pages is not None and max_pages > 0:
        total_pages = min(total_pages, max_pages)
    return [i * page_size for i in range(total_pages)]


def parse_unbxd_probe_total(raw_body: Any) -> int:
    if isinstance(raw_body, dict):
        payload = raw_body
    else:
        if isinstance(raw_body, (bytes, bytearray)):
            text = raw_body.decode("utf-8", errors="ignore").strip()
        else:
            text = str(raw_body or "").strip()
        if not text:
            return 0
        try:
            payload = json.loads(text)
        except json.JSONDecodeError as exc:
            logger.warning("Invalid JSON in Unbxd probe response: %s", exc)
            return 0

    resp = payload.get("response") if isinstance(payload, dict) else None
    if not isinstance(resp, dict):
        return 0
    try:
        return max(0, int(resp.get("numberOfProducts") or 0))
    except (TypeError, ValueError):
        return 0


def parse_unbxd_product(
    doc: Dict[str, Any],
    country: Dict[str, Any],
    category: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    if not isinstance(doc, dict):
        return None

    sku = _first_str(doc.get("productCode")) or _first_str(doc.get("uniqueId"))
    if not sku:
        return None

    raw_title = _first_str(doc.get("nameEn")) or _first_str(doc.get("title")) or _first_str(doc.get("nameAr"))
    title = clean_title(raw_title) if raw_title else ""
    if not title:
        return None

    c_code = str(country.get("code") or "sa").strip().lower()
    storefront_base = str(country.get("storefront_base") or f"https://www.extra.com/en-{c_code}")
    currency = (_first_str(doc.get("currency")) or str(country.get("currency") or "SAR")).upper()
    store_id = country.get("store_id") or get_store_id("extra", c_code)

    brand = _extract_brand(doc)
    current_price, original_price = _extract_prices(doc)
    if current_price is None or current_price <= 0:
        return None

    in_stock = _extract_in_stock(doc)
    is_first_party, seller_name = _extract_seller(doc)
    discount_percent = calculate_discount_percent(current_price, original_price) or 0.0

    specs_dict = _parse_top_specs(doc.get("topXClassifAttributsEn"))
    raw_mpn = _first_str(doc.get("modelNumber"))
    mpn = None
    if raw_mpn:
        mpn_lower = raw_mpn.lower()
        brand_lower = brand.lower() if brand else ""
        if (
            len(raw_mpn) >= 3
            and mpn_lower not in IGNORED_BRAND_VALUES
            and (not brand_lower or mpn_lower != brand_lower)
            and any(ch.isdigit() for ch in raw_mpn)
        ):
            mpn = raw_mpn
    if not mpn:
        mpn = extract_model_and_mpn(title, specs_dict, brand=brand)
    gtin = extract_valid_gtin(doc.get("barCode"))

    breadcrumbs = _extract_breadcrumbs(doc)
    category_path = " > ".join(breadcrumbs)
    cat_id = (category or {}).get("id", "")
    cat_name = (category or {}).get("name", "") or category_path

    images = _extract_images(doc)
    rating = _parse_rating(doc.get("rating"))
    rating_count = _parse_int(doc.get("numberOfReviews"))
    condition = _normalize_condition(doc.get("condition"))

    raw_attributes_envelope = {
        "category_path": category_path,
        "breadcrumbs": breadcrumbs,
        "model_number": mpn,
        "mpn": mpn,
        "gtin": gtin,
        "ean_or_upc": gtin,
        "model_name": None,
        "condition": condition,
        "discount_percent": discount_percent,
        "price_source": "unbxd",
        "is_first_party": is_first_party,
        "is_marketplace": not is_first_party,
        "variant_dimensions": {},
        "images": images,
        "feature_bullets": [],
        "family_id": None,
        "specs": specs_dict,
        "name_ar": _first_str(doc.get("nameAr")),
        "offers_count": _parse_int(doc.get("offersCount")),
        "year_of_warranty": _first_str(doc.get("yearOfWarranty")),
        "sold_quantity": _parse_int(doc.get("soldQuantity")),
        "coming_soon": parse_unbxd_bool(doc.get("comingSoon")),
        "preorder": parse_unbxd_bool(doc.get("preorder")),
    }

    product_url = _build_product_url(doc, storefront_base=storefront_base, sku=sku)

    return {
        "sku": sku,
        "url": product_url,
        "title": title,
        "brand": brand,
        "model_number": mpn,
        "current_price": current_price,
        "original_price": original_price,
        "currency": currency,
        "country_code": c_code,
        "in_stock": in_stock,
        "seller_name": seller_name,
        "express_delivery": False,
        "rating": rating,
        "rating_count": rating_count,
        "images": images,
        "specifications": specs_dict,
        "store_id": store_id,
        "category_id": cat_id,
        "category_name": cat_name,
        "raw_attributes_json": json.dumps(raw_attributes_envelope, ensure_ascii=False),
        "scraped_at_utc": datetime.now(timezone.utc).isoformat(),
    }


def parse_unbxd_response(
    raw_body: Any,
    country: Dict[str, Any],
    category: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    if isinstance(raw_body, dict):
        payload = raw_body
    else:
        if isinstance(raw_body, (bytes, bytearray)):
            text = raw_body.decode("utf-8", errors="ignore").strip()
        else:
            text = str(raw_body or "").strip()
        if not text:
            logger.warning("Empty Unbxd response body")
            return []
        try:
            payload = json.loads(text)
        except json.JSONDecodeError as exc:
            logger.warning("Invalid JSON in Unbxd response: %s", exc)
            return []

    resp = payload.get("response") if isinstance(payload, dict) else None
    if not isinstance(resp, dict):
        logger.warning("Unexpected Unbxd response structure")
        return []

    products = resp.get("products") or []
    if not isinstance(products, list):
        return []

    items: List[Dict[str, Any]] = []
    for doc in products:
        parsed = parse_unbxd_product(doc, country=country, category=category)
        if parsed is not None:
            items.append(parsed)
    return items


def parse_category_page(
    html: str,
    country: Dict[str, Any],
    category: Dict[str, Any],
) -> List[Dict[str, Any]]:
    return parse_unbxd_response(html, country=country, category=category)


def parse_pdp_page(
    html: str,
    sku: str,
    country: Dict[str, Any],
    category: Optional[Dict[str, Any]] = None,
    url: Optional[str] = None,
) -> Dict[str, Any]:
    _ = (sku, url)
    items = parse_unbxd_response(html, country=country, category=category)
    return items[0] if items else {}
