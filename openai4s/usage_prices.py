"""G-129: prices the user entered per model, for an estimated cost on the Usage page.

OpenAI4S ships no price table: providers change prices, bill in different
currencies and give plan discounts, so a built-in number would be a guess
presented as a fact. The user enters, per model id, what a million new
input, cached input and output tokens cost them, in one currency. The Usage
page multiplies the recorded token counts by those prices and labels the
result an estimate; a model without a price adds no cost and is said to be
unpriced. The composer's token chip never shows a cost (owner rule).

Stored in the settings store under ``model_prices`` as
``{"currency": "USD", "models": {"<model id>": {"input": 2.0,
"cached": 0.5, "output": 8.0}}}``. ``cached`` may be absent: cached input is
then priced as new input, which over-states rather than under-states.
"""

from __future__ import annotations

import json
import math
import re
from typing import Any, Mapping

SETTING_KEY = "model_prices"
MAX_MODELS = 200
MAX_PRICE = 100_000.0
_CURRENCY = re.compile(r"[A-Z]{3}")
_PER = 1_000_000


def _price(value: Any, name: str, *, required: bool) -> float | None:
    if value is None or value == "":
        if required:
            raise ValueError(f"{name} price is required")
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} price must be a number")
    number = float(value)
    if not math.isfinite(number) or number < 0 or number > MAX_PRICE:
        raise ValueError(f"{name} price must be between 0 and {MAX_PRICE:g}")
    return number


def sanitize(body: Any) -> dict[str, Any]:
    """The prices from a request; ValueError for anything that is not one."""

    row = body if isinstance(body, Mapping) else {}
    currency = str(row.get("currency") or "USD").strip().upper()
    if not _CURRENCY.fullmatch(currency):
        raise ValueError("currency must be a three-letter code such as USD or CNY")
    models = row.get("models") or {}
    if not isinstance(models, Mapping):
        raise ValueError("models must be an object of model id -> prices")
    if len(models) > MAX_MODELS:
        raise ValueError(f"at most {MAX_MODELS} models can have a price")
    out: dict[str, dict[str, float]] = {}
    for raw_id, prices in models.items():
        model = str(raw_id or "").strip()
        if not model or len(model) > 200:
            raise ValueError("a model id must be 1-200 characters")
        if not isinstance(prices, Mapping):
            raise ValueError(f"prices for {model!r} must be an object")
        entry = {
            "input": _price(prices.get("input"), "input", required=True),
            "output": _price(prices.get("output"), "output", required=True),
        }
        cached = _price(prices.get("cached"), "cached", required=False)
        if cached is not None:
            entry["cached"] = cached
        out[model] = {
            key: float(value) for key, value in entry.items() if value is not None
        }
    return {"currency": currency, "models": out}


def load(store: Any) -> dict[str, Any]:
    raw = store.get_setting(SETTING_KEY)
    try:
        return sanitize(json.loads(raw) if raw else {})
    except (TypeError, ValueError):
        return {"currency": "USD", "models": {}}


def save(store: Any, body: Any) -> dict[str, Any]:
    prices = sanitize(body)
    if prices["models"]:
        store.set_setting(SETTING_KEY, json.dumps(prices, sort_keys=True))
    else:
        store.delete_setting(SETTING_KEY)
    return prices


def call_cost(tokens: Mapping[str, int], price: Mapping[str, float]) -> float:
    """One call's estimated cost from its token split and the model's prices."""

    cached_price = price.get("cached", price["input"])
    return (
        tokens["fresh_input"] * price["input"]
        + tokens["cached_input"] * cached_price
        + tokens["output"] * price["output"]
    ) / _PER


__all__ = ["SETTING_KEY", "call_cost", "load", "sanitize", "save"]
