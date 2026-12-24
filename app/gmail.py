"""Send mail through the Gmail API with OAuth (scope gmail.send only: this app
can send as you, but can't read your mailbox).

Client ID/secret come from .env (GMAIL_CLIENT_ID / GMAIL_CLIENT_SECRET); the
OAuth token is stored in data/gmail_token.json (git-ignored, mode 600).
"""

from __future__ import annotations

import base64
import json
import logging
import mimetypes
import os
from email.message import EmailMessage
from pathlib import Path

log = logging.getLogger("applypilot.gmail")

SCOPES = ["https://www.googleapis.com/auth/gmail.send"]
SEND_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
MAX_ATTACHMENT = 10 * 1024 * 1024


class GmailError(Exception):
    def __init__(self, message: str, *, retryable: bool = False, auth: bool = False):
        super().__init__(message)
        self.message = message
        self.retryable = retryable
        self.auth = auth


def build_message(to: str, subject: str, body: str, attachment: Path | None = None) -> EmailMessage:
    if "\n" in subject or "\r" in subject or "\n" in to or "\r" in to:
        raise GmailError("Header values must be one line")
    msg = EmailMessage()
    msg["To"] = to          # one recipient per mail: no Cc, no Bcc
    msg["Subject"] = subject
    msg.set_content(body)
    if attachment is not None:
        data = attachment.read_bytes()
        if len(data) > MAX_ATTACHMENT:
            raise GmailError("Resume is larger than 10 MB")
        ctype = mimetypes.guess_type(attachment.name)[0] or "application/octet-stream"
        maintype, subtype = ctype.split("/", 1)
        msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=attachment.name)
    return msg


class Gmail:
    def __init__(self, client_id: str, client_secret: str, token_path: Path, *, session_factory=None):
        self._client_id = client_id
        self._client_secret = client_secret
        self.token_path = token_path
        self._session_factory = session_factory   # tests inject a fake HTTP session

    def __repr__(self) -> str:      # never show secrets
        return f"Gmail(configured={self.configured}, connected={self.connected})"

    @property
    def configured(self) -> bool:
        return bool(self._client_id and self._client_secret)

    def config_problem(self) -> str:
        """Common .env mix-ups, caught before Google rejects them."""
        cid, sec = self._client_id, self._client_secret
        if not cid or not sec:
            return "Set GMAIL_CLIENT_ID and GMAIL_CLIENT_SECRET in .env, then restart."
        if not cid.endswith(".apps.googleusercontent.com"):
            return "GMAIL_CLIENT_ID should end with .apps.googleusercontent.com."
        if sec == cid or sec.endswith(".apps.googleusercontent.com"):
            return ("GMAIL_CLIENT_SECRET contains the client ID. Copy the client secret "
                    "(it usually starts with GOCSPX-) from Google Cloud Console → Clients, then restart.")
        return ""

    @property
    def connected(self) -> bool:
        try:
            return bool(json.loads(self.token_path.read_text()).get("refresh_token"))
        except (OSError, ValueError):
            return False

    # ---- OAuth ------------------------------------------------------------------

    def _client_config(self) -> dict:
        return {"installed": {
            "client_id": self._client_id, "client_secret": self._client_secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": ["http://localhost"],
        }}

    def connect(self, timeout_seconds: int = 300) -> None:
        """Opens your browser for Google's consent screen (blocking until done)."""
        if problem := self.config_problem():
            raise GmailError(problem)
        from google_auth_oauthlib.flow import InstalledAppFlow
        from oauthlib.oauth2.rfc6749.errors import AccessDeniedError, InvalidClientError, OAuth2Error
        flow = InstalledAppFlow.from_client_config(self._client_config(), SCOPES)
        try:
            creds = flow.run_local_server(host="localhost", port=0, open_browser=True,
                                          timeout_seconds=timeout_seconds,
                                          success_message="ApplyPilot can now send mail. You can close this tab.")
        except InvalidClientError:
            raise GmailError("Google rejected the client ID/secret. Check both values in .env belong to the "
                             "same OAuth client (type Desktop app), then restart.") from None
        except AccessDeniedError:
            raise GmailError("Access was denied. On the consent screen, add your Gmail address as a test user, "
                             "then try again.") from None
        except OAuth2Error as e:
            raise GmailError(f"Google sign-in failed: {e.error}") from None
        if not creds or not creds.refresh_token:
            raise GmailError("Google didn't return a refresh token; try connecting again")
        self._save(creds.to_json())

    def _save(self, token_json: str) -> None:
        self.token_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.token_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(token_json)

    def _credentials(self):
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        try:
            info = json.loads(self.token_path.read_text())
        except (OSError, ValueError):
            raise GmailError("Gmail isn't connected", auth=True) from None
        creds = Credentials.from_authorized_user_info(info, SCOPES)
        if not creds.valid:
            try:
                creds.refresh(Request())
            except Exception:
                raise GmailError("Gmail access expired or was revoked; connect again", auth=True) from None
            self._save(creds.to_json())
        return creds

    def disconnect(self) -> None:
        """Forget the token and ask Google to revoke it (best effort)."""
        try:
            token = json.loads(self.token_path.read_text()).get("refresh_token")
        except (OSError, ValueError):
            token = None
        if token:
            try:
                import requests
                requests.post(REVOKE_URL, params={"token": token}, timeout=10)
            except Exception:
                log.warning("couldn't revoke the Gmail token (it's deleted locally anyway)")
        self.token_path.unlink(missing_ok=True)

    # ---- sending -------------------------------------------------------------------

    def _session(self):
        if self._session_factory:
            return self._session_factory()
        from google.auth.transport.requests import AuthorizedSession
        return AuthorizedSession(self._credentials())

    def send(self, to: str, subject: str, body: str, attachment: Path | None = None) -> str:
        """Send one mail; returns Gmail's message id."""
        raw = base64.urlsafe_b64encode(build_message(to, subject, body, attachment).as_bytes()).decode()
        try:
            r = self._session().post(SEND_URL, json={"raw": raw}, timeout=60)
        except GmailError:
            raise
        except Exception as e:
            raise GmailError(f"Can't reach Gmail ({type(e).__name__})", retryable=True) from None
        if r.status_code == 200:
            return r.json().get("id", "")
        try:
            detail = r.json().get("error", {}).get("message", "")
        except ValueError:
            detail = ""
        detail = detail[:300]
        if r.status_code == 401:
            raise GmailError("Gmail access expired or was revoked; connect again", auth=True)
        if r.status_code == 429 or (r.status_code == 403 and "rate" in detail.lower()):
            raise GmailError("Gmail rate limit reached; try again later", retryable=True)
        if r.status_code >= 500:
            raise GmailError(f"Gmail is having trouble (HTTP {r.status_code})", retryable=True)
        raise GmailError(f"Gmail refused the mail (HTTP {r.status_code}): {detail}")
