"""Stage 6: deliver the brief via Amazon SES.

This is the ONLY outbound-email path in the whole system, and it sends exactly
one thing: the morning brief, to the mailbox owner. It never replies to or
touches the source mail — that stays with the human, by design.
"""

from __future__ import annotations

import logging

from .config import Settings
from .models import Brief

log = logging.getLogger(__name__)


class SesSender:
    def __init__(self, settings: Settings):
        import boto3

        self.s = settings
        self._client = boto3.client("ses", region_name=settings.ses_region)

    def send(self, brief: Brief, subject: str, html_body: str, text_body: str) -> str:
        resp = self._client.send_email(
            Source=self.s.brief_from,
            Destination={"ToAddresses": [self.s.brief_to]},
            Message={
                "Subject": {"Data": subject, "Charset": "UTF-8"},
                "Body": {
                    "Html": {"Data": html_body, "Charset": "UTF-8"},
                    "Text": {"Data": text_body, "Charset": "UTF-8"},
                },
            },
        )
        msg_id = resp["MessageId"]
        log.info("brief delivered via SES, MessageId=%s", msg_id)
        return msg_id


class ConsoleSender:
    """Prints the brief instead of sending — used by local runs."""

    def send(self, brief: Brief, subject: str, html_body: str, text_body: str) -> str:
        print("=" * 64)
        print(f"SUBJECT: {subject}")
        print("=" * 64)
        print(text_body)
        return "console"


def subject_for(brief: Brief) -> str:
    n = len(brief.reply_today)
    stale = f" · {len(brief.stale)} stale" if brief.stale else ""
    return f"☕ Morning Brief — {n} to reply{stale} · {brief.generated_at.strftime('%a %d %b')}"
