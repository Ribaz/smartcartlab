# tests/test_fake_fetcher.py
# Checks that fake products are consistent and follow the documented format.

from datetime import UTC, datetime, timedelta
from statistics import mean

import pytest

from core.fetcher.fake_fetcher import CATALOG, PRODUCTS_PER_CATEGORY, SCENARIOS, FakeFetcher


def without_dates(products):
    """Dates depend on the time of the run, everything else on the seed."""
    return [
        {**p, "price_history": [price for _, price in p["price_history"] or []]}
        for p in products
    ]


@pytest.fixture(scope="module")
def products():
    return [product for seed in range(10) for product in FakeFetcher(seed).fetch()]


def test_every_product_has_the_standard_format(products, make_product):
    assert all(list(product) == list(make_product()) for product in products)


def test_one_run_covers_every_category():
    run = FakeFetcher(1).fetch()
    assert len(run) == PRODUCTS_PER_CATEGORY * len(CATALOG)
    assert len({product["asin"] for product in run}) == len(run)


def test_asins_never_match_a_real_product(products):
    assert all(p["asin"].startswith("FAKE") and len(p["asin"]) == 10 for p in products)


def test_the_seed_makes_a_run_reproducible():
    first, second, other = (without_dates(FakeFetcher(seed).fetch()) for seed in (7, 7, 8))
    assert first == second
    assert first != other


def test_history_covers_a_year_and_ends_with_a_fresh_change(products):
    now = datetime.now(UTC)
    for product in products:
        history = product["price_history"]
        if history is None:
            continue
        dates = [moment for moment, _ in history]
        prices = [price for _, price in history]
        assert dates == sorted(set(dates))
        assert all(a != b for a, b in zip(prices, prices[1:]))
        assert prices[-1] == product["current_price"]
        assert now - dates[-1] < timedelta(days=1, minutes=5)
        assert abs((now - dates[0]).days - 365) <= 1


def test_the_90_day_average_matches_the_history():
    now = datetime.now(UTC)
    for product in FakeFetcher(3).fetch()[:10]:
        history = product["price_history"]
        if history is None:
            continue
        samples = []
        for hours in range(90 * 24):
            moment = now - timedelta(hours=hours)
            price = next((p for since, p in reversed(history) if since <= moment), None)
            if price is not None:
                samples.append(price)
        assert product["avg_price_90d"] == pytest.approx(mean(samples), rel=0.005)


@pytest.mark.parametrize("key", ["review_count", "price_history", "sales_rank"])
def test_a_few_products_have_data_missing(products, key):
    missing = sum(product[key] is None for product in products) / len(products)
    assert 0.005 < missing < 0.04


@pytest.mark.parametrize("category", CATALOG)
@pytest.mark.parametrize("scenario", SCENARIOS)
def test_every_scenario_works_in_every_category(category, scenario):
    product = FakeFetcher(1).generate_product(category, scenario)
    assert product["category"] == category
    assert product["current_price"] > 0


def test_an_unknown_scenario_is_rejected():
    with pytest.raises(ValueError):
        FakeFetcher().generate_product("Elettronica", "typo")
