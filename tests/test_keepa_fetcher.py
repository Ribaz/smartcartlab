# tests/test_keepa_fetcher.py
# Runs KeepaFetcher with the real keepa library on simulated API responses.
#
# The responses follow https://keepa.com/api-docs/. They show that the code matches
# the documentation, not that the live API behaves as documented.

import json
import time
from collections import Counter

import pytest
import requests

pytest.importorskip("keepa")

from core.fetcher import fake_fetcher  # noqa: E402
from core.fetcher import keepa_fetcher as module  # noqa: E402

AMAZON, NEW, SALES, RATING, COUNT_REVIEWS = 0, 1, 3, 16, 17


def keepa_time(days_ago):
    return int(time.time() / 60) - 21_564_000 - int(days_ago * 1440)


def by_type(values):
    """Build an array indexed by price type. Keepa uses -1 for missing values."""
    return [values.get(index, -1) for index in range(36)]


def raw_product(asin, **changes):
    csv = [None] * 36
    csv[AMAZON] = [
        keepa_time(500), 13000, keepa_time(200), 12000, keepa_time(30), -1,
        keepa_time(20), 12000, keepa_time(0.1), 9500,
    ]
    return {
        "asin": asin,
        "title": "Cavo USB",
        "productType": 0,
        "csv": csv,
        "stats": {
            "current": by_type({AMAZON: 9500, SALES: 350, RATING: 45, COUNT_REVIEWS: 150}),
            "avg90": by_type({AMAZON: 12000}),
            "avg365": by_type({AMAZON: 11800}),
        },
        "categoryTree": [{"catId": 1, "name": "Elettronica"}, {"catId": 2, "name": "Cavi"}],
        "images": [{"l": "big.jpg", "m": "medium.jpg"}],
        "monthlySold": 1000,
        **changes,
    }


class FakeKeepa:
    """Answers like the Keepa API and counts the tokens in the worst case."""

    def __init__(self, deals_per_category=2000):
        names = [name.replace("'", "’") for name in module.TARGET_CATEGORIES] + ["Libri"]
        self.categories = {
            str(number): {"catId": number, "name": name, "parent": 0}
            for number, name in enumerate(names, start=10)
        }
        self.deals_per_category = deals_per_category
        self.broken_categories = set()
        self.with_averages = True
        self.product_changes = {}
        self.requests = Counter()
        self.tokens = 0

    def get(self, url, params=None, **kwargs):
        kind = url.split("/")[3]
        self.requests[kind] += 1
        assert params["domain"] == 8  # Amazon.it
        status, body = getattr(self, f"_{kind}")(params)

        response = requests.Response()
        response.status_code = status
        response._content = json.dumps(
            {"tokensLeft": 900, "refillIn": 1, "refillRate": 20, **body}
        ).encode()
        return response

    def _category(self, params):
        self.tokens += 1
        return 200, {"categories": self.categories}

    def _deal(self, params):
        self.tokens += 5
        query = json.loads(params["selection"])
        category = query["includeCategories"][0]
        if category in self.broken_categories:
            return 500, {}

        first = query["page"] * 150
        last = min(first + 150, self.deals_per_category)
        deals = [self._build_deal(category, number) for number in range(first, last)]
        return 200, {"deals": {"dr": deals}}

    def _build_deal(self, category, number):
        # The discount grows with the number, so the best deals come last.
        price = by_type({AMAZON: 10_000 - number})
        deal = {"asin": f"B{category:03d}{number:06d}", "current": price}
        if self.with_averages:
            deal["avg"] = [price, price, price, by_type({AMAZON: 10_000})]
        return deal

    def _product(self, params):
        asins = params["asin"].split(",")
        assert (params["stats"], params["rating"], params["history"]) == (90, 1, 1)
        self.tokens += 2 * len(asins)
        return 200, {"products": [raw_product(a, **self.product_changes) for a in asins]}


@pytest.fixture
def api(monkeypatch):
    fake = FakeKeepa()
    monkeypatch.setattr(requests, "get", fake.get)
    return fake


@pytest.fixture
def one_product(api, monkeypatch):
    """Fetch a single product with the given changes to the raw response."""

    def fetch(**changes):
        monkeypatch.setattr(module, "TARGET_CATEGORIES", ["Elettronica"])
        api.deals_per_category = 2
        api.product_changes = changes
        products = module.KeepaFetcher().fetch()
        return products[0] if products else None

    return fetch


def test_values_are_converted_once(one_product):
    product = one_product()
    assert product["current_price"] == 95.0
    assert product["avg_price_90d"] == 120.0
    assert product["avg_price_1y"] == 118.0
    assert product["review_score"] == 4.5
    assert product["review_count"] == 150
    assert product["sales_rank"] == 350
    assert product["monthly_sold"] == 1000
    assert (product["category"], product["subcategory"]) == ("Elettronica", "Cavi")
    assert product["image_url"] == "https://m.media-amazon.com/images/I/big.jpg"


def test_history_covers_one_year_with_out_of_stock_periods(one_product):
    prices = [price for _, price in one_product()["price_history"]]
    assert prices == [130.0, 120.0, None, 120.0, 95.0]


def test_the_format_is_the_same_as_fake_fetcher(one_product):
    assert list(one_product()) == list(fake_fetcher.FakeFetcher(1).fetch()[0])


def test_both_fetchers_cover_the_same_products():
    assert list(fake_fetcher.CATALOG) == module.TARGET_CATEGORIES
    assert fake_fetcher.PRODUCTS_PER_CATEGORY == module.DETAILS_PER_CATEGORY


def test_missing_values_become_none(one_product):
    stats = {"current": by_type({AMAZON: 9500}), "avg90": by_type({}), "avg365": by_type({})}
    product = one_product(stats=stats, categoryTree=None, images=None, monthlySold=None)
    for key in (
        "avg_price_90d", "avg_price_1y", "review_score", "review_count", "sales_rank",
        "monthly_sold", "category", "subcategory", "image_url",
    ):
        assert product[key] is None, key


def test_price_and_average_come_from_the_same_series(one_product):
    stats = {
        "current": by_type({NEW: 5000}),
        "avg90": by_type({AMAZON: 7000, NEW: 6000}),
        "avg365": by_type({NEW: 6500}),
    }
    product = one_product(stats=stats)
    assert product["current_price"] == 50.0
    assert (product["avg_price_90d"], product["avg_price_1y"]) == (60.0, 65.0)


@pytest.mark.parametrize("changes", [{"productType": 5}, {"stats": {"current": by_type({})}}])
def test_products_that_cannot_be_bought_are_skipped(one_product, changes):
    assert one_product(**changes) is None


def test_only_the_best_deals_get_their_details(api):
    products = module.KeepaFetcher().fetch()
    assert len(products) == 250
    numbers = sorted(int(p["asin"][4:]) for p in products if p["asin"].startswith("B010"))
    assert numbers == list(range(1000, 1050))  # the 50 biggest discounts of 1,050 deals


def test_a_run_fits_the_smallest_api_plan(api):
    module.KeepaFetcher().fetch()
    assert api.tokens == 676
    assert api.tokens < 20 * 60  # what the plan can store


def test_paging_stops_at_the_last_page(api):
    api.deals_per_category = 200
    module.KeepaFetcher().fetch()
    assert api.requests["deal"] == 2 * 5


def test_one_broken_category_does_not_stop_the_others(api):
    api.broken_categories = {10}
    assert len(module.KeepaFetcher().fetch()) == 200


def test_an_outage_is_not_a_day_without_deals(api):
    api.broken_categories = set(range(10, 20))
    with pytest.raises(RuntimeError, match="categories failed"):
        module.KeepaFetcher().fetch()


def test_an_unexpected_response_format_is_an_error(api):
    api.with_averages = False
    with pytest.raises(RuntimeError, match="categories failed"):
        module.KeepaFetcher().fetch()


def test_a_quiet_day_is_not_an_error(api):
    api.deals_per_category = 0
    assert module.KeepaFetcher().fetch() == []


def test_the_api_key_is_required(monkeypatch):
    monkeypatch.setattr(module, "KEEPA_API_KEY", None)
    with pytest.raises(RuntimeError, match="KEEPA_API_KEY"):
        module.KeepaFetcher()
