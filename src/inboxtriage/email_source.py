"""Stage 1: fetch new messages since the last run.

Two real backends plus a fake:

  * ``imap``  — works with Gmail app-passwords or any IMAP host. Simplest to
    demo on Free Tier; credentials come from Secrets Manager.
  * ``gmail`` — Gmail API read-only, for OAuth token setups.
  * ``fake``  — in-memory list, used by scripts/local_run.py and tests.

Backends normalise into :class:`~inboxtriage.models.Message` so nothing
downstream knows or cares where mail came from.
"""

from __future__ import annotations

import email
import email.header
import email.utils
import imaplib
import logging
from datetime import datetime, timezone
from email.message import Message as EmailMessage
from typing import Iterable, Protocol

from .config import Settings, get_secret
from .models import Message

log = logging.getLogger(__name__)


class EmailSource(Protocol):
    def fetch_since(self, since: datetime, owner_email: str) -> list[Message]: ...


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _plain_snippet(msg: EmailMessage, limit: int = 1500) -> str:
    """Extract a plain-text preview from a parsed email."""
    body = ""
    if msg.is_multipart():
        for part in msg.walk():
            if part.get_content_type() == "text/plain" and not part.get_filename():
                try:
                    body = part.get_payload(decode=True).decode(
                        part.get_content_charset() or "utf-8", "replace"
                    )
                    break
                except Exception:  # noqa: BLE001
                    continue
    else:
        try:
            body = msg.get_payload(decode=True).decode(
                msg.get_content_charset() or "utf-8", "replace"
            )
        except Exception:  # noqa: BLE001
            body = str(msg.get_payload())
    return " ".join(body.split())[:limit]


def _parse_date(raw: str | None) -> datetime:
    if not raw:
        return datetime.now(timezone.utc)
    try:
        dt = email.utils.parsedate_to_datetime(raw)
    except (TypeError, ValueError):
        # A malformed Date header must not abort the run; treat as "just now"
        # so the message is still triaged rather than dropped.
        return datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _decode_header(raw: str | None) -> str:
    """Decode RFC 2047 encoded-words (=?UTF-8?B?…?=) into readable text."""
    if not raw:
        return ""
    try:
        parts = email.header.decode_header(raw)
    except Exception:  # noqa: BLE001 — an undecodable header is shown raw
        return raw
    return "".join(
        data.decode(charset or "utf-8", "replace") if isinstance(data, bytes) else data
        for data, charset in parts
    )


def _addr(raw: str | None) -> tuple[str, str]:
    name, addr = email.utils.parseaddr(raw or "")
    return (_decode_header(name) or addr, addr.lower())


# --------------------------------------------------------------------------- #
# IMAP backend
# --------------------------------------------------------------------------- #
class ImapSource:
    def __init__(self, settings: Settings):
        self.s = settings

    def _connect(self) -> imaplib.IMAP4_SSL:
        creds = get_secret(self.s.email_secret_name, self.s.bedrock_region)
        conn = imaplib.IMAP4_SSL(self.s.imap_host, self.s.imap_port)
        conn.login(creds["username"], creds["password"])
        return conn

    def fetch_since(self, since: datetime, owner_email: str) -> list[Message]:
        conn = self._connect()
        out: list[Message] = []
        try:
            conn.select(self.s.mailbox, readonly=True)  # readonly: never mutate source
            # IMAP SINCE granularity is a day; we over-fetch then filter precisely.
            date_str = since.strftime("%d-%b-%Y")
            typ, data = conn.search(None, "SINCE", date_str)
            if typ != "OK":
                return out
            uids = data[0].split()
            for uid in uids:
                # One malformed message must never abort the whole fetch — skip
                # it (with a log line) and keep going.
                try:
                    typ, raw = conn.fetch(uid, "(RFC822)")
                    if typ != "OK" or not raw or not raw[0]:
                        continue
                    parsed = email.message_from_bytes(raw[0][1])
                    received = _parse_date(parsed.get("Date"))
                    if received < since:
                        continue
                    out.append(self._to_message(uid.decode(), parsed, received, owner_email))
                except Exception:  # noqa: BLE001
                    log.warning("skipping unparsable message uid=%s", uid, exc_info=True)
        finally:
            try:
                conn.logout()
            except Exception:  # noqa: BLE001
                pass
        return out

    @staticmethod
    def _to_message(
        uid: str, parsed: EmailMessage, received: datetime, owner_email: str
    ) -> Message:
        sender_name, sender_email = _addr(parsed.get("From"))
        to_field = (parsed.get("To", "") + "," + parsed.get("Cc", "")).lower()
        # Message-ID/References give us a cheap thread key.
        refs = parsed.get("References") or parsed.get("In-Reply-To") or parsed.get("Message-ID", uid)
        thread_id = refs.split()[0].strip() if refs else uid
        return Message(
            id=parsed.get("Message-ID", uid).strip(),
            thread_id=thread_id.strip(),
            sender=sender_name,
            sender_email=sender_email,
            subject=_decode_header(parsed.get("Subject")) or "(no subject)",
            snippet=_plain_snippet(parsed),
            received_at=received,
            to_me=owner_email.lower() in to_field,
            from_me=sender_email == owner_email.lower(),
        )


# --------------------------------------------------------------------------- #
# Fake backend (tests / local runs)
# --------------------------------------------------------------------------- #
class FakeSource:
    def __init__(self, messages: Iterable[Message]):
        self._messages = list(messages)

    def fetch_since(self, since: datetime, owner_email: str) -> list[Message]:
        return [m for m in self._messages if m.received_at >= since]


def build_source(settings: Settings) -> EmailSource:
    if settings.email_source == "imap":
        return ImapSource(settings)
    if settings.email_source == "gmail":
        from .gmail_source import GmailSource  # optional dependency, imported lazily

        return GmailSource(settings)
    raise ValueError(
        f"unknown EMAIL_SOURCE={settings.email_source!r}; use 'imap' or 'gmail' "
        "(or build a FakeSource directly in tests)"
    )
