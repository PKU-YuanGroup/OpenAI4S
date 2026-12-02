"""Export an Artifact version to S3-compatible object storage (G-84).

There was no way to put a result in a bucket. This module is the whole
integration, stdlib only:

* **Settings** -- endpoint, region, bucket, key prefix and addressing style
  are ordinary settings (``object_storage`` JSON row). The access key id and
  secret go through the credentials broker (``Store.set_secret_setting``,
  scope ``object_storage``) and are never returned: the settings view says
  only whether each is set.
* **Signing** -- AWS Signature Version 4 over ``hmac``/``hashlib``: a signed
  ``PUT`` (the payload hash is the version's recorded SHA-256, so the bytes
  sent are the ones that were verified) and a presigned ``GET`` link valid
  for seven days, the longest SigV4 allows.
* **Transport** -- ``http.client``, after ``egress.check_url``; the body is
  streamed from the verified snapshot in 1 MiB chunks so a job can report
  progress. One PUT per object, so the S3 single-PUT limit (5 GiB) applies.
* **Jobs** -- an export runs on a thread; ``status`` reports ``bytes_sent``
  of ``total``. Jobs live in this process: a restart forgets them (the object
  that finished uploading stays in the bucket).

The object key is ``<prefix>/<artifact_id>/<version_id>/<filename>``, so an
export never overwrites another version or another session's file.
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import hmac
import http.client
import json
import re
import threading
import uuid
from dataclasses import dataclass, field
from typing import Any, BinaryIO, Callable
from urllib.parse import quote, urlsplit

SETTING = "object_storage"
SCOPE = "object_storage"
ACCESS_KEY_SETTING = "object_storage_access_key_id"
SECRET_KEY_SETTING = "object_storage_secret_access_key"
CHUNK = 1024 * 1024
MAX_SINGLE_PUT = 5 * 1024**3
PRESIGN_SECONDS = 7 * 24 * 3600
_BUCKET = re.compile(r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")
_REGION = re.compile(r"^[a-z0-9-]{1,32}$")


class ObjectStorageError(ValueError):
    def __init__(self, message: str, code: str, status: int = 400):
        super().__init__(message)
        self.code = code
        self.status = status


@dataclass(frozen=True)
class Target:
    endpoint: str
    region: str
    bucket: str
    prefix: str
    path_style: bool
    access_key: str
    secret_key: str


# --- settings ----------------------------------------------------------------


def _read(store: Any) -> dict[str, Any]:
    try:
        raw = store.get_setting(SETTING)
        value = json.loads(raw) if raw else {}
    except (ValueError, TypeError):
        value = {}
    return value if isinstance(value, dict) else {}


def _secret(store: Any, key: str) -> str:
    try:
        return str(store.get_secret_setting(key, scope=SCOPE) or "")
    except Exception:  # noqa: BLE001 - an unreadable store is "not set"
        return ""


def settings_view(store: Any) -> dict[str, Any]:
    """What the page shows: never a key, only whether it is set."""

    data = _read(store)
    return {
        "endpoint": str(data.get("endpoint") or ""),
        "region": str(data.get("region") or ""),
        "bucket": str(data.get("bucket") or ""),
        "prefix": str(data.get("prefix") or ""),
        "path_style": data.get("path_style", True) is not False,
        "has_access_key": bool(_secret(store, ACCESS_KEY_SETTING)),
        "has_secret_key": bool(_secret(store, SECRET_KEY_SETTING)),
        "configured": _configured(store),
    }


def _configured(store: Any) -> bool:
    data = _read(store)
    return bool(
        data.get("endpoint")
        and data.get("bucket")
        and data.get("region")
        and _secret(store, ACCESS_KEY_SETTING)
        and _secret(store, SECRET_KEY_SETTING)
    )


def _clean_endpoint(value: Any) -> str:
    text = str(value or "").strip().rstrip("/")
    if not text:
        return ""
    parts = urlsplit(text)
    if parts.scheme not in ("https", "http") or not parts.hostname:
        raise ObjectStorageError("endpoint must be an http(s) URL", "invalid_endpoint")
    if parts.username or parts.password:
        raise ObjectStorageError(
            "endpoint must not carry a user name or password; use the key fields",
            "credentials_in_url",
        )
    if parts.query or parts.fragment or parts.path not in ("", "/"):
        raise ObjectStorageError(
            "endpoint must be a scheme and host (and port) only", "invalid_endpoint"
        )
    return f"{parts.scheme}://{parts.netloc}"


def _clean_prefix(value: Any) -> str:
    text = str(value or "").strip().strip("/")
    if len(text) > 200 or any(ord(ch) < 32 for ch in text) or ".." in text.split("/"):
        raise ObjectStorageError(
            "prefix must be a plain path of at most 200 characters", "invalid_prefix"
        )
    return text


def save_settings(store: Any, body: Any) -> dict[str, Any]:
    """Validate and store the fields ``body`` names; keys go to the broker."""

    if not isinstance(body, dict):
        raise ObjectStorageError("expected an object", "invalid_settings")
    data = _read(store)
    if "endpoint" in body:
        data["endpoint"] = _clean_endpoint(body.get("endpoint"))
    if "region" in body:
        region = str(body.get("region") or "").strip()
        if region and not _REGION.match(region):
            raise ObjectStorageError("region looks like us-east-1", "invalid_region")
        data["region"] = region
    if "bucket" in body:
        bucket = str(body.get("bucket") or "").strip()
        if bucket and not _BUCKET.match(bucket):
            raise ObjectStorageError(
                "bucket must be 3-63 lowercase letters, digits, '.' or '-'",
                "invalid_bucket",
            )
        data["bucket"] = bucket
    if "prefix" in body:
        data["prefix"] = _clean_prefix(body.get("prefix"))
    if "path_style" in body:
        data["path_style"] = body.get("path_style") is not False
    for field_name, setting in (
        ("access_key_id", ACCESS_KEY_SETTING),
        ("secret_access_key", SECRET_KEY_SETTING),
    ):
        if field_name in body:
            value = body.get(field_name)
            if (
                not isinstance(value, str)
                or len(value) > 512
                or any(ch in value for ch in "\r\n\x00")
            ):
                raise ObjectStorageError(
                    f"{field_name} must be one line of text", "invalid_key"
                )
            try:
                store.set_secret_setting(setting, value.strip(), scope=SCOPE)
            except Exception as exc:  # noqa: BLE001 - say why, never echo it
                raise ObjectStorageError(
                    f"the credential store refused it: {type(exc).__name__}",
                    "secret_store_unavailable",
                    503,
                ) from exc
    store.set_setting(SETTING, json.dumps(data, sort_keys=True))
    return settings_view(store)


def target(store: Any) -> Target:
    data = _read(store)
    if not _configured(store):
        raise ObjectStorageError(
            "object storage is not set up: Settings -> Storage -> Cloud storage",
            "object_storage_not_configured",
            409,
        )
    return Target(
        endpoint=str(data["endpoint"]),
        region=str(data["region"]),
        bucket=str(data["bucket"]),
        prefix=str(data.get("prefix") or ""),
        path_style=data.get("path_style", True) is not False,
        access_key=_secret(store, ACCESS_KEY_SETTING),
        secret_key=_secret(store, SECRET_KEY_SETTING),
    )


# --- SigV4 -------------------------------------------------------------------


def object_key(prefix: str, artifact_id: str, version_id: str, filename: str) -> str:
    name = filename.replace("\\", "/").split("/")[-1] or "artifact"
    parts = [p for p in (prefix, artifact_id, version_id, name) if p]
    return "/".join(parts)


def object_url(t: Target, key: str) -> tuple[str, str, str]:
    """``(url, host, canonical path)`` for ``key`` in the target bucket."""

    parts = urlsplit(t.endpoint)
    encoded_key = "/".join(quote(seg, safe="-_.~") for seg in key.split("/"))
    if t.path_style:
        host = parts.netloc
        path = f"/{t.bucket}/{encoded_key}"
    else:
        host = f"{t.bucket}.{parts.netloc}"
        path = f"/{encoded_key}"
    return f"{parts.scheme}://{host}{path}", host, path


def _hmac(key: bytes, text: str) -> bytes:
    return hmac.new(key, text.encode("utf-8"), hashlib.sha256).digest()


def signing_key(secret: str, datestamp: str, region: str, service: str = "s3") -> bytes:
    key = _hmac(("AWS4" + secret).encode("utf-8"), datestamp)
    key = _hmac(key, region)
    key = _hmac(key, service)
    return _hmac(key, "aws4_request")


def _canonical_query(params: dict[str, str]) -> str:
    return "&".join(
        f"{quote(k, safe='-_.~')}={quote(v, safe='-_.~')}"
        for k, v in sorted(params.items())
    )


def sign_request(
    method: str,
    host: str,
    path: str,
    *,
    headers: dict[str, str],
    payload_sha256: str,
    access_key: str,
    secret_key: str,
    region: str,
    now: _dt.datetime,
    query: dict[str, str] | None = None,
) -> dict[str, str]:
    """The headers to send, ``Authorization`` included (header-signed SigV4)."""

    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    datestamp = amz_date[:8]
    signed = {k.lower(): " ".join(str(v).split()) for k, v in headers.items()}
    signed["host"] = host
    signed["x-amz-date"] = amz_date
    signed["x-amz-content-sha256"] = payload_sha256
    names = sorted(signed)
    canonical = "\n".join(
        [
            method,
            path,
            _canonical_query(query or {}),
            "".join(f"{name}:{signed[name]}\n" for name in names),
            ";".join(names),
            payload_sha256,
        ]
    )
    scope = f"{datestamp}/{region}/s3/aws4_request"
    to_sign = "\n".join(
        [
            "AWS4-HMAC-SHA256",
            amz_date,
            scope,
            hashlib.sha256(canonical.encode()).hexdigest(),
        ]
    )
    signature = hmac.new(
        signing_key(secret_key, datestamp, region), to_sign.encode(), hashlib.sha256
    ).hexdigest()
    out = {k: v for k, v in signed.items() if k != "host"}
    out["authorization"] = (
        f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, "
        f"SignedHeaders={';'.join(names)}, Signature={signature}"
    )
    return out


def presign_get(
    t: Target, key: str, *, now: _dt.datetime, expires: int = PRESIGN_SECONDS
) -> str:
    url, host, path = object_url(t, key)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    datestamp = amz_date[:8]
    scope = f"{datestamp}/{t.region}/s3/aws4_request"
    query = {
        "X-Amz-Algorithm": "AWS4-HMAC-SHA256",
        "X-Amz-Credential": f"{t.access_key}/{scope}",
        "X-Amz-Date": amz_date,
        "X-Amz-Expires": str(int(expires)),
        "X-Amz-SignedHeaders": "host",
    }
    canonical = "\n".join(
        [
            "GET",
            path,
            _canonical_query(query),
            f"host:{host}\n",
            "host",
            "UNSIGNED-PAYLOAD",
        ]
    )
    to_sign = "\n".join(
        [
            "AWS4-HMAC-SHA256",
            amz_date,
            scope,
            hashlib.sha256(canonical.encode()).hexdigest(),
        ]
    )
    query["X-Amz-Signature"] = hmac.new(
        signing_key(t.secret_key, datestamp, t.region), to_sign.encode(), hashlib.sha256
    ).hexdigest()
    return url + "?" + _canonical_query(query)


# --- upload jobs --------------------------------------------------------------


@dataclass
class ExportJob:
    id: str
    artifact_id: str
    version_id: str
    filename: str
    total: int
    key: str
    state: str = "running"
    bytes_sent: int = 0
    error: str = ""
    url: str = ""
    object_uri: str = ""
    etag: str = ""
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def view(self) -> dict[str, Any]:
        with self.lock:
            return {
                "id": self.id,
                "artifact_id": self.artifact_id,
                "version_id": self.version_id,
                "filename": self.filename,
                "state": self.state,
                "bytes_sent": self.bytes_sent,
                "total": self.total,
                "key": self.key,
                "object_uri": self.object_uri,
                "url": self.url,
                "etag": self.etag,
                "error": self.error,
            }


_JOBS: dict[str, ExportJob] = {}
_JOBS_LOCK = threading.Lock()
MAX_JOBS = 200

Connector = Callable[[str, str, float], http.client.HTTPConnection]


def _connect(scheme: str, netloc: str, timeout: float) -> http.client.HTTPConnection:
    if scheme == "https":
        return http.client.HTTPSConnection(netloc, timeout=timeout)
    return http.client.HTTPConnection(netloc, timeout=timeout)


def upload(
    job: ExportJob,
    t: Target,
    body: BinaryIO,
    sha256: str,
    content_type: str,
    *,
    connect: Connector = _connect,
    now: Callable[[], _dt.datetime] = lambda: _dt.datetime.now(_dt.timezone.utc),
) -> None:
    """PUT ``body`` (``job.total`` bytes, hash ``sha256``) at ``job.key``."""

    from openai4s import egress

    url, host, path = object_url(t, job.key)
    try:
        egress.check_url(url)
        stamp = now()
        headers = sign_request(
            "PUT",
            host,
            path,
            headers={"content-type": content_type, "content-length": str(job.total)},
            payload_sha256=sha256,
            access_key=t.access_key,
            secret_key=t.secret_key,
            region=t.region,
            now=stamp,
        )
        parts = urlsplit(url)
        conn = connect(parts.scheme, host, 60.0)
        try:
            conn.putrequest("PUT", path, skip_host=True, skip_accept_encoding=True)
            conn.putheader("Host", host)
            for name, value in headers.items():
                conn.putheader(name, value)
            conn.endheaders()
            while True:
                chunk = body.read(CHUNK)
                if not chunk:
                    break
                conn.send(chunk)
                with job.lock:
                    job.bytes_sent += len(chunk)
            response = conn.getresponse()
            payload = response.read(4096)
            status = response.status
            etag = response.getheader("ETag") or ""
        finally:
            conn.close()
        if not 200 <= status < 300:
            code = re.search(rb"<Code>([^<]{1,80})</Code>", payload or b"")
            reason = (
                code.group(1).decode("utf-8", "replace") if code else f"HTTP {status}"
            )
            raise ObjectStorageError(
                f"the storage service refused the upload: {reason}",
                "upload_refused",
                502,
            )
        with job.lock:
            job.state = "done"
            job.etag = etag.strip('"')
            job.object_uri = f"s3://{t.bucket}/{job.key}"
            job.url = presign_get(t, job.key, now=stamp)
    except Exception as exc:  # noqa: BLE001 - the job reports it
        message = str(exc).replace(t.secret_key, "***").replace(t.access_key, "***")
        with job.lock:
            job.state = "failed"
            job.error = message[:400] or type(exc).__name__


def start(
    store: Any,
    meta: dict[str, Any],
    open_snapshot: Callable[[dict[str, Any]], Any],
    *,
    connect: Connector = _connect,
) -> ExportJob:
    """Begin exporting one verified version; returns the running job."""

    t = target(store)
    total = int(meta.get("size_bytes") or meta.get("size") or 0)
    snapshot = open_snapshot(meta)
    size = int(getattr(snapshot, "size", total) or 0)
    if size > MAX_SINGLE_PUT:
        snapshot.__exit__(None, None, None)
        raise ObjectStorageError(
            "larger than one upload allows (5 GiB)", "too_large", 413
        )
    filename = str(meta.get("filename") or "artifact")
    job = ExportJob(
        id="exp-" + uuid.uuid4().hex[:16],
        artifact_id=str(meta.get("artifact_id") or ""),
        version_id=str(meta.get("version_id") or ""),
        filename=filename,
        total=size,
        key=object_key(
            t.prefix,
            str(meta.get("artifact_id") or ""),
            str(meta.get("version_id") or ""),
            filename,
        ),
    )
    with _JOBS_LOCK:
        if len(_JOBS) >= MAX_JOBS:
            for old in [k for k, v in _JOBS.items() if v.state != "running"][
                : MAX_JOBS // 2
            ]:
                _JOBS.pop(old, None)
        _JOBS[job.id] = job

    def run() -> None:
        import io

        with snapshot:
            body = (
                snapshot.stream
                if snapshot.stream is not None
                else io.BytesIO(snapshot.body or b"")
            )
            upload(
                job,
                t,
                body,
                snapshot.sha256,
                str(meta.get("content_type") or "application/octet-stream"),
                connect=connect,
            )

    threading.Thread(target=run, name=f"export-{job.id}", daemon=True).start()
    return job


def status(job_id: str) -> dict[str, Any] | None:
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
    return job.view() if job else None


__all__ = [
    "ExportJob",
    "ObjectStorageError",
    "Target",
    "object_key",
    "object_url",
    "presign_get",
    "save_settings",
    "settings_view",
    "sign_request",
    "signing_key",
    "start",
    "status",
    "target",
    "upload",
]
