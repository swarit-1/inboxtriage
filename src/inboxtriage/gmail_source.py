"""Optional Gmail API (read-only) backend.

Kept in its own module and imported lazily so the core package has no hard
dependency on google-api-python-client. Enable with EMAIL_SOURCE=gmail and a
stored OAuth token in Secrets Manager under EMAIL_SECRET_NAME with shape:

    {"token": ..., "refresh_token": ..., "client_id": ..., "client_secret": ...}

Scope required: https://www.googleapis.com/auth/gmail.readonly
"""

from __future__ import annotations

import base64
from datetime import datetime, timezone

from .config import Settings, get_secret
from .models import Message


class GmailSource:
    def __init__(self, settings: Settings):
        self.s = settings

    def _service(self):
        from google.oauth2.credentials import Credentials  # type: ignore
        from googleapiclient.discovery import build  # type: ignore

        creds_data = get_secret(self.s.email_secret_name, self.s.bedrock_region)
        creds = Credentials(
            token=creds_data.get("token"),
            refresh_token=creds_data.get("refresh_token"),
            client_id=creds_data.get("client_id"),
            client_secret=creds_data.get("client_secret"),
            token_uri="https://oauth2.googleapis.com/token",
            scopes=["https://www.googleapis.com/auth/gmail.readonly"],
        )
        return build("gmail", "v1", credentials=creds, cache_discovery=False)

    def fetch_since(self, since: datetime, owner_email: str) -> list[Message]:
        svc = self._service()
        query = f"after:{int(since.timestamp())}"
        resp = svc.users().messages().list(userId="me", q=query, maxResults=100).execute()
        out: list[Message] = []
        for ref in resp.get("messages", []):
            full = svc.users().messages().get(userId="me", id=ref["id"], format="full").execute()
            out.append(self._to_message(full, owner_email))
        return [m for m in out if m.received_at >= since]

    @staticmethod
    def _header(payload: dict, name: str) -> str:
        for h in payload.get("headers", []):
            if h.get("name", "").lower() == name.lower():
                return h.get("value", "")
        return ""

    def _to_message(self, full: dict, owner_email: str) -> Message:
        import email.utils

        payload = full.get("payload", {})
        from_raw = self._header(payload, "From")
        name, addr = email.utils.parseaddr(from_raw)
        to_field = (self._header(payload, "To") + "," + self._header(payload, "Cc")).lower()
        received = datetime.fromtimestamp(int(full["internalDate"]) / 1000, tz=timezone.utc)
        snippet = full.get("snippet", "")
        body = self._plain_body(payload) or snippet
        return Message(
            id=full["id"],
            thread_id=full.get("threadId", full["id"]),
            sender=name or addr,
            sender_email=addr.lower(),
            subject=self._header(payload, "Subject") or "(no subject)",
            snippet=" ".join(body.split())[:1500],
            received_at=received,
            to_me=owner_email.lower() in to_field,
            from_me=addr.lower() == owner_email.lower(),
        )

    def _plain_body(self, payload: dict) -> str:
        if payload.get("mimeType") == "text/plain":
            data = payload.get("body", {}).get("data")
            if data:
                return base64.urlsafe_b64decode(data).decode("utf-8", "replace")
        for part in payload.get("parts", []) or []:
            text = self._plain_body(part)
            if text:
                return text
        return ""
