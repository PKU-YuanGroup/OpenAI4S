"""G-83: cluster profiles are edited from Settings, in the file the CLI reads.

They could only be written by hand into ``<data_dir>/cluster.toml``; the Web
view was read-only. The form's routes validate with the same reader the
daemon and ``openai4s cluster`` use, keep a backup, and write atomically.
"""

from __future__ import annotations

import json
import os
import stat

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.orchestration.slurm import profile_edit
from openai4s.orchestration.slurm.profiles import (
    EXAMPLE_CLUSTER_TOML,
    ClusterConfigError,
    load_cluster_config,
)
from openai4s.server import cluster_config_routes
from openai4s.server import gateway as gateway_mod
from openai4s.server.errors import GatewayError

DOC = {
    "name": "lab-cluster",
    "job_name_prefix": "openai4s",
    "profiles": [
        {
            "name": "gpu-batch",
            "partition": "gpu",
            "qos": "normal",
            "cpus": 16,
            "memory_mb": 65536,
            "gpus": 1,
            "walltime_s": 172800,
            "description": "Long unattended runs.",
        },
        {"name": "cpu-small", "partition": "cpu", "cpus": 2, "memory_mb": 4096},
    ],
}


def test_a_saved_document_is_what_the_cli_reads(tmp_path):
    profile_edit.save(tmp_path, DOC)
    config = load_cluster_config(tmp_path)
    assert sorted(config.profiles) == ["cpu-small", "gpu-batch"]
    batch = config.profiles["gpu-batch"]
    assert (batch.partition, batch.qos, batch.resources.cpus, batch.resources.gpus) == (
        "gpu",
        "normal",
        16,
        1,
    )
    assert profile_edit.editable_view(config)["profiles"][0]["walltime_s"] == 172800
    mode = stat.S_IMODE(os.stat(tmp_path / "cluster.toml").st_mode)
    assert mode == 0o600


def test_the_previous_file_is_kept_with_its_comments(tmp_path):
    (tmp_path / "cluster.toml").write_text(EXAMPLE_CLUSTER_TOML, encoding="utf-8")
    profile_edit.save(tmp_path, DOC)
    backup = (tmp_path / "cluster.toml.bak").read_text(encoding="utf-8")
    assert backup == EXAMPLE_CLUSTER_TOML


@pytest.mark.parametrize(
    "bad",
    [
        {"profiles": [{"name": "Bad Name"}]},
        {"profiles": [{"name": "a", "partition": 'gpu"\npartition = "x'}]},
        {"profiles": [{"name": "a", "partition": "gpu\\x"}]},
        {"profiles": [{"name": "a", "cpus": "4"}]},
        {"profiles": [{"name": "a", "cpus": 0}]},
        {"profiles": [{"name": "a"}, {"name": "a"}]},
        {"profiles": [{"name": "a", "api_token": "secret"}]},
        {"password": "secret"},
    ],
)
def test_a_value_the_reader_would_refuse_or_misread_is_refused_before_writing(
    tmp_path, bad
):
    with pytest.raises(ClusterConfigError):
        profile_edit.save(tmp_path, bad)
    assert not (tmp_path / "cluster.toml").exists()


def _setup(tmp_path):
    config = Config(
        data_dir=tmp_path, llm=LLMConfig(provider="deepseek", api_key="test-key")
    )

    class _Hub:
        def emitter(self, root_frame_id):
            return lambda event: None

        def broadcast(self, root_frame_id, event):
            return None

        def has_subscriber(self, root_frame_id):
            return False

        def drop_frame(self, root_frame_id):
            return None

    runner = gateway_mod.SessionRunner(config, _Hub(), start_idle_sweeper=False)
    handler = object.__new__(gateway_mod.make_handler(config, _Hub(), runner))
    return runner, handler


def _call(handler, method, path, *, body=None):
    replies: list[tuple] = []
    handler._query = lambda: {}
    handler._body = lambda: body if body is not None else {}
    handler._json = lambda value, code=200: replies.append((code, value))
    handler._api(method, path)
    return replies[-1]


def test_the_routes_read_write_and_say_a_restart_applies_it(tmp_path):
    runner, handler = _setup(tmp_path)
    try:
        code, body = _call(handler, "GET", "/cluster/config")
        assert code == 200
        assert body["exists"] is False and body["config"]["profiles"] == []
        assert body["restart_required"] is False
        code, body = _call(handler, "PUT", "/cluster/config", body={"config": DOC})
        assert code == 200 and body["saved"] is True
        assert [p["name"] for p in body["config"]["profiles"]] == [
            "gpu-batch",
            "cpu-small",
        ]
        assert body["restart_required"] is True
        with pytest.raises(GatewayError) as refused:
            _call(handler, "PUT", "/cluster/config", body={"config": {"profiles": "x"}})
        assert refused.value.code == 400
        assert refused.value.error_code == "invalid_cluster_config"
    finally:
        runner.store.close()


def test_a_broken_file_is_reported_not_hidden(tmp_path):
    (tmp_path / "cluster.toml").write_text(
        "[profiles.a]\nbogus = 1\n", encoding="utf-8"
    )
    view = cluster_config_routes.config_view(tmp_path, None)
    assert "unknown key" in view["error"]
    assert view["exists"] is True


def test_a_team_member_may_not_read_or_write_it(tmp_path, monkeypatch):
    runner, handler = _setup(tmp_path)
    try:
        monkeypatch.setattr(
            cluster_config_routes.team_policy, "enabled", lambda _h: True
        )
        monkeypatch.setattr(
            cluster_config_routes.team_policy, "is_admin", lambda _h: False
        )
        for method in ("GET", "PUT"):
            with pytest.raises(GatewayError) as refused:
                _call(handler, method, "/cluster/config", body={"config": DOC})
            assert refused.value.code == 403
        assert not (tmp_path / "cluster.toml").exists()
    finally:
        runner.store.close()


def test_the_member_view_still_names_no_queue(tmp_path):
    profile_edit.save(tmp_path, DOC)
    public = load_cluster_config(tmp_path).public()
    text = json.dumps(public)
    assert '"partition"' not in text and '"qos"' not in text


def test_the_routes_are_contract_inventory():
    from openai4s.server.contract import http_routes

    assert "/cluster/config" in http_routes()
