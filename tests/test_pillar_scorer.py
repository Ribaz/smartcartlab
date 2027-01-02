# tests/test_pillar_scorer.py
# Checks each scoring pillar and the choice of the deal of the day.

import pytest

from config.settings import MIN_FINAL_SCORE
from core.fetcher.fake_fetcher import SCENARIOS, FakeFetcher
from core.scorer.pillar_scorer import WEIGHTS, PillarScorer

scorer = PillarScorer()


def pick_best(products):
    for product in products:
        product["final_score"] = scorer.score(product)
    return scorer.pick_best(products)


def test_weights_sum_to_one():
    assert sum(WEIGHTS.values()) == pytest.approx(1)


def test_a_popular_product_without_discount_cannot_reach_the_threshold():
    assert WEIGHTS["review"] + WEIGHTS["utility"] < MIN_FINAL_SCORE


# --- Price ---


@pytest.mark.parametrize(
    ("average_90d", "average_1y", "expected"),
    [
        (100.0, 100.0, 0.75),  # 30% off, full score at 40%
        (200.0, 200.0, 1.0),
        (100.0, 72.0, 0.07),   # raised weeks ago: the yearly average counts
        (60.0, 100.0, 0.0),    # more expensive than in the last 90 days
        (100.0, None, 0.75),
        (None, None, None),
    ],
)
def test_price_uses_the_smaller_discount(make_product, average_90d, average_1y, expected):
    product = make_product(avg_price_90d=average_90d, avg_price_1y=average_1y)
    score = scorer.score_pillars(product)["price"]
    assert score == (None if expected is None else pytest.approx(expected, abs=0.01))


# --- Trend breaker ---


def test_trend_rewards_a_sudden_drop(make_product):
    assert scorer.score_pillars(make_product())["trend"] == 1


def test_trend_rejects_a_price_that_keeps_jumping(make_product, make_history):
    jumps = [(365 - 5 * i, 70.0 if i % 2 else 100.0) for i in range(73)]
    product = make_product(price_history=make_history(*jumps, (0.1, 70.0)))
    assert scorer.score_pillars(product)["trend"] == 0


@pytest.mark.parametrize(("days_at_this_price", "expected"), [(20, 1), (45, 0)])
def test_trend_expires_when_the_low_price_lasts(
    make_product, make_history, days_at_this_price, expected
):
    history = make_history((365, 100.0), (days_at_this_price, 70.0))
    assert scorer.score_pillars(make_product(price_history=history))["trend"] == expected


def test_trend_ignores_the_time_out_of_stock(make_product, make_history):
    history = make_history((365, 70.0), (360, None), (200, 100.0), (0.5, 70.0))
    assert scorer.score_pillars(make_product(price_history=history))["trend"] == 1


def test_trend_needs_90_days_of_history(make_product, make_history):
    history = make_history((60, 100.0), (0.5, 70.0))
    assert scorer.score_pillars(make_product(price_history=history))["trend"] is None


# --- Reviews and utility ---


@pytest.mark.parametrize(
    ("stars", "count", "expected"),
    [(5.0, 50, 1), (3.7, 900, 0), (4.9, 49, 0), (None, None, None)],
)
def test_reviews(make_product, stars, count, expected):
    product = make_product(review_score=stars, review_count=count)
    assert scorer.score_pillars(product)["review"] == expected


def test_utility_prefers_running_shoes_to_a_fridge(make_product):
    shoes = make_product(current_price=90.0, sales_rank=1500)
    fridge = make_product(current_price=4000.0, sales_rank=1500)
    assert scorer.score_pillars(shoes)["utility"] > scorer.score_pillars(fridge)["utility"]


# --- Missing data ---


def test_a_product_without_data_scores_zero():
    assert scorer.score({}) == 0


@pytest.mark.parametrize(
    "key",
    [
        "current_price", "avg_price_90d", "avg_price_1y", "price_history",
        "review_score", "review_count", "sales_rank",
    ],
)
def test_any_missing_value_is_accepted(make_product, key):
    assert 0 <= scorer.score(make_product(**{key: None})) <= 1


# --- Deal of the day ---


def test_no_products_means_no_deal():
    assert pick_best([]) is None


@pytest.mark.parametrize("changes", [{"review_score": 3.7}, {"review_count": 49},
                                     {"review_score": None}, {"review_count": None}])
def test_unproven_quality_is_never_picked(make_product, changes):
    assert pick_best([make_product(**changes)]) is None


def test_an_unproven_discount_never_beats_a_proven_one(make_product):
    proven = make_product()
    unproven = make_product(
        avg_price_90d=None, avg_price_1y=None, price_history=None,
        review_score=5.0, sales_rank=1, current_price=20.0,
    )
    assert pick_best([proven, unproven]) is proven
    assert unproven["final_score"] > proven["final_score"]


def test_a_source_without_averages_can_still_win(make_product):
    product = make_product(avg_price_90d=None, avg_price_1y=None, price_history=None)
    assert pick_best([product]) is product


@pytest.mark.parametrize("seed", range(15))
def test_a_real_deal_wins_the_day(monkeypatch, seed):
    scenarios = {}
    generate = FakeFetcher.generate_product

    def remember(self, category, scenario, number=0):
        product = generate(self, category, scenario, number)
        scenarios[product["asin"]] = scenario
        return product

    monkeypatch.setattr(FakeFetcher, "generate_product", remember)
    best = pick_best(FakeFetcher(seed).fetch())
    assert scenarios[best["asin"]] == "real_deal"


@pytest.mark.parametrize("scenario", [name for name in SCENARIOS if name != "real_deal"])
def test_a_day_without_real_deals_posts_nothing(monkeypatch, scenario):
    monkeypatch.setattr("core.fetcher.fake_fetcher.SCENARIOS", {scenario: 1})
    for seed in range(5):
        assert pick_best(FakeFetcher(seed).fetch()) is None
