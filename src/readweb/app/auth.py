"""Host and origin validation, signed private sessions and login throttling."""

import hmac
import ipaddress
import logging
import os
import re
import secrets
from collections import deque
from collections.abc import Callable
from hashlib import sha256
from pathlib import Path
from threading import Lock
from time import monotonic, time
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from filelock import FileLock
from pydantic import BaseModel, Field, ValidationError

from readweb.core.config import origin
from readweb.core.store import write_model

COOKIE = "readweb_session"
SESSION_TTL = 7 * 24 * 60 * 60
HOST_RE = re.compile(r"(localhost|[0-9.]+|\[[a-f0-9:.]+\])(?::([0-9]{1,5}))?", re.I)
MUTATIONS = {"POST", "PUT", "PATCH", "DELETE"}
MAX_SESSION_EPOCH = 9_999_999_999_999_999
log = logging.getLogger(__name__)


def is_loopback(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def _loopback_authority(authority: str) -> bool:
    match = HOST_RE.fullmatch(authority)
    return (
        match is not None
        and (match[2] is None or 1 <= int(match[2]) <= 65535)
        and is_loopback(match[1])
    )


class SessionSecret(BaseModel):
    key: str = Field(pattern=r"^[a-fA-F0-9]{64}$", repr=False)
    session_epoch: int = Field(ge=1, le=MAX_SESSION_EPOCH)


class Login(BaseModel):
    token: str = Field(max_length=4096, repr=False)


class Security:
    def __init__(self, root: Path, host: str, public_origin: str | None = None):
        self.public_origin = public_origin or os.environ.get("READWEB_PUBLIC_ORIGIN")
        self.public = origin(self.public_origin) if self.public_origin else None
        if self.public_origin:
            parts = urlsplit(self.public_origin)
            if parts.path not in {"", "/"} or parts.query or parts.fragment:
                raise ValueError("READWEB_PUBLIC_ORIGIN must be an HTTP(S) origin")
        self.private = not is_loopback(host) or bool(self.public)
        token = os.environ.get("READWEB_AUTH_TOKEN")
        if (
            not token
            and (file := os.environ.get("READWEB_AUTH_TOKEN_FILE"))
            and self.private
        ):
            token = Path(file).read_text(encoding="utf-8").strip()
        if self.private and not token:
            raise ValueError(
                "Private deployment requires READWEB_AUTH_TOKEN or READWEB_AUTH_TOKEN_FILE"
            )
        self.password_hash = sha256((token or "").encode()).digest()
        self.session_path = root / ".session_secret"
        self.session_lock = FileLock(root / ".session.lock")
        self.login_attempts: deque[tuple[float, str]] = deque()
        self.login_lock = Lock()
        if self.private:
            try:
                self._secret()
            except OSError:
                raise ValueError("Unable to read or create .session_secret") from None

    def _secret(self) -> SessionSecret:
        def read() -> SessionSecret:
            return SessionSecret.model_validate_json(self.session_path.read_bytes())

        try:
            return read()
        except (FileNotFoundError, ValidationError):
            with self.session_lock:
                try:
                    return read()
                except ValidationError:
                    log.warning(
                        "Invalid .session_secret. Rotating the private session key."
                    )
                except FileNotFoundError:
                    pass
                secret = SessionSecret(key=secrets.token_hex(32), session_epoch=1)
                write_model(self.session_path, secret)
                return secret

    def _sign(self, secret: SessionSecret, value: str) -> str:
        return hmac.digest(bytes.fromhex(secret.key), value.encode(), "sha256").hex()

    def _matches(self, token: str) -> bool:
        return hmac.compare_digest(sha256(token.encode()).digest(), self.password_hash)

    def _valid_session(self, value: str) -> bool:
        match = re.fullmatch(
            r"(\d{1,12})\.(\d{1,16})\.([a-f0-9]{64})\.([a-f0-9]{64})", value
        )
        if not match:
            return False
        expiry, epoch, _, signature = match.groups()
        try:
            secret = self._secret()
        except OSError:
            log.warning(
                "Unable to access .session_secret. Rejecting the session cookie."
            )
            return False
        return (
            int(expiry) >= time()
            and int(epoch) == secret.session_epoch
            and hmac.compare_digest(
                signature, self._sign(secret, value.rsplit(".", 1)[0])
            )
        )

    def _same_origin(self, request: Request, bearer: bool) -> bool:
        value = request.headers.get("origin")
        if not value:
            return bearer and self.private
        try:
            supplied = origin(value)
            request_origin = origin(str(request.base_url))
            parts = urlsplit(value)
            if parts.path or parts.query or parts.fragment:
                return False
            if self.public:
                return supplied == self.public
            if self.private:
                return supplied == request_origin
            return (
                _loopback_authority(parts.netloc)
                and supplied[0] == request_origin[0]
                and supplied[2] == request_origin[2]
            )
        except ValueError:
            return False

    def _check_login(self, address: str, token: str) -> bool | None:
        now = monotonic()
        with self.login_lock:
            while self.login_attempts and now - self.login_attempts[0][0] > 60:
                self.login_attempts.popleft()
            if (
                len(self.login_attempts) >= 30
                or sum(ip == address for _, ip in self.login_attempts) >= 5
            ):
                return None
            valid = self._matches(token)
            if not valid:
                self.login_attempts.append((now, address))
            return valid

    def can_read(self, request: Request) -> bool:
        if not self.private:
            return True
        bearer = request.headers.get("authorization", "")
        return (
            bearer.startswith("Bearer ") and self._matches(bearer[7:])
        ) or self._valid_session(request.cookies.get(COOKIE, ""))

    def install(self, app: FastAPI, on_logout: Callable[[], None]) -> None:
        @app.middleware("http")
        async def protect(request: Request, call_next):
            hosts = request.headers.getlist("host")
            path = request.url.path
            bearer = request.headers.get("authorization", "")
            bearer_ok = (
                self.private
                and bearer.startswith("Bearer ")
                and self._matches(bearer[7:])
            )
            valid_host = len(hosts) == 1 and (
                self.private or _loopback_authority(hosts[0])
            )
            forwarded = any(
                k == "forwarded" or k.startswith("x-forwarded-")
                for k in request.headers
            )
            forbidden = (
                not valid_host
                or (not self.private and forwarded)
                or (
                    request.method in MUTATIONS
                    and not self._same_origin(request, bearer_ok)
                )
                or (
                    request.headers.get("sec-fetch-site") == "cross-site"
                    and request.headers.get("sec-fetch-mode") != "navigate"
                )
            )
            if forbidden:
                response = JSONResponse({"detail": "请求来源不受信任"}, status_code=403)
            elif (
                self.private
                and not bearer_ok
                and path != "/login"
                and not path.startswith("/static/")
                and not self._valid_session(request.cookies.get(COOKIE, ""))
            ):
                if request.method == "GET" and not path.startswith(
                    ("/api/", "/assets/")
                ):
                    response = RedirectResponse("/login", status_code=303)
                else:
                    response = JSONResponse({"detail": "需要登录"}, status_code=401)
            else:
                response = await call_next(request)
            response.headers["X-Frame-Options"] = "DENY"
            response.headers["Content-Security-Policy"] = "frame-ancestors 'none'"
            response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
            return response

        @app.get("/login", response_class=HTMLResponse)
        def login_page():
            from readweb.renderer.render import env

            return env.get_template("login.html").render()

        @app.post("/login")
        def login(body: Login, request: Request):
            if not self.private:
                return JSONResponse({"detail": "无需登录"}, status_code=404)
            ip = request.client.host if request.client else ""
            valid = self._check_login(ip, body.token)
            if valid is None:
                return JSONResponse({"detail": "登录尝试过多"}, status_code=429)
            if not valid:
                return JSONResponse({"detail": "口令不正确"}, status_code=401)
            try:
                secret = self._secret()
            except OSError:
                return JSONResponse({"detail": "无法读取会话密钥"}, status_code=503)
            value = f"{int(time()) + SESSION_TTL}.{secret.session_epoch}.{secrets.token_hex(32)}"
            response = JSONResponse({"ok": True})
            response.set_cookie(
                COOKIE,
                f"{value}.{self._sign(secret, value)}",
                max_age=SESSION_TTL,
                httponly=True,
                samesite="lax",
                secure=request.url.scheme == "https"
                or bool(self.public and self.public[0] == "https"),
            )
            return response

        @app.post("/logout")
        async def logout():
            if self.private:
                try:
                    with self.session_lock:
                        secret = self._secret()
                        if secret.session_epoch == MAX_SESSION_EPOCH:
                            secret = SessionSecret(
                                key=secrets.token_hex(32), session_epoch=1
                            )
                        else:
                            secret.session_epoch += 1
                        write_model(self.session_path, secret)
                except OSError:
                    return JSONResponse({"detail": "无法更新会话密钥"}, status_code=503)
                on_logout()
            response = JSONResponse({"ok": True})
            response.delete_cookie(COOKIE)
            return response
