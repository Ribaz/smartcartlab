# core/fetcher/keepa_fetcher.py
# Fetches daily deals from the Keepa API for Amazon.it.
#
# Flow:
# 1. Look up the ids of the target root categories
# 2. Fetch the biggest price drops of the last day for each category (one page)
# 3. Query the full product details: averages, price history, reviews, sales rank
# 4. Normalize into the standard product dict (see CONTEXT.md, "Product format")
#
# Written against the official Keepa structs, not yet run against the live API:
# https://github.com/keepacom/api_backend

import logging
import math
from datetime import UTC, datetime, timedelta
from typing import Any, Dict, List

import keepa

from config.settings import KEEPA_API_KEY, MIN_REVIEW_SCORE

logger = logging.getLogger(__name__)

# Root categories to scan, as named on Amazon.it
TARGET_CATEGORIES = [
    "Elettronica",
    "Informatica",
    "Casa e cucina",
    "Giochi e giocattoli",
    "Sport e attività all'aperto",
]

# Each product costs at least one Keepa token, so this drives the cost of a run.
# Keepa returns at most 150 deals per request.
DEALS_PER_CATEGORY = 150

DOMAIN = "IT"
DOMAIN_ID = 8  # Amazon.it

HISTORY_DAYS = 365
REQUEST_TIMEOUT = 60  # seconds: 100 products with history are a large response

# Product types with no usable price (ebooks, invalid ASINs, variation parents)
# are skipped. 0 = standard product.
STANDARD_PRODUCT = 0

# Price series in order of preference. NEW includes shipping costs only since
# 2026-02-16, so its history is less reliable than the Amazon price.
PRICE_SERIES = ("AMAZON", "NEW")

IMAGE_BASE_URL = "https://m.media-amazon.com/images/I/"


class KeepaFetcher:

    def __init__(self):
        if not KEEPA_API_KEY:
            raise RuntimeError("KEEPA_API_KEY is not set.")
        self.api = keepa.Keepa(
            KEEPA_API_KEY, timeout=REQUEST_TIMEOUT, logging_level="WARNING"
        )

    def fetch(self) -> List[Dict]:
        """
        Fetch deals from Keepa for all target categories on Amazon.it.
        Returns a list of normalized product dicts ready for the scorer.

        Raises if every category fails: an outage must not look like a day
        without deals.
        """
        category_ids = self._find_category_ids()
        products: Dict[str, Dict] = {}
        failures = 0

        for name, category_id in category_ids.items():
            try:
                asins = self._fetch_deal_asins(category_id)
                new_asins = [asin for asin in asins if asin not in products]
                fetched = self._fetch_products(new_asins)
            except Exception:
                logger.exception("Unable to fetch category %s.", name)
                failures += 1
                continue

            products.update((product["asin"], product) for product in fetched)
            logger.info(
                "Category %s: %s deals, %s products.", name, len(asins), len(fetched)
            )

        if failures == len(category_ids):
            raise RuntimeError("Keepa returned no data for any category.")

        logger.info("Fetched %s products from Keepa.", len(products))
        return list(products.values())

    def _find_category_ids(self) -> Dict[str, int]:
        """
        Map each target category name to its Keepa id.

        Only root categories work here: a deal request on a subcategory ignores
        the products listed in its children.
        """
        roots = self.api.category_lookup(0, domain=DOMAIN)  # 0 = all root categories
        ids_by_name = {
            _normalize_name(root.get("name")): int(category_id)
            for category_id, root in roots.items()
        }

        found = {}
        for name in TARGET_CATEGORIES:
            category_id = ids_by_name.get(_normalize_name(name))
            if category_id is None:
                logger.warning("Category %s not found on Keepa, skipping.", name)
            else:
                found[name] = category_id

        if not found:
            raise RuntimeError("None of the target categories exist on Keepa.")
        return found

    def _fetch_deal_asins(self, category_id: int) -> List[str]:
        """Return the ASINs of the biggest Amazon price drops of the last day."""
        response = self.api.deals(
            {
                "page": 0,
                "domainId": DOMAIN_ID,
                "includeCategories": [category_id],
                "priceTypes": [0],      # 0 = Amazon price
                "dateRange": 0,         # 0 = last 24 hours
                "sortType": 4,          # 4 = percentage drop, highest first
                "isFilterEnabled": True,
                "hasReviews": True,
                "minRating": round(MIN_REVIEW_SCORE * 10),  # Keepa: 45 = 4.5 stars
                "singleVariation": True,
                "filterErotic": True,
            },
            domain=DOMAIN,
        )
        deals = response.get("dr") or []
        asins = [deal["asin"] for deal in deals if deal.get("asin")]
        return asins[:DEALS_PER_CATEGORY]

    def _fetch_products(self, asins: List[str]) -> List[Dict]:
        """Query the product details and normalize the products on sale."""
        if not asins:
            return []

        raw_products = self.api.query(
            asins,
            domain=DOMAIN,
            stats=90,       # adds current values and the 90 and 365 day averages
            rating=True,    # adds stars and review count
            history=True,
            progress_bar=False,
        )

        products = []
        for raw in raw_products:
            try:
                product = self._normalize(raw)
            except Exception:
                logger.exception("Unable to normalize ASIN %s.", raw.get("asin"))
                continue

            if product is not None:
                products.append(product)

        return products

    def _normalize(self, raw: Dict[str, Any]) -> Dict | None:
        """
        Convert a Keepa product into the standard format.
        Returns None when the product has no price, so it cannot be a deal.

        The keepa library already converts prices to euros and ratings to stars,
        and drops missing values from "stats_parsed".
        """
        if (raw.get("productType") or STANDARD_PRODUCT) != STANDARD_PRODUCT:
            return None

        data = raw.get("data") or {}
        stats = raw.get("stats_parsed") or {}
        current = stats.get("current") or {}

        # Current price, averages and history must come from the same series.
        series = next((name for name in PRICE_SERIES if current.get(name)), None)
        if series is None:
            return None

        category_names = [
            entry["name"] for entry in raw.get("categoryTree") or [] if entry.get("name")
        ]
        asin = raw["asin"]

        return {
            "asin":          asin,
            "title":         raw.get("title"),
            "category":      category_names[0] if category_names else None,
            "subcategory":   category_names[-1] if len(category_names) > 1 else None,
            "current_price": _to_price(current[series]),
            "avg_price_90d": _to_price((stats.get("avg90") or {}).get(series)),
            "avg_price_1y":  _to_price((stats.get("avg365") or {}).get(series)),
            "price_history": _build_history(data, series),
            "review_score":  _to_rating(_latest(current, data, "RATING")),
            "review_count":  _to_count(_latest(current, data, "COUNT_REVIEWS")),
            "sales_rank":    _to_count(_latest(current, data, "SALES")),
            "monthly_sold":  _to_count(raw.get("monthlySold")),
            "image_url":     _build_image_url(raw.get("images")),
            "product_link":  f"https://www.amazon.it/dp/{asin}",
            "final_score":   None,  # filled by scorer
        }


def _normalize_name(name: str | None) -> str:
    """Make category names comparable: Amazon uses both ' and ’."""
    return (name or "").replace("’", "'").strip().casefold()


def _to_price(value: float | None) -> float | None:
    return round(float(value), 2) if value else None


def _to_rating(value: float | None) -> float | None:
    return round(float(value), 1) if value else None


def _to_count(value: int | None) -> int | None:
    return int(value) if value and value > 0 else None


def _latest(current: Dict[str, Any], data: Dict[str, Any], key: str) -> Any:
    """Return the current value, or the last one in the history."""
    if key in current:
        return current[key]
    values = data.get(key)
    return values[-1] if values is not None and len(values) else None


def _build_history(data: Dict[str, Any], series: str) -> List[tuple] | None:
    """
    Return one year of (UTC datetime, price) changes, oldest first.

    Each price holds until the next entry. None means not available for sale.
    The price in force when the year starts is kept, dated at the start.
    """
    values = data.get(series)
    if values is None or not len(values):
        return None

    start = datetime.now(UTC) - timedelta(days=HISTORY_DAYS)
    history: List[tuple] = []
    for time, value in zip(data[f"{series}_time"], values):
        moment = time.replace(tzinfo=UTC)
        price = None if math.isnan(value) else round(float(value), 2)
        if moment <= start:
            history = [(start, price)]
        else:
            history.append((moment, price))
    return history


def _build_image_url(images: List[Dict] | None) -> str | None:
    """Return the URL of the main product image."""
    if not images:
        return None
    name = images[0].get("l") or images[0].get("m")
    return f"{IMAGE_BASE_URL}{name}" if name else None
