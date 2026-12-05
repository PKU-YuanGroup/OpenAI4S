"""R1-ART-15: a repeated read of an unchanged large exact version is cheap.

Since R1-ART-12 a player or PDF viewer seeks with one Range request after
another, and each one ran the whole P1-2 check again: read the version's
snapshot to its end, hash it, and copy it into a staged file, only to send a
64 KB window. On a 200 MB version that was 20 x 210 MB read for 20 seeks.

The reader now remembers a large snapshot it verified by the identity of the
descriptor it hashed (device, inode, size, mtime_ns, ctime_ns, unchanged
across that read), and only once that file last changed at least two seconds
before. A later request opens the snapshot again and, when that descriptor
shows the same identity, serves the window from it, re-checking the identity
after every chunk it reads. A file replaced (new inode) or written in place
(new ctime) is read and hashed in full again, or the read ends.
"""

from __future__ import annotations

import hashlib
import io
import os
import time
from pathlib import Path

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.server import delivery as delivery_mod
from openai4s.server import gateway as gateway_mod
from openai4s.server import local_auth
from openai4s.server.delivery import CompletionDeliveryService, DeliveryValidationError
from tests.test_g101_figure_vector_twin import _Harness

_BODY = bytes(range(256)) * 64  # 16 KiB


class _Hub:
    def emitter(self, root_frame_id):
        return lambda event: None

    def broadcast(self, root_frame_id, event):
        return None


def _settled(monkeypatch):
    """Let a file written a moment ago count as settled, without waiting 2 s."""

    real = time.time_ns
    monkeypatch.setattr(delivery_mod.time, "time_ns", lambda: real() + 10**10)


def _count_hashes(monkeypatch) -> list[int]:
    calls: list[int] = []
    real = CompletionDeliveryService._digest_descriptor

    def counted(*args, **kwargs):
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(
        CompletionDeliveryService, "_digest_descriptor", staticmethod(counted)
    )
    return calls


def _version(tmp_path: Path, body: bytes = _BODY) -> tuple[dict, Path]:
    versions = tmp_path / "artifact-versions"
    versions.mkdir(parents=True, exist_ok=True)
    snapshot = versions / "v-movie.bin"
    snapshot.write_bytes(body)
    return (
        {
            "version_id": "v-movie",
            "snapshot_path": str(snapshot),
            "checksum": hashlib.sha256(body).hexdigest(),
            "size_bytes": len(body),
        },
        snapshot,
    )


def _read(service, version) -> bytes:
    with service.open_verified_snapshot(version, memory_limit=1024) as verified:
        assert verified.body is None
        return verified.stream.read()


def test_twenty_range_requests_hash_the_snapshot_once(tmp_path, monkeypatch):
    _settled(monkeypatch)
    hashes = _count_hashes(monkeypatch)
    monkeypatch.setattr(gateway_mod, "_STATIC_STREAM_BYTES", 1024)
    cfg = Config(
        data_dir=tmp_path,
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
        max_turns=1,
    )
    runner = gateway_mod.SessionRunner(cfg, _Hub(), start_idle_sweeper=False)
    try:
        version, snapshot = _version(tmp_path)
        record = runner.store.save_artifact(
            path=str(snapshot),
            filename="movie.mp4",
            content_type="video/mp4",
            size_bytes=len(_BODY),
            checksum=version["checksum"],
            root_frame_id="f-root",
            project_id="default",
            snapshot_path=str(snapshot),
        )
        version_id = record.get("version_id") or record.get("latest_version_id")
        # One handler class per daemon, as `serve` builds it.
        handler_class = gateway_mod.make_handler(cfg, _Hub(), runner)
        token = local_auth.read_token(cfg.data_dir) or ""
        for first in range(0, 20 * 512, 512):
            handler = object.__new__(handler_class)
            handler._correlation_id = "req-r1art15"
            reply: dict = {"headers": {}}
            handler.wfile = io.BytesIO()
            handler.send_response = lambda code, *a: reply.update(code=code)
            handler.send_header = lambda k, v: reply["headers"].__setitem__(k, v)
            handler.end_headers = lambda: None
            handler.command = "GET"
            handler.path = f"/api/v1/artifacts/versions/{version_id}"
            handler.headers = {
                "Content-Length": "0",
                local_auth.TOKEN_HEADER: token,
                "Range": f"bytes={first}-{first + 99}",
            }
            handler._route("GET")
            assert reply["code"] == 206
            assert handler.wfile.getvalue() == _BODY[first : first + 100]
    finally:
        runner.close()
    assert len(hashes) == 1


def test_a_snapshot_replaced_between_reads_is_checked_again(tmp_path, monkeypatch):
    _settled(monkeypatch)
    hashes = _count_hashes(monkeypatch)
    service = CompletionDeliveryService(store=None, data_dir=tmp_path)
    version, snapshot = _version(tmp_path)
    assert _read(service, version) == _BODY
    assert _read(service, version) == _BODY
    assert len(hashes) == 1

    # The same bytes under a new inode: read and hashed again, then served.
    twin = snapshot.with_name("twin.bin")
    twin.write_bytes(_BODY)
    os.replace(twin, snapshot)
    assert _read(service, version) == _BODY
    assert len(hashes) == 2

    # Other bytes of the same size under a new inode: refused.
    forged = bytearray(_BODY)
    forged[100] ^= 0xFF
    twin.write_bytes(bytes(forged))
    os.replace(twin, snapshot)
    with pytest.raises(DeliveryValidationError, match="checksum"):
        _read(service, version)


def test_a_write_in_place_after_the_open_ends_the_read(tmp_path, monkeypatch):
    _settled(monkeypatch)
    hashes = _count_hashes(monkeypatch)
    service = CompletionDeliveryService(store=None, data_dir=tmp_path)
    version, snapshot = _version(tmp_path)
    assert _read(service, version) == _BODY

    verified = service.open_verified_snapshot(version, memory_limit=1024)
    assert len(hashes) == 1, "the second open was not served from the remembered file"
    time.sleep(0.05)  # past any coarse filesystem clock tick
    with open(snapshot, "r+b") as handle:  # same size, same inode
        handle.seek(4096)
        handle.write(b"\xff" * 16)
    with verified, pytest.raises(OSError, match="changed after verification"):
        verified.stream.read()

    # Forgotten: the next read hashes the file again and refuses it.
    with pytest.raises(DeliveryValidationError, match="checksum"):
        _read(service, version)
    assert len(hashes) == 2


def _two_versions(tmp_path: Path):
    harness = _Harness(tmp_path)
    live = harness.workspace / "movie.bin"
    live.write_bytes(_BODY)
    first = harness.manager.register_file(harness.session, live, "cell-1", _ignore)
    live.write_bytes(_BODY[::-1])
    harness.manager.register_file(harness.session, live, "cell-2", _ignore)
    service = CompletionDeliveryService(store=None, data_dir=harness.cfg.data_dir)
    return (
        harness,
        service,
        first,
        dict(harness.store.version_meta(first["version_id"])),
    )


def _ignore(event):
    return None


def test_a_snapshot_back_after_its_artifact_was_deleted_is_hashed_in_full(
    tmp_path, monkeypatch
):
    """R1-ART-26: the table is not told about a delete; the identity tells it."""

    _settled(monkeypatch)
    hashes = _count_hashes(monkeypatch)
    harness, service, first, version = _two_versions(tmp_path)
    assert _read(service, version) == _BODY
    assert _read(service, version) == _BODY
    assert len(hashes) == 1

    snapshot = Path(version["snapshot_path"])
    assert harness.manager.delete(first["artifact_id"]) == {"ok": True}
    assert not snapshot.exists()
    # The same bytes back at the same path, read under the same row (as a
    # data directory restored from a backup would bring them back).
    snapshot.write_bytes(_BODY)
    assert _read(service, version) == _BODY
    assert len(hashes) == 2


def test_a_restored_version_is_hashed_in_full(tmp_path, monkeypatch):
    """R1-ART-26: a restore writes a new snapshot; its first read is hashed."""

    _settled(monkeypatch)
    hashes = _count_hashes(monkeypatch)
    harness, service, first, version = _two_versions(tmp_path)
    assert _read(service, version) == _BODY
    assert _read(service, version) == _BODY
    assert len(hashes) == 1

    result = harness.manager.restore(first["artifact_id"], first["version_id"])
    assert result.get("ok") is True, result
    restored = dict(harness.store.version_meta(result["version_id"]))
    assert (restored["checksum"], restored["size_bytes"]) == (
        version["checksum"],
        version["size_bytes"],
    )
    assert _read(service, restored) == _BODY
    assert len(hashes) == 2


def test_a_snapshot_changed_moments_ago_is_not_remembered(tmp_path, monkeypatch):
    hashes = _count_hashes(monkeypatch)
    service = CompletionDeliveryService(store=None, data_dir=tmp_path)
    version, _snapshot = _version(tmp_path)  # its ctime is now
    assert _read(service, version) == _BODY
    assert _read(service, version) == _BODY
    assert len(hashes) == 2
