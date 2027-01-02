# tests/test_deal_pipeline.py
# Runs main.py from the fetcher to the message, with delivery replaced.

import pytest

import main
from core.fetcher.fake_fetcher import FakeFetcher
from database.connections import get_connection


@pytest.fixture
def published(monkeypatch):
    """Collect the products that main.py would publish."""
    products = []

    class Recorder:
        def publish(self, product):
            products.append(product)
            return True

    monkeypatch.setattr(main, "publishers", [Recorder()])
    return products


def test_the_best_deal_is_saved_and_published(monkeypatch, published):
    monkeypatch.setattr(main, "fetcher", FakeFetcher(1))
    main.run()

    with get_connection() as connection:
        rows = connection.execute("SELECT asin, final_score FROM products").fetchall()
    assert len(rows) == 250
    assert all(0 <= row["final_score"] <= 1 for row in rows)
    assert published[0]["asin"] in {row["asin"] for row in rows}


def test_a_day_without_deals_is_published_too(monkeypatch, published):
    monkeypatch.setattr("core.fetcher.fake_fetcher.SCENARIOS", {"fake_discount": 1})
    monkeypatch.setattr(main, "fetcher", FakeFetcher(1))
    main.run()
    assert published == [None]


def test_a_failing_publisher_does_not_stop_the_run(monkeypatch, published):
    class Broken:
        def publish(self, product):
            raise RuntimeError("network down")

    monkeypatch.setattr(main, "fetcher", FakeFetcher(1))
    monkeypatch.setattr(main, "publishers", [Broken(), *main.publishers])
    main.run()
    assert len(published) == 1
