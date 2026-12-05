"""G-97: use intent, licence-restricted skills, and third-party notices.

There was no record of whether the work is commercial, no notice on a skill
whose model or data licence restricts commercial use, and no list of the
third-party components that ship. Settings -> Licensing records the intent;
such a skill carries a notice and, under a commercial intent, is not loaded
until someone confirms a licence for it; the notices are read from what
ships.
"""

from __future__ import annotations

import io
import json

from openai4s import licensing
from openai4s.config import Config, LLMConfig
from openai4s.host.skills import SkillService
from openai4s.server import gateway as gateway_mod
from openai4s.server import local_auth
from openai4s.store import get_store

RESTRICTED = """---
name: weights-nc
description: Predict things with a research-only model.
license: MIT
commercial_use: restricted
commercial_use_note: The model weights are released for non-commercial research only.
---
# weights-nc
Load the weights and predict.
"""


class _Hub:
    def emitter(self, root_frame_id):
        return lambda event: None

    def broadcast(self, root_frame_id, event):
        return None


def _cfg(tmp_path):
    return Config(
        data_dir=tmp_path,
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
        max_turns=1,
    )


def _user_skill(cfg):
    root = cfg.data_dir / "user-skills" / "weights-nc"
    root.mkdir(parents=True)
    (root / "SKILL.md").write_text(RESTRICTED, "utf-8")
    return root


def test_a_restricted_skill_is_refused_under_commercial_intent_until_confirmed(
    tmp_path,
):
    cfg = _cfg(tmp_path)
    cfg.ensure_dirs()
    _user_skill(cfg)
    store = get_store(cfg.db_path)
    skills = SkillService(cfg)

    # No intent recorded: loaded, with the notice.
    loaded = skills.load("weights-nc")
    assert "error" not in loaded, loaded
    assert "non-commercial research only" in loaded["license_notice"]

    licensing.set_use_intent(store, "commercial")
    refused = skills.load("weights-nc")
    assert "content" not in refused
    assert "Settings -> Licensing" in refused["error"]

    licensing.set_confirmed(
        store, "weights-nc", licensing.document_digest(RESTRICTED), True
    )
    again = skills.load("weights-nc")
    assert again["content"].startswith("---")
    assert "license_notice" in again

    # An unrestricted bundled skill is untouched by any of this.
    plain = skills.load("literature-review")
    assert "license_notice" not in plain and "error" not in plain


def _api(tmp_path):
    cfg = _cfg(tmp_path)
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

    return cfg, runner, call


def test_the_licensing_route_records_intent_and_confirmations(tmp_path):
    cfg, runner, call = _api(tmp_path)
    try:
        _user_skill(cfg)
        first = call("GET", "/licensing")
        assert first["code"] == 200
        assert first["body"]["use_intent"] == ""
        digest = licensing.document_digest(RESTRICTED)
        assert first["body"]["restricted_skills"] == [
            {
                "name": "weights-nc",
                "digest": digest,
                "note": "The model weights are released for non-commercial research only.",
                "license": "MIT",
                "confirmed": False,
            }
        ]
        set_intent = call("PUT", "/licensing", {"use_intent": "commercial"})
        assert set_intent["body"]["use_intent"] == "commercial"
        confirm = {"name": "weights-nc", "digest": digest, "confirmed": True}
        confirmed = call("PUT", "/licensing", {"confirm": confirm})
        assert confirmed["body"]["restricted_skills"][0]["confirmed"] is True
        assert call("PUT", "/licensing", {"use_intent": "sometimes"})["code"] == 400
        for bad in (
            {"name": "x", "digest": digest, "confirmed": "yes"},
            {"name": "weights-nc", "confirmed": True},
            {"name": "weights-nc", "digest": digest[:12], "confirmed": True},
            {"name": "weights-nc", "digest": digest.upper(), "confirmed": True},
        ):
            assert call("PUT", "/licensing", {"confirm": bad})["code"] == 400, bad
    finally:
        runner.close()


def test_third_party_notices_are_read_from_what_ships(tmp_path):
    cfg = _cfg(tmp_path)
    rows = licensing.third_party(cfg.skills_dir)
    names = {row["name"]: row for row in rows}
    assert names["3Dmol.js"]["license"] == "BSD-3-Clause"
    assert names["Ketcher"]["version"] == "3.7.0"
    assert names["KaTeX"]["license"] == "MIT"
    # H-97: the genome browser's library ships in the build.
    assert names["igv.js"]["license"] == "MIT"
    # The bundled collection and adapted skills, from their own metadata.
    assert names["bioskills"]["license"].startswith("MIT")
    assert names["is-qualitative-analysis"]["kind"] == "skill"
    assert all(row["license"] for row in rows if row["kind"] == "web")
