"""Plain dataclasses passed between pipeline stages.

Keeping these free of AWS/LLM dependencies makes every stage trivially unit
testable — you can build a ``Message`` by hand and run it through the
classifier without a network.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional


class Category(str, enum.Enum):
    REPLY_TODAY = "Reply Today"
    FYI = "FYI / Read"
    NOISE = "Noise / Auto-archive candidate"

    @classmethod
    def coerce(cls, value: str) -> "Category":
        """Best-effort parse of an LLM-produced label into a Category."""
        norm = (value or "").strip().lower()
        if norm.startswith("reply"):
            return cls.REPLY_TODAY
        if norm.startswith("fyi") or "read" in norm:
            return cls.FYI
        return cls.NOISE


@dataclass
class Message:
    """A single fetched email, normalised across source backends."""

    id: str  # stable per-message id (IMAP UID / Gmail message id)
    thread_id: str
    sender: str
    sender_email: str
    subject: str
    snippet: str  # first ~1500 chars of the body, plain text
    received_at: datetime
    to_me: bool = True  # was the mailbox owner a direct recipient?
    from_me: bool = False  # did the mailbox owner send this? (for stale detection)

    def age_days(self, now: Optional[datetime] = None) -> float:
        now = now or datetime.now(timezone.utc)
        return (now - self.received_at).total_seconds() / 86400.0


@dataclass
class Triaged:
    """A message after the LLM has judged it."""

    message: Message
    category: Category
    # 0-100 priority; only meaningful for REPLY_TODAY, else 0.
    priority: int = 0
    reason: str = ""  # one-line justification from the model
    draft: Optional[str] = None  # suggested reply, populated for top-N only

    @property
    def id(self) -> str:
        return self.message.id


@dataclass
class StaleThread:
    """A conversation the owner appears to owe a reply on."""

    thread_id: str
    subject: str
    other_party: str
    last_activity: datetime
    days_idle: int
    suggested_nudge: str = ""


@dataclass
class Brief:
    """The assembled morning brief, ready to render + send."""

    generated_at: datetime
    window_start: datetime
    summary: str = ""
    reply_today: list[Triaged] = field(default_factory=list)
    fyi: list[Triaged] = field(default_factory=list)
    noise_count: int = 0
    stale: list[StaleThread] = field(default_factory=list)

    @property
    def total_processed(self) -> int:
        return len(self.reply_today) + len(self.fyi) + self.noise_count
