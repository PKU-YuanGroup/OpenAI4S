"""G-84: an Artifact version can be exported to S3-compatible object storage.

There was no way to put a result in a bucket. The export signs with AWS
Signature Version 4 over the stdlib (checked here against AWS's published
examples), streams the verified snapshot with progress, and returns a
presigned link. The upload goes to a local fake S3 server that recomputes
the signature with its own code and refuses anything that does not match.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import io
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from urllib.parse import quote

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.server import gateway as gateway_mod
from openai4s.server import object_storage, object_storage_routes
from openai4s.server.errors import GatewayError
from openai4s.store import get_store

AK = "AKIDEXAMPLELOCAL"
SK = "local-test-secret-not-real"


# -- AWS published examples (Signature Version 4 documentation) -------------


def test_the_signer_reproduces_aws_published_examples():
    now = dt.datetime(2013, 5, 24, tzinfo=dt.timezone.utc)
    headers = object_storage.sign_request(
        "GET",
        "examplebucket.s3.amazonaws.com",
        "/test.txt",
        headers={"Range": "bytes=0-9"},
        payload_sha256="e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
        # The header signature does not cover the access key id, so the
        # documented example id (credential-shaped, refused by the source
        # secret scan) is not needed to reproduce it.
        access_key="AKID-EXAMPLE-LOCAL",
        secret_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
        region="us-east-1",
        now=now,
    )
    assert headers["authorization"].endswith(
        "Signature=f0e8bdb87c964420e857bd35b5d6ed310bd44f0170aba48dd91039c6036bdb41"
    )
    assert "SignedHeaders=host;range;x-amz-content-sha256;x-amz-date," in (
        headers["authorization"]
    )
    key = object_storage.signing_key(
        "wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY", "20120215", "us-east-1", "iam"
    )
    assert (
        key.hex() == "f4780e2d9f65fa895f9c67b32ce1baf0b0d8a43505a000a1a9e090d414db404d"
    )


# -- a fake S3 that verifies signatures with its own code ---------------------


def _verify_presigned(handler) -> str | None:
    """Recompute a query-signed (presigned) GET's signature."""

    from urllib.parse import parse_qsl

    path, _, query = handler.path.partition("?")
    params = dict(parse_qsl(query, keep_blank_values=True))
    signature = params.pop("X-Amz-Signature", "")
    access, date, region, service, terminal = params["X-Amz-Credential"].split("/")
    if access != AK or service != "s3" or terminal != "aws4_request":
        return "credential"
    canonical_query = "&".join(
        f"{quote(k, safe='-_.~')}={quote(v, safe='-_.~')}"
        for k, v in sorted(params.items())
    )
    canonical = "\n".join(
        [
            "GET",
            path,
            canonical_query,
            f"host:{handler.headers.get('Host')}\n",
            "host",
            "UNSIGNED-PAYLOAD",
        ]
    )
    to_sign = "\n".join(
        [
            "AWS4-HMAC-SHA256",
            params["X-Amz-Date"],
            f"{date}/{region}/s3/aws4_request",
            hashlib.sha256(canonical.encode()).hexdigest(),
        ]
    )
    key = ("AWS4" + SK).encode()
    for part in (date, region, "s3", "aws4_request"):
        key = hmac.new(key, part.encode(), hashlib.sha256).digest()
    expected = hmac.new(key, to_sign.encode(), hashlib.sha256).hexdigest()
    return None if hmac.compare_digest(expected, signature) else "presign"


def _verify(handler, body: bytes) -> str | None:
    """Recompute the SigV4 signature from the request as received."""

    auth = handler.headers.get("Authorization", "")
    try:
        algorithm, rest = auth.split(" ", 1)
        fields = dict(part.strip().split("=", 1) for part in rest.split(","))
    except ValueError:
        return "malformed authorization"
    if algorithm != "AWS4-HMAC-SHA256":
        return "algorithm"
    access, date, region, service, terminal = fields["Credential"].split("/")
    if access != AK or service != "s3" or terminal != "aws4_request":
        return "credential"
    payload_hash = handler.headers.get("x-amz-content-sha256")
    if payload_hash != hashlib.sha256(body).hexdigest():
        return "payload hash"
    names = fields["SignedHeaders"].split(";")
    canonical_headers = "".join(
        f"{name}:{' '.join(handler.headers.get(name, '').split())}\n" for name in names
    )
    path, _, query = handler.path.partition("?")
    canonical = "\n".join(
        [handler.command, path, query, canonical_headers, ";".join(names), payload_hash]
    )
    amz_date = handler.headers.get("x-amz-date")
    to_sign = "\n".join(
        [
            "AWS4-HMAC-SHA256",
            amz_date,
            f"{date}/{region}/s3/aws4_request",
            hashlib.sha256(canonical.encode()).hexdigest(),
        ]
    )
    key = ("AWS4" + SK).encode()
    for part in (date, region, "s3", "aws4_request"):
        key = hmac.new(key, part.encode(), hashlib.sha256).digest()
    expected = hmac.new(key, to_sign.encode(), hashlib.sha256).hexdigest()
    return None if hmac.compare_digest(expected, fields["Signature"]) else "signature"


@pytest.fixture
def fake_s3():
    objects: dict[str, bytes] = {}
    refusals: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_PUT(self):  # noqa: N802 - http.server API
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length)
            problem = _verify(self, body)
            if problem:
                refusals.append(problem)
                payload = f"<Error><Code>SignatureDoesNotMatch</Code><Message>{problem}</Message></Error>"
                self.send_response(403)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload.encode())
                return
            objects[self.path] = body
            self.send_response(200)
            self.send_header(
                "ETag", '"' + hashlib.md5(body).hexdigest() + '"'
            )  # noqa: S324
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self):  # noqa: N802 - a presigned link, verified here
            problem = _verify_presigned(self)
            body = objects.get(self.path.partition("?")[0])
            if problem or body is None:
                refusals.append(problem or "missing")
                self.send_response(403)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            return None

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield SimpleNamespace(
        endpoint=f"http://127.0.0.1:{server.server_address[1]}",
        objects=objects,
        refusals=refusals,
    )
    server.shutdown()
    server.server_close()


@pytest.fixture
def store(tmp_path):
    db = get_store(tmp_path / "db.sqlite")
    yield db
    db.close()


def _configure(store, endpoint, secret=SK):
    return object_storage.save_settings(
        store,
        {
            "endpoint": endpoint,
            "region": "us-east-1",
            "bucket": "results",
            "prefix": "lab/exports",
            "path_style": True,
            "access_key_id": AK,
            "secret_access_key": secret,
        },
    )


class _Snapshot:
    def __init__(self, data: bytes):
        self.size = len(data)
        self.sha256 = hashlib.sha256(data).hexdigest()
        self.body = None
        self.stream = io.BytesIO(data)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _wait(job):
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        view = object_storage.status(job.id)
        if view["state"] != "running":
            return view
        time.sleep(0.02)
    raise AssertionError("export did not finish")


META = {
    "version_id": "v-abc123",
    "artifact_id": "a-1",
    "filename": "volcano plot.png",
    "content_type": "image/png",
    "size_bytes": 3 * 1024 * 1024 + 5,
}


def test_an_export_lands_signed_with_progress_and_a_link(store, fake_s3):
    view = _configure(store, fake_s3.endpoint)
    assert view["configured"] is True
    assert view["has_access_key"] and view["has_secret_key"]
    assert SK not in str(view) and AK not in str(view)
    data = bytes(range(256)) * (META["size_bytes"] // 256) + b"x" * (
        META["size_bytes"] % 256
    )
    job = object_storage.start(store, META, lambda _m: _Snapshot(data))
    done = _wait(job)
    assert fake_s3.refusals == []
    assert done["state"] == "done"
    assert done["bytes_sent"] == done["total"] == len(data)
    key = "lab/exports/a-1/v-abc123/volcano plot.png"
    assert done["key"] == key
    assert done["object_uri"] == "s3://results/" + key
    assert fake_s3.objects["/results/" + quote(key, safe="/-_.~")] == data
    assert done["url"].startswith(fake_s3.endpoint + "/results/lab/exports/")
    assert "X-Amz-Signature=" in done["url"] and "X-Amz-Expires=604800" in done["url"]
    # The presigned link opens the object at the fake, which verifies it.
    import urllib.request

    with urllib.request.urlopen(done["url"], timeout=10) as response:
        assert response.read() == data
    assert fake_s3.refusals == []


def test_a_wrong_secret_is_refused_by_the_service_and_never_echoed(store, fake_s3):
    _configure(store, fake_s3.endpoint, secret="wrong-secret-value")
    job = object_storage.start(store, META, lambda _m: _Snapshot(b"hello"))
    done = _wait(job)
    assert done["state"] == "failed"
    assert "SignatureDoesNotMatch" in done["error"]
    assert "wrong-secret-value" not in str(done)
    assert fake_s3.refusals == ["signature"]


def test_a_blocked_endpoint_never_receives_the_bytes(store, fake_s3, monkeypatch):
    _configure(store, fake_s3.endpoint)
    from openai4s import egress

    def blocked(url):
        raise egress.EgressBlocked("outside the allowlist")

    monkeypatch.setattr(egress, "check_url", blocked)
    done = _wait(object_storage.start(store, META, lambda _m: _Snapshot(b"hello")))
    assert done["state"] == "failed" and "allowlist" in done["error"]
    assert fake_s3.objects == {}


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"endpoint": "ftp://x"}, "invalid_endpoint"),
        ({"endpoint": "https://user:pw@s3.example.org"}, "credentials_in_url"),
        ({"endpoint": "https://s3.example.org/path"}, "invalid_endpoint"),
        ({"bucket": "Bad_Bucket"}, "invalid_bucket"),
        ({"region": "US East"}, "invalid_region"),
        ({"prefix": "a/../b"}, "invalid_prefix"),
        ({"secret_access_key": "a\nb"}, "invalid_key"),
    ],
)
def test_settings_are_validated(store, body, code):
    with pytest.raises(object_storage.ObjectStorageError) as refused:
        object_storage.save_settings(store, body)
    assert refused.value.code == code


def test_an_unconfigured_export_says_where_to_set_it_up(store):
    with pytest.raises(object_storage.ObjectStorageError) as refused:
        object_storage.start(store, META, lambda _m: _Snapshot(b"x"))
    assert refused.value.code == "object_storage_not_configured"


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


def test_the_routes_keep_keys_out_and_refuse_what_they_cannot_export(
    tmp_path, monkeypatch
):
    runner, handler = _setup(tmp_path)
    try:
        code, body = _call(
            handler,
            "PUT",
            "/object-storage/settings",
            body={"endpoint": "https://s3.example.org", "secret_access_key": SK},
        )
        assert code == 200 and body["has_secret_key"] is True and SK not in str(body)
        code, body = _call(handler, "GET", "/object-storage/settings")
        assert body["endpoint"] == "https://s3.example.org" and SK not in str(body)
        with pytest.raises(GatewayError) as missing:
            _call(
                handler,
                "POST",
                "/object-storage/exports",
                body={"version_id": "v-none"},
            )
        assert missing.value.code == 404
        with pytest.raises(GatewayError) as unknown:
            _call(handler, "GET", "/object-storage/exports/exp-0123456789abcdef")
        assert unknown.value.code == 404
        monkeypatch.setattr(
            object_storage_routes.team_policy, "enabled", lambda _h: True
        )
        monkeypatch.setattr(
            object_storage_routes.team_policy, "is_admin", lambda _h: False
        )
        with pytest.raises(GatewayError) as member:
            _call(handler, "PUT", "/object-storage/settings", body={"bucket": "other"})
        assert member.value.code == 403
    finally:
        runner.store.close()


def test_the_routes_are_contract_inventory():
    from openai4s.server.contract import http_routes

    routes = http_routes()
    assert "/object-storage/settings" in routes
    assert "/object-storage/exports" in routes
