"""G-76: the prompt, the Security panel and diagnostics say what Cells can reach.

Where Cells get the Host egress proxy (macOS Seatbelt, single-user, egress
mode not off) the networking paragraph names the reachable hosts and the way
to ask for another; everywhere else with raw network blocked -- Linux
bubblewrap, team mode, off -- it keeps saying Cells have no network, word for
word as before. Where no Cell would run at all, none of them calls the network
open.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from openai4s import egress
from openai4s.kernel.constraints import kernel_constraints_note
from openai4s.prompts import (
    WEB_NETWORK_HOST_ONLY,
    WEB_NETWORK_NO_CELLS,
    WEB_NETWORK_OPEN,
    web_network_proxy_paragraph,
    web_networking_paragraph,
)
from openai4s.security import egress_proxy as ep

_SEATBELT = {"mode": "auto", "backend": "macOS Seatbelt", "raw_network": False}
_BWRAP = {"mode": "auto", "backend": "bubblewrap", "raw_network": False}
_RAW = {"mode": "auto", "backend": "macOS Seatbelt", "raw_network": True}


@pytest.fixture(autouse=True)
def _ask(monkeypatch):
    from openai4s.security import wsl

    monkeypatch.setenv("OPENAI4S_EGRESS", "ask")
    monkeypatch.delenv("OPENAI4S_TEAM_MODE", raising=False)
    monkeypatch.delenv("OPENAI4S_ALLOW_NETWORK", raising=False)
    monkeypatch.setattr(wsl, "is_wsl", lambda: False)
    egress.reset_grants()
    yield
    egress.reset_grants()


def test_the_expected_cell_network_follows_platform_mode_and_team(monkeypatch):
    from openai4s.security import wsl

    assert ep.expected_cell_network(_SEATBELT) == {
        "state": "proxy",
        "reason": "seatbelt_loopback_proxy",
        "if_self_test_fails": "open",
    }
    assert ep.expected_cell_network(_BWRAP) == {
        "state": "proxy",
        "reason": "bubblewrap_unix_socket_bridge",
        "if_self_test_fails": "open",
    }
    assert ep.expected_cell_network(_RAW)["state"] == "open"
    monkeypatch.setattr(wsl, "is_wsl", lambda: True)
    assert ep.expected_cell_network(_BWRAP) == {
        "state": "none",
        "reason": "wsl_no_bridge",
        "if_self_test_fails": "open",
    }
    assert web_networking_paragraph(_BWRAP) == WEB_NETWORK_HOST_ONLY


def test_team_mode_and_off_mode_keep_cells_offline(monkeypatch):
    monkeypatch.setenv("OPENAI4S_TEAM_MODE", "1")
    assert ep.expected_cell_network(_SEATBELT) == {
        "state": "none",
        "reason": "team_mode",
        # A team kernel never runs without its sandbox.
        "if_self_test_fails": "no_cells",
    }
    monkeypatch.delenv("OPENAI4S_TEAM_MODE")
    monkeypatch.setenv("OPENAI4S_EGRESS", "off")
    assert ep.expected_cell_network(_SEATBELT)["reason"] == "egress_off"


_NO_SANDBOX = {"mode": "off", "backend": None, "raw_network": False}
_OTHER = {"mode": "auto", "backend": "another sandbox", "raw_network": False}
_REQUIRED = {"mode": "enforce", "backend": "macOS Seatbelt", "raw_network": False}
_REQUIRED_MISSING = {"mode": "enforce", "backend": None, "raw_network": False}
_AUTO_MISSING = {"mode": "auto", "backend": None, "raw_network": False}
_MISSPELT = {"mode": "strict", "backend": None, "raw_network": False}

#: Every answer, with a configuration that gives it: the posture, the settings,
#: the host, then the state, its reason, and the state where the self-test a
#: kernel runs at its start fails. Settings -> Diagnostics words a reason only
#: together with its state, so a reason that moved to another state would lose
#: its sentence there.
_ANSWERS = [
    (_RAW, {}, "", ("open", "raw_network_or_no_sandbox", "open")),
    (_AUTO_MISSING, {}, "", ("open", "raw_network_or_no_sandbox", "open")),
    (
        _NO_SANDBOX,
        {"OPENAI4S_EGRESS": "off"},
        "",
        ("open", "raw_network_or_no_sandbox", "open"),
    ),
    (_SEATBELT, {}, "", ("proxy", "seatbelt_loopback_proxy", "open")),
    (_BWRAP, {}, "", ("proxy", "bubblewrap_unix_socket_bridge", "open")),
    (_REQUIRED, {}, "", ("proxy", "seatbelt_loopback_proxy", "no_cells")),
    (
        _SEATBELT,
        {"OPENAI4S_EGRESS": "allowlist"},
        "",
        ("proxy", "seatbelt_loopback_proxy", "no_cells"),
    ),
    (_SEATBELT, {"OPENAI4S_EGRESS": "off"}, "", ("none", "egress_off", "open")),
    (
        _SEATBELT,
        {"OPENAI4S_ALLOW_NETWORK": "0"},
        "",
        ("none", "network_disabled", "open"),
    ),
    (_SEATBELT, {"OPENAI4S_TEAM_MODE": "1"}, "", ("none", "team_mode", "no_cells")),
    (_BWRAP, {}, "WSL", ("none", "wsl_no_bridge", "open")),
    (_OTHER, {}, "", ("none", "unsupported_backend", "open")),
    (_MISSPELT, {}, "", ("no_cells", "sandbox_setting_invalid", "no_cells")),
    (_REQUIRED_MISSING, {}, "", ("no_cells", "sandbox_unavailable", "no_cells")),
    (
        _NO_SANDBOX,
        {"OPENAI4S_TEAM_MODE": "1"},
        "",
        ("no_cells", "sandbox_unavailable", "no_cells"),
    ),
    (
        _NO_SANDBOX,
        {"OPENAI4S_EGRESS": "allowlist"},
        "",
        ("no_cells", "allowlist_needs_sandbox", "no_cells"),
    ),
    (
        _RAW,
        {"OPENAI4S_EGRESS": "allowlist"},
        "",
        ("no_cells", "allowlist_needs_sandbox", "no_cells"),
    ),
    (_AUTO_MISSING, {}, "win32", ("no_cells", "platform_unsupported", "no_cells")),
]


@pytest.fixture(params=_ANSWERS, ids=lambda row: "-".join(row[3][1:]))
def answered(request, monkeypatch):
    """One row of ``_ANSWERS``, with its settings and its host in force."""

    from openai4s import platform_support
    from openai4s.security import wsl

    posture, env, host, answer = request.param
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(wsl, "is_wsl", lambda: host == "WSL")
    if host == "win32":
        monkeypatch.setattr(platform_support, "sys", SimpleNamespace(platform=host))
    return posture, answer


def test_each_configuration_gives_its_state_and_reason(answered):
    posture, (state, reason, if_self_test_fails) = answered
    assert ep.expected_cell_network(posture) == {
        "state": state,
        "reason": reason,
        "if_self_test_fails": if_self_test_fails,
    }


def test_no_state_or_reason_is_missing_from_those_answers():
    assert {answer[0] for *_config, answer in _ANSWERS} == ep.CELL_NETWORK_STATES
    assert {answer[1] for *_config, answer in _ANSWERS} == ep.CELL_NETWORK_REASONS


def test_a_self_test_already_seen_to_pass_settles_the_answer():
    passed = {**_SEATBELT, "self_test_passed": True}
    assert ep.expected_cell_network(passed) == {
        "state": "proxy",
        "reason": "seatbelt_loopback_proxy",
        "if_self_test_fails": "proxy",
    }


def test_the_prompt_makes_the_claim_that_answer_makes(answered):
    """Both network passages, for every answer there is.

    Where no Cell runs they used to call the network open: the model was told
    to fetch data with ``host.bash`` in a kernel that never starts.
    """

    posture, (state, _reason, _if_self_test_fails) = answered
    paragraph = web_networking_paragraph(posture)
    note = kernel_constraints_note(posture=dict(posture))
    claims = {
        "open": (WEB_NETWORK_OPEN, "direct network from Cells may work here"),
        "proxy": (web_network_proxy_paragraph(), "goes through the kernel's egress"),
        "none": (WEB_NETWORK_HOST_ONLY, "with direct network blocked"),
        "no_cells": (WEB_NETWORK_NO_CELLS, "expected to be refused"),
    }
    assert paragraph == claims[state][0]
    for named, (_text, words) in claims.items():
        assert (words in note) is (named == state), (named, note)


def test_the_prompt_says_why_no_cell_runs_and_what_still_works():
    note = kernel_constraints_note(posture=dict(_REQUIRED_MISSING))
    assert "must run inside an OS sandbox" in note
    assert "do not retry" in note and "tell the user" in note
    assert "web_search, web_fetch, web_download and science_search" in note
    # Not as calls from a python cell, which would be refused too.
    assert "host.web_fetch" not in note
    assert "Networking is AVAILABLE" not in WEB_NETWORK_NO_CELLS
    assert "host.web_" not in WEB_NETWORK_NO_CELLS


def test_the_proxy_paragraph_names_the_reachable_hosts_and_the_way_to_ask():
    text = web_networking_paragraph(_SEATBELT)
    assert text == web_network_proxy_paragraph()
    assert "egress proxy" in text
    assert "`request_network_access`" in text
    assert "403" in text
    assert "Package indexes" in text and "NCBI / NIH" in text
    assert "ports 80 and 443" in text
    # Not the no-network wording, and not the open-kernel wording.
    assert "NO direct network" not in text
    assert "fail with a connection error" not in text
    assert "Networking is AVAILABLE" not in text


def test_approved_domains_are_named_and_a_long_list_is_cut():
    egress.grant_domain("example.org")
    assert "approved (example.org)" in web_networking_paragraph(_SEATBELT)
    for index in range(12):
        egress.grant_domain(f"host{index:02d}.example.net")
    text = web_networking_paragraph(_SEATBELT)
    assert "and 3 more)" in text


def test_a_switched_off_category_is_not_named():
    text = web_network_proxy_paragraph(
        {"categories": ["Literature & preprints"], "granted": []}
    )
    assert "Package indexes" not in text
    assert "now: Literature & preprints" in text


@pytest.mark.parametrize(
    "posture, env",
    [
        (_BWRAP, {"OPENAI4S_TEAM_MODE": "1"}),
        (_SEATBELT, {"OPENAI4S_TEAM_MODE": "1"}),
        (_SEATBELT, {"OPENAI4S_EGRESS": "off"}),
        (_SEATBELT, {"OPENAI4S_ALLOW_NETWORK": "0"}),
    ],
)
def test_without_the_proxy_the_paragraph_still_says_no_network(
    monkeypatch, posture, env
):
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    assert web_networking_paragraph(posture) == WEB_NETWORK_HOST_ONLY


def test_raw_network_keeps_the_open_paragraph():
    assert web_networking_paragraph(_RAW) == WEB_NETWORK_OPEN


def test_the_kernel_environment_note_agrees(monkeypatch):
    for posture in (_SEATBELT, _BWRAP):
        proxy = kernel_constraints_note(posture=dict(posture))
        assert "egress proxy" in proxy and "request_network_access" in proxy
        assert "fail with a connection error" not in proxy
        assert web_networking_paragraph(posture) == web_network_proxy_paragraph()
    monkeypatch.setenv("OPENAI4S_TEAM_MODE", "1")
    team = kernel_constraints_note(posture=dict(_BWRAP))
    assert "direct network blocked" in team
    assert "fail with a connection error" in team
    assert "egress proxy" not in team


def test_the_cli_prompt_describes_the_kernel_the_cli_starts(monkeypatch, tmp_path):
    """Team mode isolates the kernels a daemon starts, not a CLI agent's own.

    With the sandbox off a daemon's kernels are refused and the agent's runs,
    so the same environment gives the two prompts different answers.
    """

    from openai4s.agent import Agent
    from openai4s.security.sandbox import KernelReadIsolation

    monkeypatch.setenv("OPENAI4S_TEAM_MODE", "1")
    monkeypatch.setenv("OPENAI4S_KERNEL_SANDBOX", "off")
    agent = Agent(use_skills=False, allow_delegate=False)
    assert "direct network from Cells may work here" in agent._system_prompt()
    assert "expected to be refused" in kernel_constraints_note()
    agent.read_isolation = KernelReadIsolation((tmp_path,))
    assert "expected to be refused" in agent._system_prompt()


def test_the_composed_web_prompt_carries_the_proxy_paragraph_once():
    from openai4s.server import gateway as gateway_mod

    composed = gateway_mod._gateway_prompt_extra(dict(_SEATBELT))
    assert composed.count(web_network_proxy_paragraph()) == 1
    assert WEB_NETWORK_HOST_ONLY not in composed


def test_diagnostics_report_the_kernel_network_and_archive_it(tmp_path):
    from openai4s.config import Config
    from openai4s.diagnostics import (
        _KERNEL_NETWORK_REASONS,
        archive_safe,
        passive_security_posture,
    )

    assert _KERNEL_NETWORK_REASONS == ep.CELL_NETWORK_REASONS
    security = passive_security_posture(Config(data_dir=tmp_path))
    network = security["resolved"]["kernel_network"]
    assert network["state"] in ep.CELL_NETWORK_STATES
    assert network["reason"] in ep.CELL_NETWORK_REASONS
    assert network["if_self_test_fails"] in ep.CELL_NETWORK_STATES
    archived = archive_safe({"security": security})["security"]
    assert archived["resolved"]["kernel_network"] == network


def test_every_answer_survives_the_archive(answered, monkeypatch):
    from openai4s import diagnostics

    posture, _answer = answered
    answer = ep.expected_cell_network(posture)
    monkeypatch.setattr(ep, "expected_cell_network", lambda: answer)
    resolved = {"kernel_network": diagnostics._resolved_kernel_network()}
    archived = diagnostics.archive_safe({"security": {"resolved": resolved}})
    assert archived["security"]["resolved"] == {"kernel_network": answer}


def test_a_prediction_that_breaks_claims_neither_open_nor_restricted(monkeypatch):
    from openai4s import diagnostics

    def broken():
        raise RuntimeError("no posture")

    monkeypatch.setattr(ep, "expected_cell_network", broken)
    resolved = {"kernel_network": diagnostics._resolved_kernel_network()}
    assert set(resolved["kernel_network"]) == {"state", "reason", "if_self_test_fails"}
    assert set(resolved["kernel_network"].values()) == {"unknown"}
    archived = diagnostics.archive_safe({"security": {"resolved": resolved}})
    assert archived["security"]["resolved"] == resolved


def test_the_security_panel_projects_the_measured_proxy_state():
    from openai4s.server.workbench_state import SessionWorkbenchStateService

    kernel = SimpleNamespace(
        sandbox_status={
            "mode": "auto",
            "state": "enabled",
            "backend": "seatbelt",
            "enforced": True,
            "self_test_passed": True,
            "network_policy": "blocked",
            "egress_proxy": "on",
        }
    )
    service = SessionWorkbenchStateService.__new__(SessionWorkbenchStateService)
    service.store = SimpleNamespace()  # no persisted generations to fall back to
    view = service._sandbox("root", SimpleNamespace(kernel=kernel))
    assert view["egress_proxy"] == "on"
    assert view["network_policy"] == "blocked"
