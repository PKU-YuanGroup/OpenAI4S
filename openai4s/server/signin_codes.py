"""Single-use, short-lived sign-in links (G-8).

`openai4s url` used to print `/?token=<access token>`: the daemon's long-lived
credential, the same after every restart, traded by the browser for a 30-day
cookie. Pasted into a chat, a ticket or a shell history, it stayed a key to
the daemon for as long as the token file lived.

Now `openai4s url` (and `openai4s open`) asks the running daemon for a sign-in
code over an authenticated local call and prints ``/signin?code=<code>``. The
code is good for one sign-in within three minutes. The long-lived token keeps
working for API clients and for the existing ``/?token=`` bootstrap (`openai4s
url --token` prints that form); only the link a person is handed changes.

Threats, and what answers each:

* **Replay.** A code is removed the moment it is redeemed, successfully or
  not-yet-expired, so a link works once; an expired code is refused and
  dropped.
* **Prefetch.** ``GET /signin`` only shows a page with a *Sign in* button; it
  never consumes the code. Only the explicit ``POST /signin`` the button sends
  does, so a chat client, mail scanner or browser preloader that fetches the
  link cannot burn it (and cannot sign itself in either: it would need to
  POST). A cross-origin POST (an ``Origin`` that is not this host) is refused.
* **Brute force.** A code is 32 random bytes (43 URL-safe characters), lives
  three minutes, and at most `MAX_OUTSTANDING` exist at once. Failed
  redemptions are counted: past `MAX_FAILURES` within `FAILURE_WINDOW_S`
  every redemption is refused with 429 until the window passes.
* **Timing.** Codes are stored only as SHA-256 digests and looked up by the
  digest of what was presented, so lookup time depends on a hash the caller
  cannot steer toward a stored value, not on how many leading characters of
  a real code it guessed. A malformed code is refused by shape before lookup.

The codes live in this process only: a restart invalidates every outstanding
one, which is the right failure for a three-minute credential.
"""

from __future__ import annotations

import hashlib
import html
import re
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs

#: How long a code works.
TTL_S = 180
#: Bytes of randomness per code.
CODE_BYTES = 32
#: Outstanding codes kept at once; minting past it drops the oldest.
MAX_OUTSTANDING = 32
#: Failed redemptions tolerated per window before every redemption is refused.
MAX_FAILURES = 20
FAILURE_WINDOW_S = 60.0

#: What `secrets.token_urlsafe(CODE_BYTES)` produces; anything else is refused
#: before a lookup.
_CODE_SHAPE = re.compile(r"[A-Za-z0-9_-]{40,64}")

#: The path a person opens, and the route the CLI mints from.
SIGNIN_PATH = "/signin"
MINT_ROUTE = "/auth/signin-code"

OK = "ok"
INVALID = "invalid"
THROTTLED = "throttled"


def _digest(code: str) -> str:
    return hashlib.sha256(code.encode("utf-8")).hexdigest()


def well_formed(code: Any) -> bool:
    return isinstance(code, str) and _CODE_SHAPE.fullmatch(code) is not None


@dataclass
class SignInCodes:
    """The daemon's outstanding sign-in codes, by digest, with expiry."""

    ttl_s: float = TTL_S
    clock: Callable[[], float] = time.monotonic
    _codes: dict[str, float] = field(default_factory=dict)
    _failures: list[float] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def _prune(self, now: float) -> None:
        for digest in [d for d, until in self._codes.items() if until <= now]:
            del self._codes[digest]
        cutoff = now - FAILURE_WINDOW_S
        self._failures = [t for t in self._failures if t > cutoff]

    def mint(self) -> dict[str, Any]:
        """A fresh code and how long it lives: ``{"code", "expires_in"}``."""
        code = secrets.token_urlsafe(CODE_BYTES)
        with self._lock:
            now = self.clock()
            self._prune(now)
            while len(self._codes) >= MAX_OUTSTANDING:
                oldest = min(self._codes, key=self._codes.__getitem__)
                del self._codes[oldest]
            self._codes[_digest(code)] = now + self.ttl_s
        return {"code": code, "expires_in": int(self.ttl_s)}

    def redeem(self, code: Any) -> str:
        """`OK` once per code within its lifetime; `INVALID`; or `THROTTLED`."""
        with self._lock:
            now = self.clock()
            self._prune(now)
            if len(self._failures) >= MAX_FAILURES:
                return THROTTLED
            until = self._codes.pop(_digest(code), None) if well_formed(code) else None
            if until is None or until <= now:
                self._failures.append(now)
                return INVALID
            return OK

    def outstanding(self) -> int:
        with self._lock:
            self._prune(self.clock())
            return len(self._codes)


_CODES = SignInCodes()


def codes() -> SignInCodes:
    """This daemon process's code store."""
    return _CODES


# --------------------------------------------------------------------------
# the landing page
# --------------------------------------------------------------------------

_STYLE = (
    "<style>body{font:15px/1.6 -apple-system,system-ui,sans-serif;"
    "max-width:30rem;margin:14vh auto;padding:0 1.5rem;color:#222}"
    "button{font:inherit;padding:.6em 1.6em;border:0;border-radius:8px;"
    "background:#e8654a;color:#fff;cursor:pointer}"
    "button:focus-visible{outline:3px solid #1f6feb;outline-offset:2px}"
    "code{background:#f4f4f5;padding:.15em .4em;border-radius:4px;"
    "font:13px ui-monospace,SFMono-Regular,Menlo,monospace}"
    "@media(prefers-color-scheme:dark){body{background:#18181b;color:#e4e4e7}"
    "code{background:#27272a}}</style>"
)

_COPY = {
    "en": {
        "lang": "en",
        "title": "Sign in",
        "lead": "Sign in to OpenAI4S in this browser.",
        "note": (
            "This link works once and for three minutes. This browser then "
            "stays signed in."
        ),
        "button": "Sign in",
        "bad_title": "This sign-in link no longer works",
        "bad": (
            "It was already used, it expired (links last three minutes), or "
            "the daemon restarted. Run <code>openai4s url</code> or "
            "<code>openai4s open</code> for a new one."
        ),
        "slow_title": "Too many attempts",
        "slow": "Wait a minute, then open a new link from <code>openai4s url</code>.",
    },
    "zh": {
        "lang": "zh-CN",
        "title": "登录",
        "lead": "在这个浏览器中登录 OpenAI4S。",
        "note": "这个链接只能使用一次，三分钟内有效。登录后这个浏览器会保持登录状态。",
        "button": "登录",
        "bad_title": "这个登录链接已经失效",
        "bad": (
            "它已经用过、已经过期（链接有效期为三分钟），或者守护进程重启过。"
            "运行 <code>openai4s url</code> 或 <code>openai4s open</code> 获取新的链接。"
        ),
        "slow_title": "尝试次数过多",
        "slow": "请等一分钟，然后用 <code>openai4s url</code> 获取新的链接。",
    },
}


def _language(accept_language: str) -> str:
    first = str(accept_language or "").split(",")[0].strip().casefold()
    return "zh" if first.startswith("zh") else "en"


def _page(language: str, title: str, body: str) -> bytes:
    words = _COPY[language]
    return (
        f"<!doctype html><html lang={words['lang']}><meta charset=utf-8>"
        f"<meta name=viewport content='width=device-width,initial-scale=1'>"
        f"<meta name=referrer content=same-origin>"
        f"<title>OpenAI4S — {title}</title>{_STYLE}<h1>{title}</h1>{body}"
    ).encode("utf-8")


def landing_page(code: str, accept_language: str = "") -> bytes:
    """``GET /signin``: a form that POSTs the code. Never consumes it."""
    language = _language(accept_language)
    words = _COPY[language]
    if not well_formed(code):
        return expired_page(accept_language)
    return _page(
        language,
        words["title"],
        f"<p>{words['lead']}</p>"
        f"<form method=post action={SIGNIN_PATH}>"
        f'<input type=hidden name=code value="{html.escape(code, quote=True)}">'
        f"<button type=submit autofocus>{words['button']}</button></form>"
        f"<p>{words['note']}</p>",
    )


def expired_page(accept_language: str = "") -> bytes:
    language = _language(accept_language)
    words = _COPY[language]
    return _page(language, words["bad_title"], f"<p>{words['bad']}</p>")


def throttled_page(accept_language: str = "") -> bytes:
    language = _language(accept_language)
    words = _COPY[language]
    return _page(language, words["slow_title"], f"<p>{words['slow']}</p>")


def _same_origin(handler: Any) -> bool:
    """No `Origin` (a form from this page may omit it), or exactly this host."""
    from urllib.parse import urlparse

    origin = handler.headers.get("Origin")
    if not origin or origin == "null":
        return not origin
    return urlparse(origin).netloc == (handler.headers.get("Host") or "")


def respond(
    handler: Any, *, method: str, query: str, auth_token: str, base: str = ""
) -> None:
    """Answer ``/signin`` on the gateway's request ``handler``.

    ``GET`` shows the page (never consumes); ``POST`` redeems the form's code
    and, once, trades it for the same browser cookie the ``/?token=``
    bootstrap sets, then sends the browser to ``/``.
    """
    from openai4s.server import base_path, local_auth

    language = handler.headers.get("Accept-Language", "")
    html_type = "text/html; charset=utf-8"
    # `same-origin`, not `no-referrer`: under `no-referrer` a browser sends
    # `Origin: null` on the form's own POST, which the cross-origin check
    # below must refuse. The code still never leaves the origin in a Referer.
    private = {"Cache-Control": "no-store", "Referrer-Policy": "same-origin"}
    if method == "GET":
        # G-10: under a base path the form posts to `<base>/signin`; unset
        # (`base=""`), the page is unchanged.
        page = base_path.page(landing_page(code_from_query(query), language), base)
        handler._send(200, page, html_type, private)
        return
    if method != "POST":
        handler._send(405, b"", "text/plain", {"Allow": "GET, POST"})
        return
    if not _same_origin(handler):
        handler.close_connection = True
        handler._send(403, expired_page(language), html_type, private)
        return
    body = handler._read_request_body(limit=4096)
    outcome = codes().redeem(code_from_form(body))
    if outcome == THROTTLED:
        handler._send(429, throttled_page(language), html_type, private)
        return
    if outcome != OK or not auth_token:
        handler._send(400, expired_page(language), html_type, private)
        return
    handler._send(
        303,
        b"",
        "text/plain",
        {
            **private,
            "Location": "/",
            "Set-Cookie": local_auth.session_cookie(auth_token),
        },
    )


def respond_mint(handler: Any, *, method: str, team_mode: bool) -> None:
    """``POST /api/v1/auth/signin-code`` (authenticated): a fresh code.

    Behind the token gate like every other API route, so only a holder of the
    access token -- the local CLI -- can mint one. Team mode signs people in
    with accounts at ``/login``; there is no code to give.
    """
    if method != "POST":
        handler._json({"error": "use POST"}, 405)
        return
    if team_mode:
        handler._json(
            {
                "error": "team mode signs in with accounts at /login",
                "code": "team_mode",
            },
            409,
        )
        return
    minted = codes().mint()
    handler._json(
        {
            "code": minted["code"],
            "path": f"{SIGNIN_PATH}?code={minted['code']}",
            "expires_in": minted["expires_in"],
        }
    )


def code_from_query(query: str) -> str:
    return (parse_qs(query or "").get("code") or [""])[0]


def code_from_form(body: bytes) -> str:
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError:
        return ""
    return (parse_qs(text).get("code") or [""])[0]


__all__ = [
    "INVALID",
    "MAX_FAILURES",
    "MINT_ROUTE",
    "OK",
    "SIGNIN_PATH",
    "SignInCodes",
    "THROTTLED",
    "TTL_S",
    "code_from_form",
    "code_from_query",
    "codes",
    "expired_page",
    "landing_page",
    "respond",
    "respond_mint",
    "throttled_page",
    "well_formed",
]
