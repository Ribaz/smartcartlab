# core/scorer/pillar_scorer.py
# Scores products using the 5-pillar algorithm defined in CONTEXT.md.
# Each pillar returns a score between 0.0 and 1.0, or None when the product lacks
# the data for it. The final score is a weighted average of the available pillars.
#
# To swap the algorithm, create a new scorer class with score() and pick_best()
# and change only the import line in main.py.

import math
from datetime import UTC, datetime, timedelta
from typing import Dict, List

from config.settings import MIN_FINAL_SCORE, MIN_REVIEW_COUNT, MIN_REVIEW_SCORE

# Pillar weights — must sum to 1.0
# Reviews and utility together stay below MIN_FINAL_SCORE: a popular product with no
# real discount can never become the deal of the day.
WEIGHTS = {
    "price": 0.40,    # pillars 1+2: discount against the 90-day and 1-year averages
    "trend": 0.25,    # pillar 4: the price breaks its usual range
    "review": 0.20,   # pillar 3: review quality
    "utility": 0.15,  # pillar 5: affordable and often bought
}

# Discounts that earn the full score
FULL_PRICE_DISCOUNT = 0.40
FULL_TREND_DROP = 0.20

# The usual low is the price that was beaten only 10% of the time in the last year.
# With less history than this, the trend cannot be judged.
USUAL_LOW_SHARE = 0.10
HISTORY_DAYS = 365
MIN_HISTORY_DAYS = 90

# (full score, zero score) on a logarithmic scale
PRICE_RANGE = (50, 1_000)           # euros
SALES_RANK_RANGE = (100, 100_000)


class PillarScorer:

    def score(self, product: Dict) -> float:
        """
        Score a single product and return its final score (0.0 to 1.0).
        Called for each product individually in main.py.

        A pillar without data does not count, and its weight goes to the others.
        """
        pillars = self.score_pillars(product)
        available = {name: value for name, value in pillars.items() if value is not None}
        total_weight = sum(WEIGHTS[name] for name in available)
        if not total_weight:
            return 0.0
        return sum(WEIGHTS[name] * value for name, value in available.items()) / total_weight

    def score_pillars(self, product: Dict) -> Dict[str, float | None]:
        """Return the score of each pillar, None where data is missing."""
        return {
            "price": self._score_price(product),
            "trend": self._score_trend(product),
            "review": self._score_reviews(product),
            "utility": self._score_utility(product),
        }

    def pick_best(self, products: List[Dict]) -> Dict | None:
        """
        Return the highest-scoring product that meets minimum thresholds.
        Returns None if no product qualifies — no deal posted today.

        A discount must be proven: when the source provides price averages, products
        without them are left out. When it provides none at all, as a scraper does,
        every product competes on the data available.
        """
        needs_average = any(self._has_average(product) for product in products)
        qualified = [
            p for p in products
            if (p.get("review_score") or 0) >= MIN_REVIEW_SCORE
            and (p.get("review_count") or 0) >= MIN_REVIEW_COUNT
            and (p.get("final_score") or 0) >= MIN_FINAL_SCORE
            and (self._has_average(p) or not needs_average)
        ]
        if not qualified:
            return None
        return max(qualified, key=lambda p: p["final_score"])

    # --- Private scoring methods ---

    def _has_average(self, product: Dict) -> bool:
        return bool(product.get("avg_price_90d") or product.get("avg_price_1y"))

    def _score_price(self, product: Dict) -> float | None:
        """
        Pillars 1+2: how good is the current price against its averages?

        The smaller of the two discounts counts. A price raised weeks ago and then
        cut looks good against the last 90 days, but not against the whole year.
        """
        current = product.get("current_price")
        averages = [product.get("avg_price_90d"), product.get("avg_price_1y")]
        discounts = [(average - current) / average for average in averages if average and current]
        if not discounts:
            return None
        return _clamp(min(discounts) / FULL_PRICE_DISCOUNT)

    def _score_trend(self, product: Dict) -> float | None:
        """
        Pillar 4 (trend breaker): does the price break its usual range?

        Compares it with the usual low of the last year. A price that keeps jumping
        up and down, or that slowly declines, has already been this low.
        """
        current = product.get("current_price")
        usual_low = _usual_low(product.get("price_history"))
        if not current or usual_low is None:
            return None
        return _clamp((usual_low - current) / usual_low / FULL_TREND_DROP)

    def _score_reviews(self, product: Dict) -> float | None:
        """
        Pillar 3: review quality gate.
        Returns 0.0 if product does not meet minimum thresholds.
        """
        stars, count = product.get("review_score"), product.get("review_count")
        if stars is None or count is None:
            return None
        if count < MIN_REVIEW_COUNT or stars < MIN_REVIEW_SCORE:
            return 0.0
        return _clamp((stars - MIN_REVIEW_SCORE) / (5.0 - MIN_REVIEW_SCORE))

    def _score_utility(self, product: Dict) -> float | None:
        """
        Pillar 5 (essential weight): is it something many people can use and buy?

        Averages how affordable the product is and how often it sells. Running shoes
        beat a 4,000 euro fridge, even when the fridge has the bigger discount.
        """
        scores = []
        if product.get("current_price"):
            scores.append(_log_scale(product["current_price"], *PRICE_RANGE))
        if product.get("sales_rank"):
            scores.append(_log_scale(product["sales_rank"], *SALES_RANK_RANGE))
        return sum(scores) / len(scores) if scores else None


def _clamp(value: float) -> float:
    return max(0.0, min(value, 1.0))


def _log_scale(value: float, best: float, worst: float) -> float:
    """Return 1.0 up to best, 0.0 from worst on, and a logarithmic scale between."""
    return _clamp(1 - math.log(value / best) / math.log(worst / best))


def _usual_low(history: List[tuple] | None) -> float | None:
    """
    Return the price that was beaten only 10% of the time in the last year.
    Time out of stock does not count. None when there is too little history.
    """
    if not history:
        return None

    now = datetime.now(UTC)
    start = now - timedelta(days=HISTORY_DAYS)
    ends = [moment for moment, _ in history[1:]] + [now]
    durations = []

    for (moment, price), end in zip(history, ends):
        days = (end - max(moment, start)) / timedelta(days=1)
        if price and days > 0:
            durations.append((price, days))

    total = sum(days for _, days in durations)
    if total < MIN_HISTORY_DAYS:
        return None

    elapsed = 0.0
    for price, days in sorted(durations):
        elapsed += days
        if elapsed >= total * USUAL_LOW_SHARE:
            return price
    return None
