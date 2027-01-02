# tests/conftest.py
# Shared fixtures. Keeps every test away from the network and from real data.

import os
import tempfile
import urllib.request
from datetime import UTC, datetime, timedelta

# Set before config.settings is imported. Values already in the environment win over
# .env, so no test can use real credentials, databases, or the real channel.
_DATA_DIR = tempfile.mkdtemp(prefix="smartcartlab-tests-")
os.environ.update(
    DB_PATH=os.path.join(_DATA_DIR, "deals.db"),
    SOCIAL_DB_PATH=os.path.join(_DATA_DIR, "social.db"),
    TASK_DB_PATH=os.path.join(_DATA_DIR, "tasks.db"),
    KEEPA_API_KEY="test-key",
    TELEGRAM_BOT_TOKEN="",
    TELEGRAM_CHANNEL_ID="",
    TELEGRAM_ADMIN_CHAT_ID="",
    WORDPRESS_URL="",
    MASTODON_ACCESS_TOKEN="",
    FACEBOOK_ACCESS_TOKEN="",
    DASHBOARD_USER="admin",
    DASHBOARD_PASSWORD="",
)

import pytest  # noqa: E402
import requests  # noqa: E402

from database import connections  # noqa: E402


@pytest.fixture(autouse=True)
def block_network(monkeypatch):
    """Fail any test that tries to make a real HTTP request."""

    def refuse(*args, **kwargs):
        raise AssertionError(f"A test tried to reach the network: {args[-1]}")

    monkeypatch.setattr(requests.Session, "request", refuse)
    monkeypatch.setattr(urllib.request, "urlopen", refuse)


@pytest.fixture(autouse=True)
def empty_databases(monkeypatch, tmp_path):
    """Give every test its own empty databases."""
    for name in ("DB_PATH", "SOCIAL_DB_PATH", "TASK_DB_PATH"):
        monkeypatch.setattr(connections, name, str(tmp_path / f"{name.lower()}.db"))


@pytest.fixture
def make_history():
    """Build a price history from (days ago, price) pairs, oldest first."""
    now = datetime.now(UTC)
    return lambda *changes: [(now - timedelta(days=days), price) for days, price in changes]


@pytest.fixture
def make_product(make_history):
    """Build a good deal: 30% off after a year at the same price."""

    def build(**changes):
        product = {
            "asin": "FAKE000001",
            "title": "Cuffie Wireless",
            "category": "Elettronica",
            "subcategory": "Cuffie e audio",
            "current_price": 70.0,
            "avg_price_90d": 100.0,
            "avg_price_1y": 100.0,
            "price_history": make_history((365, 100.0), (0.5, 70.0)),
            "review_score": 4.5,
            "review_count": 900,
            "sales_rank": 1000,
            "monthly_sold": None,
            "image_url": None,
            "product_link": "https://www.amazon.it/dp/FAKE000001",
            "final_score": None,
        }
        return {**product, **changes}

    return build
