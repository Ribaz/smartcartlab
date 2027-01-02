# tests/test_telegram_publisher.py
# Checks the text sent to the Telegram channel. Nothing is delivered.

import pytest

from core.publisher import telegram_publisher as module


@pytest.fixture
def publish(monkeypatch):
    """Publish a product with a given Ollama answer and return the message sent."""

    def run(product, generated=None):
        sent = []
        monkeypatch.setattr(
            module, "send_telegram_message", lambda **kwargs: sent.append(kwargs) or True
        )
        monkeypatch.setattr(
            module.TelegramPublisher, "_generate_message", lambda self, product: generated
        )
        assert module.TelegramPublisher().publish(product)
        assert sent[0]["parse_mode"] == "HTML"
        return sent[0]["message"]

    return run


@pytest.fixture
def prompt_for(monkeypatch):
    """Return the prompt sent to Ollama for a product."""

    def run(product):
        prompts = []

        class Response:
            def raise_for_status(self):
                pass

            def json(self):
                return {"response": "ok"}

        def post(url, json, timeout):
            prompts.append(json["prompt"])
            return Response()

        monkeypatch.setattr(module.requests, "post", post)
        module.TelegramPublisher()._generate_message(product)
        return prompts[0]

    return run


def test_every_message_says_the_data_is_fake(publish, make_product):
    assert publish(None).endswith(module.DISCLAIMER)
    assert publish(make_product()).endswith(module.DISCLAIMER)
    assert publish(make_product(), generated="Offerta!").endswith(module.DISCLAIMER)


def test_a_day_without_deals_has_its_own_message(publish):
    assert "Nessuna offerta degna di nota oggi" in publish(None)


def test_special_characters_are_escaped(publish, make_product):
    assert "Solo &lt;10€ &amp; via" in publish(make_product(), generated="Solo <10€ & via")
    assert "Cavo &lt;2m &amp; USB" in publish(make_product(title="Cavo <2m & USB"))


def test_the_fallback_message_shows_price_and_average(publish, make_product):
    message = publish(make_product())
    assert "70.0€" in message and "100.0€" in message


def test_a_missing_average_is_left_out_of_the_message(publish, make_product):
    assert "None" not in publish(make_product(avg_price_90d=None))


def test_a_missing_average_is_left_out_of_the_prompt(prompt_for, make_product):
    assert "None" not in prompt_for(make_product(avg_price_90d=None))


def test_the_prompt_compares_the_price_with_the_average(prompt_for, make_product):
    assert "Costa 70.0€ invece di 100.0€" in prompt_for(make_product())
