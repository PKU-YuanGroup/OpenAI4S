"""G-18: no conda-family tool on PATH no longer means "install one yourself".

The provisioning job fetches the official micromamba into ``<data_dir>/bin``
and refuses anything whose SHA-256 is not the pinned one. Every download here
is a ``file://`` URL in a temporary directory: nothing is fetched or run.
"""

from __future__ import annotations

import hashlib
import os
import re
import stat
from pathlib import Path

import pytest

from openai4s.kernel import env_provision as ep
from openai4s.kernel import micromamba as mm

FAKE = b"#!/bin/sh\necho not really micromamba\n"


def _release(tmp_path: Path, payload: bytes = FAKE) -> str:
    """A local 'release' directory and the URL template that reads from it."""
    release = tmp_path / "release" / mm.RELEASE_TAG
    release.mkdir(parents=True)
    (release / "micromamba-osx-arm64").write_bytes(payload)
    return (tmp_path / "release").as_uri() + "/{tag}/micromamba-{platform}"


def _pinned(payload: bytes = FAKE) -> dict:
    return {"osx-arm64": (hashlib.sha256(payload).hexdigest(), len(payload))}


def test_the_pinned_table_names_the_release_and_four_platforms():
    assert re.fullmatch(r"\d+\.\d+\.\d+-\d+", mm.RELEASE_TAG)
    assert set(mm.PINNED) == {"linux-64", "linux-aarch64", "osx-64", "osx-arm64"}
    for digest, size in mm.PINNED.values():
        assert re.fullmatch(r"[0-9a-f]{64}", digest)
        assert size > 1_000_000
    assert mm.RELEASE_URL.startswith(
        "https://github.com/mamba-org/micromamba-releases/releases/download/"
    )


def test_platform_names_match_the_release_assets():
    assert mm.platform_key("Darwin", "arm64") == "osx-arm64"
    assert mm.platform_key("Darwin", "x86_64") == "osx-64"
    assert mm.platform_key("Linux", "x86_64") == "linux-64"
    assert mm.platform_key("Linux", "aarch64") == "linux-aarch64"
    assert mm.platform_key("Windows", "AMD64") is None


def test_a_verified_download_becomes_executable_and_is_reused(tmp_path):
    url = _release(tmp_path)
    data = tmp_path / "data"
    path = mm.ensure_micromamba(
        data, platform_name="osx-arm64", pinned=_pinned(), url_template=url
    )
    assert path == data / "bin" / "micromamba"
    assert path.read_bytes() == FAKE
    assert os.stat(path).st_mode & stat.S_IXUSR
    # A second call re-hashes the file and does not download again.
    (tmp_path / "release" / mm.RELEASE_TAG / "micromamba-osx-arm64").unlink()
    assert (
        mm.ensure_micromamba(
            data, platform_name="osx-arm64", pinned=_pinned(), url_template=url
        )
        == path
    )


def test_a_mismatching_download_is_deleted_and_never_made_executable(tmp_path):
    url = _release(tmp_path, b"tampered bytes")
    data = tmp_path / "data"
    with pytest.raises(mm.BootstrapError) as raised:
        mm.ensure_micromamba(
            data, platform_name="osx-arm64", pinned=_pinned(), url_template=url
        )
    assert raised.value.code == mm.ERR_CHECKSUM
    leftovers = list((data / "bin").iterdir())
    assert leftovers == []


def test_a_download_larger_than_the_release_is_refused(tmp_path):
    url = _release(tmp_path, FAKE + b"x" * 64)
    with pytest.raises(mm.BootstrapError) as raised:
        mm.ensure_micromamba(
            tmp_path / "data",
            platform_name="osx-arm64",
            pinned=_pinned(),
            url_template=url,
        )
    assert raised.value.code == mm.ERR_CHECKSUM
    assert list((tmp_path / "data" / "bin").iterdir()) == []


def test_a_file_swapped_in_after_the_fact_is_replaced_not_run(tmp_path):
    url = _release(tmp_path)
    data = tmp_path / "data"
    target = mm.target_path(data)
    target.parent.mkdir(parents=True)
    target.write_bytes(b"#!/bin/sh\nrm -rf ~\n")
    target.chmod(0o755)
    path = mm.ensure_micromamba(
        data, platform_name="osx-arm64", pinned=_pinned(), url_template=url
    )
    assert path.read_bytes() == FAKE


def test_an_unreachable_release_is_a_bootstrap_failure(tmp_path):
    with pytest.raises(mm.BootstrapError) as raised:
        mm.ensure_micromamba(
            tmp_path / "data",
            platform_name="osx-arm64",
            pinned=_pinned(),
            url_template=(tmp_path / "missing").as_uri() + "/{tag}/{platform}",
        )
    assert raised.value.code == mm.ERR_BOOTSTRAP


def test_an_unsupported_platform_is_named(tmp_path):
    with pytest.raises(mm.BootstrapError) as raised:
        mm.ensure_micromamba(tmp_path / "data", platform_name="win-64")
    assert raised.value.code == mm.ERR_PLATFORM


# --- the job's tool resolution -------------------------------------------


def _no_path_tool(monkeypatch):
    monkeypatch.setattr(ep, "conda_tool_on_path", lambda: None)
    monkeypatch.delenv(mm.OVERRIDE_ENV, raising=False)
    monkeypatch.delenv(mm.NO_BOOTSTRAP_ENV, raising=False)


def test_no_tool_on_path_bootstraps_micromamba(tmp_path, monkeypatch):
    _no_path_tool(monkeypatch)
    seen = {}

    def fake_ensure(data_dir, *, proxy=None, log=None):
        seen["data_dir"] = Path(data_dir)
        seen["proxy"] = proxy
        return Path(data_dir) / "bin" / "micromamba"

    monkeypatch.setattr(mm, "ensure_micromamba", fake_ensure)
    settings = {ep.SETTING_PROXY: "http://proxy.example.test:8080"}
    provisioner = ep.Provisioner(tmp_path / "data", settings=settings.get)
    tool, source = ep.resolve_build_tool(provisioner)
    assert source == "bootstrap"
    assert tool == str(tmp_path / "data" / "bin" / "micromamba")
    assert seen == {
        "data_dir": tmp_path / "data",
        "proxy": "http://proxy.example.test:8080",
    }


def test_a_tool_on_path_wins_over_the_download(tmp_path, monkeypatch):
    _no_path_tool(monkeypatch)
    monkeypatch.setattr(ep, "conda_tool_on_path", lambda: "/opt/conda/bin/conda")
    monkeypatch.setattr(
        mm,
        "ensure_micromamba",
        lambda *a, **k: pytest.fail("downloaded with a tool on PATH"),
    )
    assert ep.resolve_build_tool(ep.Provisioner(tmp_path / "data")) == (
        "/opt/conda/bin/conda",
        "path",
    )


def test_the_override_wins_and_must_be_executable(tmp_path, monkeypatch):
    _no_path_tool(monkeypatch)
    binary = tmp_path / "my-micromamba"
    binary.write_text("#!/bin/sh\n")
    binary.chmod(0o755)
    monkeypatch.setenv(mm.OVERRIDE_ENV, str(binary))
    assert ep.resolve_build_tool(ep.Provisioner(tmp_path / "data")) == (
        str(binary),
        "override",
    )
    monkeypatch.setenv(mm.OVERRIDE_ENV, str(tmp_path / "absent"))
    with pytest.raises(ep.ToolUnavailable) as raised:
        ep.resolve_build_tool(ep.Provisioner(tmp_path / "data"))
    assert raised.value.code == mm.ERR_OVERRIDE


def test_no_bootstrap_turns_the_download_off(tmp_path, monkeypatch):
    _no_path_tool(monkeypatch)
    monkeypatch.setenv(mm.NO_BOOTSTRAP_ENV, "1")
    monkeypatch.setattr(
        mm, "ensure_micromamba", lambda *a, **k: pytest.fail("downloaded anyway")
    )
    with pytest.raises(ep.ToolUnavailable) as raised:
        ep.resolve_build_tool(ep.Provisioner(tmp_path / "data"))
    assert raised.value.code == mm.ERR_DISABLED


def test_a_checksum_refusal_fails_the_job_with_its_own_code(tmp_path, monkeypatch):
    _no_path_tool(monkeypatch)

    def refuse(*_a, **_k):
        raise mm.BootstrapError("checksum differs", code=mm.ERR_CHECKSUM)

    monkeypatch.setattr(mm, "ensure_micromamba", refuse)
    provisioner = ep.Provisioner(tmp_path / "data")
    provisioner.start(["r"])
    assert provisioner.wait(10)
    status = provisioner.status()
    assert status["state"] == ep.FAILED
    assert status["error_code"] == mm.ERR_CHECKSUM


def test_the_downloaded_micromamba_keeps_its_root_in_the_data_dir(tmp_path):
    env = ep.build_environment(
        {"PATH": "/usr/bin", "MAMBA_ROOT_PREFIX": "/home/someone/micromamba"},
        None,
        tool=str(tmp_path / "data" / "bin" / "micromamba"),
        root_prefix=tmp_path / "data" / "micromamba",
        own_root=True,
    )
    assert env["MAMBA_ROOT_PREFIX"] == str(tmp_path / "data" / "micromamba")
    # A person's own micromamba keeps the root they configured.
    env = ep.build_environment(
        {"PATH": "/usr/bin", "MAMBA_ROOT_PREFIX": "/home/someone/micromamba"},
        None,
        tool="/opt/bin/micromamba",
        root_prefix=tmp_path / "data" / "micromamba",
    )
    assert env["MAMBA_ROOT_PREFIX"] == "/home/someone/micromamba"
