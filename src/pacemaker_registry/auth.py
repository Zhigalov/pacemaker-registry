import base64
import os
import re
from dataclasses import dataclass
from hashlib import sha256
from hmac import compare_digest
from secrets import token_urlsafe
from urllib.parse import urlencode, urlsplit

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse
from psycopg import Error as PsycopgError

from pacemaker_registry import db
from pacemaker_registry.avatars import yandex_avatar_url


router = APIRouter(prefix="/auth")
CALLBACK_PATH = "/auth/yandex/callback"
FLOW_COOKIE = "__Host-pacers-oauth"
SESSION_COOKIE = "__Host-pacers-session"
FLOW_SECONDS = 600
SESSION_SECONDS = 7 * 24 * 60 * 60
TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_-]{43}")
# Only local page paths can be carried through the OAuth cookie.
LOGIN_RETURN_PATH = re.compile(
    r"/(?:admin/(?:support(?:/(?:moderation/)?[1-9][0-9]{0,18})?|roles|names)"
    r"|pacemakers/[1-9][0-9]{0,18}/edit|add/manual)"
)
COOKIE_OPTIONS = {"secure": True, "httponly": True, "samesite": "lax", "path": "/"}

AUTH_MESSAGES = {
    "cancelled": "Вход через Яндекс отменён.",
    "expired": "Срок ожидания входа истёк. Начните вход заново.",
    "unavailable": "Не удалось войти через Яндекс. Попробуйте ещё раз.",
    "logout": "Не удалось завершить сеанс. Попробуйте выйти ещё раз.",
}


def oauth_settings() -> tuple[str, str] | None:
    client_id = os.getenv("YANDEX_OAUTH_CLIENT_ID", "").strip()
    origin = os.getenv("YANDEX_OAUTH_ORIGIN", "https://pacersreg.ru").rstrip("/")
    parsed = urlsplit(origin)
    if client_id and parsed.scheme == "https" and parsed.hostname and not (
        parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment
    ):
        return client_id, origin
    return None


@dataclass(frozen=True)
class YandexIdentity:
    user_id: str
    login: str | None = None
    avatar_id: str | None = None
    email: str | None = None
    last_name: str | None = None
    first_name: str | None = None


@dataclass(frozen=True)
class SignedInAccount:
    id: int
    login: str | None
    avatar_id: str | None
    email: str | None = None
    last_name: str | None = None
    first_name: str | None = None

    is_admin: bool = False
    pacemaker_id: int | None = None

    def can_edit_profile(self, pacemaker_id: int) -> bool:
        return self.is_admin or self.pacemaker_id == pacemaker_id

    def can_edit_event(self, event) -> bool:
        return self.is_admin or self.id == event.captain_account_id

    @property
    def avatar_url(self) -> str | None:
        return yandex_avatar_url(self.avatar_id)


def request_account(request: Request) -> SignedInAccount | None:
    return getattr(request.state, "account", None)


def require_account(request: Request) -> SignedInAccount:
    account = request_account(request)
    if account is None:
        raise HTTPException(401, "Войдите в реестр, чтобы продолжить.")
    return account


def check_origin(request: Request) -> None:
    settings = oauth_settings()
    if not settings or request.headers.get("origin") != settings[1]:
        raise HTTPException(403, "Откройте форму на сайте реестра.")


def require_write(request: Request) -> SignedInAccount:
    account = require_account(request)
    check_origin(request)
    return account


def auth_context(request: Request) -> dict:
    login_url = "/auth/yandex"
    if request.method == "GET" and LOGIN_RETURN_PATH.fullmatch(request.url.path):
        login_url += "?" + urlencode({"return_to": request.url.path})
    return {
        "yandex_login_enabled": oauth_settings() is not None,
        "login_url": login_url,
        "signed_in_account": request_account(request),
        "auth_message": AUTH_MESSAGES.get(request.query_params.get("auth_error"))
        if request.url.path == "/" else None,
    }


def _session_hash(request: Request) -> bytes | None:
    token = request.cookies.get(SESSION_COOKIE, "")
    return sha256(token.encode("ascii")).digest() if TOKEN_PATTERN.fullmatch(token) else None


def current_account(request: Request) -> SignedInAccount | None:
    token_hash = _session_hash(request)
    if token_hash is None:
        return None
    with db.connect_database() as connection:
        row = connection.execute(
            """SELECT a.id, a.yandex_login, a.yandex_avatar_id, a.yandex_email,
                      a.yandex_last_name, a.yandex_first_name, a.is_admin, p.id
               FROM account_sessions AS s JOIN accounts AS a ON a.id = s.account_id
               LEFT JOIN pacemakers AS p ON p.account_id = a.id
               WHERE s.token_hash = %s AND s.expires_at > now()""",
            (token_hash,),
        ).fetchone()
    return SignedInAccount(*row) if row else None


def create_session(identity: YandexIdentity, previous_hash: bytes | None) -> str:
    token = token_urlsafe(32)
    with db.connect_database() as connection:
        account_id, = connection.execute(
            """INSERT INTO accounts (yandex_user_id, yandex_login, yandex_avatar_id, yandex_email,
                                     yandex_last_name, yandex_first_name)
               VALUES (%s, %s, %s, %s, %s, %s)
               ON CONFLICT (yandex_user_id) DO UPDATE
               SET yandex_login = EXCLUDED.yandex_login, yandex_avatar_id = EXCLUDED.yandex_avatar_id,
                   yandex_email = EXCLUDED.yandex_email,
                   yandex_last_name = EXCLUDED.yandex_last_name, yandex_first_name = EXCLUDED.yandex_first_name
               RETURNING id""",
            (identity.user_id, identity.login, identity.avatar_id, identity.email,
             identity.last_name, identity.first_name),
        ).fetchone()
        connection.execute("DELETE FROM account_sessions WHERE expires_at <= now()")
        if previous_hash is not None:
            connection.execute("DELETE FROM account_sessions WHERE token_hash = %s", (previous_hash,))
        connection.execute(
            """INSERT INTO account_sessions (token_hash, account_id, expires_at)
               VALUES (%s, %s, now() + %s * interval '1 second')""",
            (sha256(token.encode("ascii")).digest(), account_id, SESSION_SECONDS),
        )
    return token


def end_session(request: Request) -> None:
    token_hash = _session_hash(request)
    if token_hash is not None:
        with db.connect_database() as connection:
            connection.execute("DELETE FROM account_sessions WHERE token_hash = %s", (token_hash,))


def _redirect(location: str) -> RedirectResponse:
    return RedirectResponse(location, status_code=303, headers={
        "Cache-Control": "no-store",
        "Referrer-Policy": "no-referrer",
    })


@router.get("/yandex")
def login(review_for: int | None = None, link_for: int | None = None,
          return_to: str | None = None) -> RedirectResponse:
    settings = oauth_settings()
    if settings is None:
        raise HTTPException(404)
    client_id, origin = settings
    state, verifier = token_urlsafe(32), token_urlsafe(32)
    challenge = base64.urlsafe_b64encode(sha256(verifier.encode("ascii")).digest()).decode().rstrip("=")
    query = urlencode({
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": origin + CALLBACK_PATH,
        "scope": "login:info",
        "optional_scope": "login:avatar login:email" if os.getenv("YANDEX_OAUTH_EMAIL_ENABLED") == "1" else "login:avatar",
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    })
    response = _redirect("https://oauth.yandex.ru/authorize?" + query)
    flow = f"{state}.{verifier}"
    if link_for and 0 < link_for <= 9223372036854775807:
        flow += f".link-{link_for}"
    elif review_for and 0 < review_for <= 9223372036854775807:
        flow += f".{review_for}"
    elif return_to and LOGIN_RETURN_PATH.fullmatch(return_to):
        flow += f".{return_to}"
    response.set_cookie(FLOW_COOKIE, flow, max_age=FLOW_SECONDS, **COOKIE_OPTIONS)
    return response


def _name_from_yandex(value: object) -> str | None:
    if isinstance(value, str):
        name = " ".join(value.split())
        if name and len(name) <= 120 and name.isprintable():
            return name
    return None


def yandex_identity(client_id: str, code: str, verifier: str) -> YandexIdentity:
    with httpx.Client(timeout=4.0, trust_env=False) as client:
        token = client.post("https://oauth.yandex.ru/token", data={
            "grant_type": "authorization_code",
            "client_id": client_id,
            "code": code,
            "code_verifier": verifier,
        })
        token.raise_for_status()
        access_token = token.json()["access_token"]
        if not isinstance(access_token, str) or not access_token:
            raise ValueError("Invalid OAuth token")
        info = client.get("https://login.yandex.ru/info", params={"format": "json"},
                          headers={"Authorization": "OAuth " + access_token})
        info.raise_for_status()
        identity = info.json()
    subject = identity["id"]
    if identity["client_id"] != client_id or not isinstance(subject, str) or not re.fullmatch(r"[0-9]{1,64}", subject):
        raise ValueError("Invalid Yandex identity")
    login_name = identity.get("login")
    login_name = login_name.strip() if isinstance(login_name, str) else ""
    avatar_id = identity.get("default_avatar_id")
    if identity.get("is_avatar_empty") is not False or not isinstance(avatar_id, str) or not yandex_avatar_url(avatar_id):
        avatar_id = None
    email = identity.get("default_email")
    if not isinstance(email, str) or not re.fullmatch(r"[^\s@\x00-\x1f]+@[^\s@\x00-\x1f]+", email) or len(email) > 254:
        email = None
    return YandexIdentity(
        subject, login_name[:128] or None, avatar_id, email,
        _name_from_yandex(identity.get("last_name")), _name_from_yandex(identity.get("first_name")),
    )


@router.get("/yandex/callback")
def callback(request: Request) -> RedirectResponse:
    settings = oauth_settings()
    if settings is None:
        raise HTTPException(404)
    client_id, _ = settings
    state, _, remainder = request.cookies.get(FLOW_COOKIE, "").partition(".")
    verifier, _, destination = remainder.partition(".")
    returned_state = request.query_params.get("state", "")
    code = request.query_params.get("code", "")
    error = request.query_params.get("error")
    session = None
    if not (TOKEN_PATTERN.fullmatch(state) and TOKEN_PATTERN.fullmatch(verifier)
            and TOKEN_PATTERN.fullmatch(returned_state) and compare_digest(state, returned_state)):
        location = "/?auth_error=expired"
    elif error == "access_denied":
        location = "/?auth_error=cancelled"
    elif error or not code or len(code) > 1024:
        location = "/?auth_error=unavailable"
    else:
        try:
            identity = yandex_identity(client_id, code, verifier)
            session = create_session(identity, _session_hash(request))
            location = "/account/profile"
            if candidate := re.fullmatch(r"link-([1-9][0-9]{0,18})", destination):
                location += f"?candidate_id={candidate[1]}"
            elif re.fullmatch(r"[1-9][0-9]{0,18}", destination):
                location = f"/pacemakers/{destination}#reviews"
            elif LOGIN_RETURN_PATH.fullmatch(destination):
                location = destination
        except (httpx.HTTPError, ValueError, KeyError, TypeError, PsycopgError, RuntimeError):
            location = "/?auth_error=unavailable"
    response = _redirect(location)
    response.delete_cookie(FLOW_COOKIE, **COOKIE_OPTIONS)
    if session:
        response.set_cookie(SESSION_COOKIE, session, max_age=SESSION_SECONDS, **COOKIE_OPTIONS)
    return response


@router.post("/logout")
def logout(request: Request) -> RedirectResponse:
    settings = oauth_settings()
    if settings is None:
        raise HTTPException(404)
    if request.headers.get("origin") != settings[1]:
        raise HTTPException(403)
    try:
        end_session(request)
    except (PsycopgError, RuntimeError):
        return _redirect("/?auth_error=logout")
    response = _redirect("/")
    response.delete_cookie(SESSION_COOKIE, **COOKIE_OPTIONS)
    response.delete_cookie(FLOW_COOKIE, **COOKIE_OPTIONS)
    return response
