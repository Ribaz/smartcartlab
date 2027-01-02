# core/fetcher/fake_fetcher.py
# Fake data fetcher for development and testing purposes.
# Returns the same product format as KeepaFetcher, with fictional products.
# No API keys or internet connection required.
#
# Every price comes from a generated one-year history, so the current price, the
# averages, and the history always agree. Each history follows a scenario that the
# scorer must tell apart (see SCENARIOS).
#
# To use instead of KeepaFetcher, change one line in main.py:
#   from core.fetcher.fake_fetcher import FakeFetcher as Fetcher

import logging
import random
from datetime import UTC, datetime, timedelta
from typing import Dict, List

logger = logging.getLogger(__name__)

# Same amount KeepaFetcher loads: see DETAILS_PER_CATEGORY there. Copied rather than
# imported, because importing keepa_fetcher would require the keepa package.
PRODUCTS_PER_CATEGORY = 50
HISTORY_DAYS = 365

# Share of products with a piece of data missing, as it happens with real sources
MISSING_DATA_RATE = 0.05
OUT_OF_STOCK_RATE = 0.10

# Scenario name -> how often it appears
SCENARIOS = {
    "stable": 30,         # steady price, no real discount
    "fake_discount": 20,  # raised weeks ago, now back to the usual price
    "slow_decline": 20,   # a little cheaper every few weeks, no sudden drop
    "yo_yo": 15,          # keeps jumping between a high and a low price
    "real_deal": 15,      # steady for a year, then a sudden drop
}

# Values Amazon shows as "bought in past month". Most products do not have one.
MONTHLY_SOLD_STEPS = (50, 100, 200, 300, 500, 1000, 2000, 5000)

# Root category (same names as KeepaFetcher.TARGET_CATEGORIES)
#   -> subcategory -> (brands, {product type: (lowest, highest usual price)})
CATALOG = {
    "Elettronica": {
        "Cuffie e audio": (
            ["Sony", "Bose", "JBL", "Sennheiser", "Jabra"],
            {"Cuffie Wireless": (50, 380), "Cuffie In-Ear": (20, 250),
             "Soundbar": (90, 700), "Altoparlante Bluetooth": (25, 250)},
        ),
        "TV e video": (
            ["Samsung", "LG", "Sony", "Philips"],
            {"TV 55 pollici OLED": (900, 1900), "TV 65 pollici QLED": (700, 2200),
             "Proiettore Full HD": (200, 900)},
        ),
        "Dispositivi indossabili": (
            ["Garmin", "Fitbit", "Xiaomi", "Huawei"],
            {"Smartwatch": (60, 450), "Fitness Tracker": (25, 150)},
        ),
        "Accessori": (
            ["Anker", "Belkin", "Hama"],
            {"Power Bank 20000mAh": (20, 70), "Caricatore Wireless": (12, 60)},
        ),
    },
    "Informatica": {
        "Archiviazione e memoria": (
            ["Samsung", "Crucial", "Kingston", "WD", "Seagate"],
            {"SSD 1TB": (60, 140), "SSD 2TB": (110, 250), "Hard Disk 4TB": (80, 150),
             "RAM 32GB DDR5": (80, 180)},
        ),
        "Periferiche": (
            ["Logitech", "Razer", "Corsair", "Trust"],
            {"Mouse Wireless": (12, 120), "Tastiera Meccanica": (40, 200),
             "Webcam 4K": (60, 220), "Hub USB-C": (20, 80)},
        ),
        "Monitor": (
            ["Dell", "LG", "Asus", "Acer"],
            {"Monitor 27 pollici": (130, 500), "Monitor 32 pollici": (200, 800)},
        ),
        "Reti": (
            ["TP-Link", "Netgear", "Asus"],
            {"Router Wi-Fi 6": (50, 280), "Switch 8 Porte": (18, 90)},
        ),
    },
    "Casa e cucina": {
        "Piccoli elettrodomestici": (
            ["Philips", "De'Longhi", "Tefal", "Rowenta"],
            {"Friggitrice ad Aria": (60, 250), "Macchina Caffè Capsule": (50, 200),
             "Bollitore Elettrico": (20, 70), "Tostapane": (20, 90)},
        ),
        "Pulizia della casa": (
            ["iRobot", "Dyson", "Xiaomi", "Rowenta"],
            {"Robot Aspirapolvere": (150, 900), "Scopa Elettrica": (100, 650)},
        ),
        "Grandi elettrodomestici": (
            ["Bosch", "Whirlpool", "Electrolux", "Samsung"],
            {"Lavatrice 8kg": (350, 900), "Frigorifero Americano": (1100, 4000),
             "Asciugatrice": (400, 1100)},
        ),
    },
    "Giochi e giocattoli": {
        "Costruzioni": (
            ["Lego"],
            {"Set Technic": (20, 400), "Set Icons": (50, 350), "Set City": (10, 120)},
        ),
        "Giochi da tavolo": (
            ["Hasbro", "Mattel", "Ravensburger"],
            {"Gioco da Tavolo": (15, 60), "Puzzle 1000 Pezzi": (10, 25)},
        ),
    },
    "Sport e attività all'aperto": {
        "Fitness": (
            ["Domyos", "Gorilla Sports", "Amazon Basics"],
            {"Kettlebell 16kg": (25, 70), "Tappeto Yoga": (10, 50),
             "Panca Regolabile": (60, 250)},
        ),
        "Corsa": (
            ["Adidas", "Asics", "Nike", "Brooks"],
            {"Scarpe Running": (50, 180), "Giacca Running": (30, 120)},
        ),
    },
}


class FakeFetcher:

    def __init__(self, seed: int | None = None):
        """With a seed, the same products are generated on every run."""
        self.random = random.Random(seed)

    def fetch(self) -> List[Dict]:
        """Generate fake products for every category, as KeepaFetcher returns them."""
        categories = [name for name in CATALOG for _ in range(PRODUCTS_PER_CATEGORY)]
        numbers = self.random.sample(range(1_000_000), len(categories))
        products = []

        for category, number in zip(categories, numbers):
            scenario = self.random.choices(
                list(SCENARIOS), weights=list(SCENARIOS.values())
            )[0]
            product = self.generate_product(category, scenario, number)
            self._drop_some_data(product)
            products.append(product)

        logger.info("Generated %s fake products.", len(products))
        return products

    def generate_product(self, category: str, scenario: str, number: int = 0) -> Dict:
        """Generate one complete product whose price follows the given scenario."""
        subcategory, (brands, types) = self.random.choice(list(CATALOG[category].items()))
        product_type, price_range = self.random.choice(list(types.items()))

        now = datetime.now(UTC).replace(second=0, microsecond=0)
        history = self._generate_history(scenario, self.random.uniform(*price_range), now)
        review_count = self._generate_review_count()
        sales_rank = max(1, round(500_000 / review_count * self.random.uniform(0.3, 3)))

        # "FAKE" keeps the 10 characters of an ASIN without matching a real product.
        asin = f"FAKE{number:06d}"

        return {
            "asin":          asin,
            "title":         f"{self.random.choice(brands)} {product_type}",
            "category":      category,
            "subcategory":   subcategory,
            "current_price": history[-1][1],
            "avg_price_90d": _time_weighted_average(history, 90, now),
            "avg_price_1y":  _time_weighted_average(history, HISTORY_DAYS, now),
            "price_history": history,
            "review_score":  self._generate_review_score(),
            "review_count":  review_count,
            "sales_rank":    sales_rank,
            "monthly_sold":  self._generate_monthly_sold(sales_rank),
            "image_url":     None,
            "product_link":  f"https://www.amazon.it/dp/{asin}",
            "final_score":   None,
        }

    # --- Price history ---

    def _generate_history(self, scenario: str, price: float, now: datetime) -> List[tuple]:
        """
        Return one year of (UTC datetime, price) changes, oldest first.

        Like the deals Keepa returns, the last change is less than one day old.
        """
        last = self.random.uniform(0.05, 1)  # days ago

        if scenario == "stable":
            changes = self._steady(price, HISTORY_DAYS, last)
            changes.append((last, price * self.random.uniform(0.96, 0.99)))

        elif scenario == "fake_discount":
            raised = self.random.uniform(30, 60)
            changes = self._steady(price, HISTORY_DAYS, raised)
            changes += self._steady(price * self.random.uniform(1.25, 1.5), raised, last)
            changes.append((last, price * self.random.uniform(0.97, 1.03)))

        elif scenario == "slow_decline":
            total_drop = self.random.uniform(0.25, 0.45)
            days = [HISTORY_DAYS]
            while days[-1] > last + 25:
                days.append(days[-1] - self.random.uniform(10, 25))
            days.append(last)
            changes = [(day, price * (1 - total_drop * (1 - day / HISTORY_DAYS))) for day in days]

        elif scenario == "yo_yo":
            low = price * self.random.uniform(0.7, 0.85)
            changes = [(last, low)]
            while changes[0][0] < HISTORY_DAYS:  # built backwards, ending on the low price
                day = min(changes[0][0] + self.random.uniform(3, 10), HISTORY_DAYS)
                changes.insert(0, (day, price if changes[0][1] == low else low))

        elif scenario == "real_deal":
            changes = self._steady(price, HISTORY_DAYS, last)
            changes.append((last, price * self.random.uniform(0.55, 0.8)))

        else:
            raise ValueError(f"Unknown scenario: {scenario}")

        if self.random.random() < OUT_OF_STOCK_RATE:
            self._add_out_of_stock(changes)

        history: List[tuple] = []
        for day, value in changes:
            value = None if value is None else _retail_price(value)
            if not history or value != history[-1][1]:  # keep only actual changes
                history.append((now - timedelta(days=day), value))

        latest = now - timedelta(days=last)
        if history[-1][0] != latest:  # rounding can hide the last change
            history.append((latest, round(history[-1][1] - 0.10, 2)))
        return history

    def _steady(self, price: float, start: float, end: float) -> List[tuple]:
        """Return small price changes, within 2%, between two moments in days ago."""
        changes = [(start, price)]
        day = start - self.random.uniform(15, 60)
        while day > end:
            changes.append((day, price * self.random.uniform(0.98, 1.02)))
            day -= self.random.uniform(15, 60)
        return changes

    def _add_out_of_stock(self, changes: List[tuple]) -> None:
        """Make the product unavailable for a few days between two price changes."""
        index = self.random.randrange(len(changes) - 1)
        day, price = changes[index]
        gap = day - changes[index + 1][0]
        out = day - gap / 3
        changes[index + 1:index + 1] = [(out, None), (out - min(gap / 3, 10), price)]

    # --- Reviews and sales ---

    def _generate_review_score(self) -> float:
        low, high = self.random.choices(
            [(1.0, 2.9), (3.0, 3.7), (3.8, 4.4), (4.5, 5.0)], weights=[5, 15, 45, 35]
        )[0]
        return round(self.random.uniform(low, high), 1)

    def _generate_review_count(self) -> int:
        low, high = self.random.choices(
            [(1, 49), (50, 500), (501, 5000), (5001, 50000)], weights=[20, 40, 30, 10]
        )[0]
        return self.random.randint(low, high)

    def _generate_monthly_sold(self, sales_rank: int) -> int | None:
        """Best sellers usually show a number, the others do not."""
        if self.random.random() > (0.8 if sales_rank < 1000 else 0.1):
            return None
        half = len(MONTHLY_SOLD_STEPS) // 2
        return self.random.choice(
            MONTHLY_SOLD_STEPS[half:] if sales_rank < 200 else MONTHLY_SOLD_STEPS[:half]
        )

    # --- Missing data ---

    def _drop_some_data(self, product: Dict) -> None:
        """Remove some values from a few products: the scorer must cope with it."""
        if self.random.random() > MISSING_DATA_RATE:
            return
        for key in self.random.choice(
            [
                ("review_score", "review_count"),
                ("price_history", "avg_price_90d", "avg_price_1y"),
                ("sales_rank", "monthly_sold"),
            ]
        ):
            product[key] = None


def _retail_price(value: float) -> float:
    """Round to a shop price, such as 49.99 or 50.49."""
    return round(round(value, 1) - 0.01, 2)


def _time_weighted_average(history: List[tuple], days: int, now: datetime) -> float | None:
    """Average the price over the last days, ignoring the time out of stock."""
    start = now - timedelta(days=days)
    ends = [moment for moment, _ in history[1:]] + [now]
    total = weight = 0.0

    for (moment, price), end in zip(history, ends):
        seconds = (end - max(moment, start)).total_seconds()
        if price is not None and seconds > 0:
            total += price * seconds
            weight += seconds

    return round(total / weight, 2) if weight else None
