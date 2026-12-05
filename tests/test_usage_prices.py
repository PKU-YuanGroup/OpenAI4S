"""G-129: an estimated cost on the Usage page, from prices the user entered.

No cost was shown anywhere, and the stored ``cost_usd`` was 0.0 for providers
without a price table. The user now enters, per model, what a million new
input, cached input and output tokens cost them; the Usage page multiplies
the recorded counts by those prices and labels the result an estimate. A
model without a price adds nothing and is counted as unpriced.
"""

from __future__ import annotations

import io
import json
import time

import pytest

from openai4s import usage_prices
from openai4s.config import Config, LLMConfig
from openai4s.server import gateway as gateway_mod
from openai4s.server import local_auth, usage_routes


class _Hub:
    def emitter(self, root_frame_id):
        return lambda event: None

    def broadcast(self, root_frame_id, event):
        return None


def _api(tmp_path):
    cfg = Config(
        data_dir=tmp_path,
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
        max_turns=1,
    )
    runner = gateway_mod.SessionRunner(cfg, _Hub(), start_idle_sweeper=False)
    handler_class = gateway_mod.make_handler(cfg, _Hub(), runner)
    token = local_auth.read_token(tmp_path) or ""

    def call(method, path, body=None):
        handler = object.__new__(handler_class)
        handler._correlation_id = "req-1"
        sent: dict = {}
        handler._send = (
            lambda code, payload, ctype, extra=None, security=None: sent.update(
                code=code, body=json.loads(payload.decode("utf-8"))
            )
        )
        handler.command = method
        handler.path = f"/api/v1{path}"
        raw = json.dumps(body or {}).encode("utf-8")
        handler.headers = {
            "Content-Length": str(len(raw)) if body is not None else "0",
            "Content-Type": "application/json",
            local_auth.TOKEN_HEADER: token,
        }
        handler.rfile = io.BytesIO(raw if body is not None else b"")
        handler._route(method)
        return sent

    return runner, call


def _seed(store):
    now = int(time.time() * 1000)
    fid = store.new_frame(kind="turn", project_id="default", status="done")
    for model, usage in (
        (
            "priced-model",
            {
                "input_tokens": 1_000_000,
                "cache_read": 600_000,
                "output_tokens": 100_000,
            },
        ),
        ("priced-model", None),
        ("free-model", {"input_tokens": 50, "output_tokens": 5}),
    ):
        store.append_action_group(
            root_frame_id=fid,
            turn_id="t",
            kind="native_tools",
            model=model,
            usage=usage,
            created_at=now - 1000,
        )
    return fid


def test_prices_are_validated_and_cached_input_defaults_to_the_input_price():
    clean = usage_prices.sanitize(
        {"currency": "cny", "models": {" m ": {"input": 2, "output": 8}}}
    )
    assert clean == {"currency": "CNY", "models": {"m": {"input": 2.0, "output": 8.0}}}
    tokens = {"fresh_input": 1_000_000, "cached_input": 1_000_000, "output": 0}
    # No cached price: cached input is priced as new input (never under-stated).
    assert usage_prices.call_cost(tokens, clean["models"]["m"]) == pytest.approx(4.0)
    with_cached = {"input": 2.0, "cached": 0.5, "output": 8.0}
    assert usage_prices.call_cost(tokens, with_cached) == pytest.approx(2.5)
    for bad in (
        {"models": {"m": {"input": -1, "output": 1}}},
        {"models": {"m": {"input": "2", "output": 1}}},
        {"models": {"m": {"output": 1}}},
        {"models": {"m": {"input": float("inf"), "output": 1}}},
        {"currency": "dollars", "models": {}},
        {"models": {"": {"input": 1, "output": 1}}},
        {"models": ["m"]},
    ):
        with pytest.raises(ValueError):
            usage_prices.sanitize(bad)


def test_the_usage_page_estimates_cost_only_for_priced_models(tmp_path):
    runner, call = _api(tmp_path)
    try:
        _seed(runner.store)
        before = call("GET", "/usage?days=7")["body"]
        assert before["cost_estimate"] is None
        assert "cost" not in before["total"]

        saved = call(
            "PUT",
            "/usage/prices",
            {
                "currency": "USD",
                "models": {"priced-model": {"input": 2, "cached": 0.5, "output": 8}},
            },
        )
        assert saved["code"] == 200
        assert saved["body"]["known_models"] == ["free-model", "priced-model"]

        after = call("GET", "/usage?days=7")["body"]
        assert after["cost_estimate"] == {
            "currency": "USD",
            "priced_models": ["priced-model"],
        }
        # 400k new x $2 + 600k cached x $0.5 + 100k out x $8, per million.
        expected = (400_000 * 2 + 600_000 * 0.5 + 100_000 * 8) / 1_000_000
        assert after["total"]["cost"] == pytest.approx(expected)
        # The unreported call and the unpriced model add nothing and are named.
        assert after["total"]["unpriced_calls"] == 2
        models = {row["model"]: row for row in after["models"]}
        assert models["free-model"]["cost"] == 0
        assert models["free-model"]["unpriced_calls"] == 1
        assert after["sessions"][0]["cost"] == pytest.approx(expected)
        # Every day carries the fields, called or not.
        assert all("cost" in day for day in after["days"])

        refused = call(
            "PUT", "/usage/prices", {"models": {"m": {"input": -3, "output": 1}}}
        )
        assert refused["code"] == 400
        # Clearing every price removes the estimate again.
        call("PUT", "/usage/prices", {"currency": "USD", "models": {}})
        assert call("GET", "/usage?days=7")["body"]["cost_estimate"] is None
        assert call("GET", "/usage/prices")["body"]["models"] == {}
    finally:
        runner.close()


def test_the_routes_are_declared():
    names = {spec.name for spec in usage_routes.ROUTES}
    assert names == {"usage.get", "usage.prices.get", "usage.prices.put"}
