"""Read the user's own job-alert emails from Gmail: official API, read-only, one label.

Setup (once, by the user): create a Google Cloud "Desktop app" OAuth client, download its
JSON to data/gmail_client_secret.json, then run `jobbot auto alerts --connect`. A browser
window asks for read-only access; the refresh token is saved to data/gmail_token.json
(both gitignored, never committed). Only messages matching the query (by default the
label `jobbot-alerts`) are read. Nothing is sent, changed or deleted in the mailbox.

OAuth flow: installed-app loopback redirect (http://127.0.0.1:<random port>) with PKCE,
as documented by Google for desktop apps. Implemented with httpx + the standard library.
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import time
import webbrowser
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://gmail.googleapis.com/gmail/v1/users/me"
CLIENT_FILE = "gmail_client_secret.json"
TOKEN_FILE = "gmail_token.json"
LOGIN_TIMEOUT_S = 300

Notify = Callable[[str], None]


class GmailError(RuntimeError):
    """Gmail could not be reached or the login is missing/expired. Message says what to do."""


@dataclass(frozen=True)
class Client:
    client_id: str
    client_secret: str


@dataclass
class Message:
    id: str
    sender: str
    subject: str
    date: str
    html: str
    text: str


def load_client(data_dir: Path) -> Client:
    path = data_dir / CLIENT_FILE
    if not path.exists():
        raise GmailError(
            f"{path} not found. Create a Google Cloud OAuth client of type 'Desktop app', "
            f"download its JSON and save it as {path} (see the user manual)."
        )
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        info = raw.get("installed") or raw.get("web") or raw
        return Client(str(info["client_id"]), str(info.get("client_secret", "")))
    except (ValueError, KeyError, AttributeError) as e:
        raise GmailError(f"{path} is not a Google OAuth client file: {e}") from e


def _pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)[:96]
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


class _Catcher(BaseHTTPRequestHandler):
    result: dict[str, str] = {}

    def do_GET(self) -> None:  # noqa: N802 - http.server API
        query = parse_qs(urlsplit(self.path).query)
        type(self).result = {k: v[0] for k, v in query.items()}
        ok = "code" in type(self).result
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        msg = "jobbot: Gmail connected. You can close this tab." if ok else "jobbot: login failed."
        self.wfile.write(msg.encode("utf-8"))

    def log_message(self, *args: object) -> None:  # keep the console quiet
        pass


def connect(
    data_dir: Path,
    *,
    open_url: Callable[[str], object] = webbrowser.open,
    http: httpx.Client | None = None,
    notify: Notify = print,
) -> None:
    """Interactive one-time login: the user approves read-only access in their browser."""
    client = load_client(data_dir)
    verifier, challenge = _pkce()
    state = secrets.token_urlsafe(24)
    server = HTTPServer(("127.0.0.1", 0), _Catcher)
    server.timeout = LOGIN_TIMEOUT_S
    redirect = f"http://127.0.0.1:{server.server_address[1]}"
    url = (
        AUTH_URL
        + "?"
        + urlencode(
            {
                "client_id": client.client_id,
                "redirect_uri": redirect,
                "response_type": "code",
                "scope": SCOPE,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "state": state,
                "access_type": "offline",
                "prompt": "consent",
            }
        )
    )
    notify("Opening your browser to allow read-only Gmail access...")
    notify(f"If it doesn't open, visit:\n{url}")
    open_url(url)
    _Catcher.result = {}
    server.handle_request()  # one request, or timeout
    server.server_close()
    got = _Catcher.result
    if got.get("state") != state or "code" not in got:
        raise GmailError(f"Gmail login was not completed ({got.get('error', 'no answer')}).")
    own = http is None
    http = http or httpx.Client(timeout=30)
    try:
        r = http.post(
            TOKEN_URL,
            data={
                "code": got["code"],
                "client_id": client.client_id,
                "client_secret": client.client_secret,
                "code_verifier": verifier,
                "grant_type": "authorization_code",
                "redirect_uri": redirect,
            },
        )
    finally:
        if own:
            http.close()
    if r.status_code != 200:
        raise GmailError(f"Token exchange failed: HTTP {r.status_code} {r.text[:200]}")
    _save_token(data_dir, r.json())
    notify("Gmail connected (read-only).")


def _save_token(data_dir: Path, token: dict) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    path = data_dir / TOKEN_FILE
    old = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    merged = {**old, **token, "expires_at": time.time() + float(token.get("expires_in", 0))}
    path.write_text(json.dumps(merged), encoding="utf-8")


class Gmail:
    """Read-only Gmail access with the saved token (refreshed when it expires)."""

    def __init__(self, data_dir: Path, http: httpx.Client | None = None) -> None:
        self.data_dir = data_dir
        self.client = load_client(data_dir)
        path = data_dir / TOKEN_FILE
        if not path.exists():
            raise GmailError("Gmail is not connected. Run: jobbot auto alerts --connect")
        self.token = json.loads(path.read_text(encoding="utf-8"))
        self.http = http or httpx.Client(timeout=40)

    def close(self) -> None:
        self.http.close()

    def __enter__(self) -> Gmail:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _access(self) -> str:
        if self.token.get("access_token") and self.token.get("expires_at", 0) > time.time() + 60:
            return str(self.token["access_token"])
        refresh = self.token.get("refresh_token")
        if not refresh:
            raise GmailError("Gmail login has no refresh token. Run: jobbot auto alerts --connect")
        r = self.http.post(
            TOKEN_URL,
            data={
                "client_id": self.client.client_id,
                "client_secret": self.client.client_secret,
                "refresh_token": refresh,
                "grant_type": "refresh_token",
            },
        )
        if r.status_code != 200:
            raise GmailError(
                "Gmail login expired (Google expires test-app logins after 7 days). "
                "Run: jobbot auto alerts --connect"
            )
        _save_token(self.data_dir, r.json())
        self.token = json.loads((self.data_dir / TOKEN_FILE).read_text(encoding="utf-8"))
        return str(self.token["access_token"])

    def _get(self, path: str, **params: object) -> dict:
        try:
            r = self.http.get(
                f"{API}/{path}",
                params={k: v for k, v in params.items() if v is not None},
                headers={"Authorization": f"Bearer {self._access()}"},
            )
        except httpx.HTTPError as e:
            raise GmailError(f"Gmail not reachable: {e}") from e
        if r.status_code != 200:
            raise GmailError(f"Gmail API {path}: HTTP {r.status_code} {r.text[:200]}")
        return r.json()

    def message_ids(self, query: str, limit: int = 200) -> list[str]:
        ids: list[str] = []
        page = None
        while len(ids) < limit:
            data = self._get("messages", q=query, maxResults=min(100, limit), pageToken=page)
            ids += [m["id"] for m in data.get("messages") or []]
            page = data.get("nextPageToken")
            if not page:
                break
        return ids[:limit]

    def message(self, msg_id: str) -> Message:
        """One message, fetched raw and parsed by the standard email package (handles
        quoted-printable, charsets and nested parts)."""
        data = self._get(f"messages/{msg_id}", format="raw")
        raw = data.get("raw") or ""
        return message_from_bytes(msg_id, base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))

    def messages(self, query: str, limit: int = 200) -> Iterator[Message]:
        for msg_id in self.message_ids(query, limit):
            yield self.message(msg_id)


def message_from_bytes(msg_id: str, raw: bytes) -> Message:
    """An RFC 822 email (bytes) -> sender, subject, date and its HTML / plain-text bodies."""
    from email import policy
    from email.parser import BytesParser

    msg = BytesParser(policy=policy.default).parsebytes(raw)
    html = msg.get_body(preferencelist=("html",))
    text = msg.get_body(preferencelist=("plain",))
    return Message(
        id=msg_id,
        sender=str(msg.get("From", "")),
        subject=str(msg.get("Subject", "")),
        date=str(msg.get("Date", "")),
        html=_content(html),
        text=_content(text),
    )


def _content(part) -> str:
    if part is None:
        return ""
    try:
        return str(part.get_content())
    except (LookupError, ValueError):  # unknown charset: decode leniently
        payload = part.get_payload(decode=True) or b""
        return payload.decode("utf-8", errors="replace")


def read_eml_dir(folder: Path) -> Iterator[Message]:
    """Alert emails saved as .eml files (Outlook / Thunderbird / Gmail "Download message"):
    an alternative to connecting Gmail."""
    for path in sorted(folder.glob("*.eml")):
        yield message_from_bytes(path.name, path.read_bytes())
