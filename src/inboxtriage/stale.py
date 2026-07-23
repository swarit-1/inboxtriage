"""Stage 3: detect threads that have gone quiet and need a nudge.

A thread is "stale + owed by the owner" when the most recent message in it was
sent *by the owner* more than ``stale_after_days`` ago and nothing has come
back — i.e. the owner is waiting on a reply and it hasn't landed. We also flag
the mirror case (someone asked the owner and the owner never answered), because
both are "you probably meant to follow up on this."

This works off the same fetched window plus lightweight thread state persisted
in DynamoDB, so it costs no extra mailbox reads.
"""

from __future__ import annotations

from datetime import datetime, timezone

from . import prompts
from .llm_client import LLMClient
from .models import Message, StaleThread


def _last_by_thread(messages: list[Message]) -> dict[str, Message]:
    latest: dict[str, Message] = {}
    for m in messages:
        cur = latest.get(m.thread_id)
        if cur is None or m.received_at > cur.received_at:
            latest[m.thread_id] = m
    return latest


def detect(
    messages: list[Message],
    *,
    stale_after_days: int,
    now: datetime | None = None,
) -> list[StaleThread]:
    """Return threads whose last activity is older than the threshold and where
    a reply is plausibly owed.

    ``messages`` here should be the recent thread-tail view (the newest message
    per active thread), which the store layer supplies. We judge staleness on
    the newest message's age.
    """
    now = now or datetime.now(timezone.utc)
    out: list[StaleThread] = []
    for thread_id, last in _last_by_thread(messages).items():
        idle = (now - last.received_at).days
        if idle < stale_after_days:
            continue
        # If the owner sent the last message, they're waiting on the other side.
        # If someone else sent it and it was addressed to the owner, the owner
        # owes a reply. Either way it's a candidate for a nudge.
        owed = last.from_me or last.to_me
        if not owed:
            continue
        out.append(
            StaleThread(
                thread_id=thread_id,
                subject=last.subject,
                other_party=last.sender if not last.from_me else "them",
                last_activity=last.received_at,
                days_idle=idle,
            )
        )
    out.sort(key=lambda s: s.days_idle, reverse=True)
    return out


def add_nudges(llm: LLMClient, stale: list[StaleThread], last_by_thread: dict[str, Message]) -> None:
    """Populate each stale thread with a one-line suggested nudge (in place)."""
    system = "You write brief, friendly follow-up nudges. Output one line only."
    for s in stale:
        src = last_by_thread.get(s.thread_id)
        snippet = src.snippet[:600] if src else ""
        try:
            s.suggested_nudge = llm.complete(
                system,
                prompts.render(
                    "nudge",
                    subject=s.subject,
                    other_party=s.other_party,
                    days_idle=s.days_idle,
                    snippet=snippet,
                ),
                max_tokens=120,
            ).strip()
        except Exception:  # noqa: BLE001
            s.suggested_nudge = ""
