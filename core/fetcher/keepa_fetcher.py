# core/fetcher/keepa_fetcher.py
# Fetches daily deals from the Keepa API for Amazon.it.
#
# Flow:
# 1. Look up the ids of the target root categories
# 2. Fetch the price drops of the last day for each category
# 3. Keep the deals furthest below their 90-day average
# 4. Query the full details of those: averages, price history, reviews, sales rank
# 5. Normalize into the standard product dict (see CONTEXT.md, "Product format")
#
# Written against the official documentation, not yet run against the live API:
# https://keepa.com/api-docs/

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

# Token budget. The smallest API plan gives 20 tokens a minute and stores at most
# 1,200. A page of deals costs 5 tokens, the details of a product up to 2, so a
# full run over 5 categories costs up to 676 tokens: 1 + 5 * (7 * 5 + 50 * 2).
DEALS_PER_PAGE = 150  # fixed by Keepa
DEAL_PAGES_PER_CATEGORY = 7
DETAILS_PER_CATEGORY = 50

# Positions inside a Keepa deal
AMAZON_PRICE = 0
LAST_90_DAYS = 3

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

        Raises if there are no products because of errors: an outage must not
        look like a day without deals.
        """
        category_ids = self._find_category_ids()
        products: Dict[str, Dict] = {}
        failures = 0

        for name, category_id in category_ids.items():
            try:
                deals = self._fetch_deals(category_id)
                asins = self._select_best(deals, exclude=products)
                fetched = self._fetch_products(asins)
            except Exception:
                logger.exception("Unable to fetch category %s.", name)
                failures += 1
                continue

            products.update((product["asin"], product) for product in fetched)
            logger.info(
                "Category %s: %s deals, %s products.", name, len(deals), len(fetched)
            )

        if failures and not products:
            raise RuntimeError(f"No products: {failures} categories failed on Keepa.")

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

    def _fetch_deals(self, category_id: int) -> List[Dict]:
        """Return the Amazon price drops of the last day, biggest first."""
        query = {
            "domainId": DOMAIN_ID,
            "includeCategories": [category_id],
            "priceTypes": [AMAZON_PRICE],
            "dateRange": 0,         # 0 = last 24 hours
            "sortType": 4,          # 4 = percentage drop, highest first
            "isFilterEnabled": True,
            "hasReviews": True,
            "minRating": round(MIN_REVIEW_SCORE * 10),  # Keepa: 45 = 4.5 stars
            "singleVariation": True,
            "filterErotic": True,
        }

        deals: List[Dict] = []
        for page in range(DEAL_PAGES_PER_CATEGORY):
            response = self.api.deals({"page": page, **query}, domain=DOMAIN)
            page_deals = response.get("dr") or []
            deals.extend(page_deals)
            if len(page_deals) < DEALS_PER_PAGE:
                break
        return deals

    def _select_best(self, deals: List[Dict], exclude: Dict[str, Dict]) -> List[str]:
        """
        Return the ASINs furthest below their 90-day average, best first.

        A deal already carries its current price and averages, so the details,
        which cost tokens, are requested only for the best ones. Raises when no
        deal can be ranked: it means the response is not in the expected format.
        """
        discounts: Dict[str, float] = {}
        for deal in deals:
            discount = _discount_90d(deal)
            if discount is not None:
                discounts[deal["asin"]] = discount

        if deals and not discounts:
            raise ValueError("No deal has a current price and a 90-day average.")

        candidates = [
            asin
            for asin, discount in discounts.items()
            if discount > 0 and asin not in exclude
        ]
        candidates.sort(key=discounts.__getitem__, reverse=True)
        return candidates[:DETAILS_PER_CATEGORY]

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


def _discount_90d(deal: Dict[str, Any]) -> float | None:
    """Return how far a deal is below its 90-day average, from 0 to 1."""
    try:
        current = deal["current"][AMAZON_PRICE]
        average = deal["avg"][LAST_90_DAYS][AMAZON_PRICE]
    except (KeyError, IndexError, TypeError):
        return None

    if current <= 0 or average <= 0:  # Keepa uses -1 for missing prices
        return None
    return (average - current) / average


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
