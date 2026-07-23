"""DynamoDB: dedup state, per-run checkpoint, thread tails, and run history.

Single-table design. Item shapes keyed by ``pk``/``sk``:

  * CHECKPOINT   pk="CHECKPOINT"  sk="last_run"    -> last successful window end
  * PROCESSED    pk="MSG"         sk=<message id>   -> dedup marker (+ TTL)
  * THREAD       pk="THREAD"      sk=<thread id>    -> newest activity per thread
  * RUN          pk="RUN"         sk=<iso ts>       -> run log for history view

Why THREAD items exist: a thread goes *stale* precisely because it has had no
recent activity, so staleness cannot be judged from the overnight fetch window
alone (everything there is new by definition). We persist the last-activity
tail of every thread we see; stale detection then reads those tails, including
threads that haven't been touched in days. TTL prunes long-dead threads so they
don't nag forever.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from .config import Settings
from .models import Brief, Message

log = logging.getLogger(__name__)

_CHECKPOINT_PK = "CHECKPOINT"
_CHECKPOINT_SK = "last_run"


def _newest_per_thread(messages: list[Message]) -> dict[str, Message]:
    latest: dict[str, Message] = {}
    for m in messages:
        cur = latest.get(m.thread_id)
        if cur is None or m.received_at > cur.received_at:
            latest[m.thread_id] = m
    return latest


class Store:
    def __init__(self, settings: Settings):
        import boto3

        self.s = settings
        self._table = boto3.resource("dynamodb", region_name=settings.bedrock_region).Table(
            settings.table_name
        )

    # --- checkpoint ------------------------------------------------------
    def get_last_run(self) -> datetime | None:
        resp = self._table.get_item(Key={"pk": _CHECKPOINT_PK, "sk": _CHECKPOINT_SK})
        item = resp.get("Item")
        return datetime.fromisoformat(item["window_end"]) if item else None

    def set_last_run(self, window_end: datetime) -> None:
        self._table.put_item(
            Item={"pk": _CHECKPOINT_PK, "sk": _CHECKPOINT_SK, "window_end": window_end.isoformat()}
        )

    # --- dedup -----------------------------------------------------------
    def filter_new(self, message_ids: list[str]) -> set[str]:
        """Return the subset of ids we have NOT processed before."""
        seen: set[str] = set()
        for mid in message_ids:
            if self._table.get_item(Key={"pk": "MSG", "sk": mid}).get("Item"):
                seen.add(mid)
        return {m for m in message_ids if m not in seen}

    def mark_processed(self, message_ids: list[str]) -> None:
        ttl = int((datetime.now(timezone.utc) + timedelta(days=self.s.processed_ttl_days)).timestamp())
        with self._table.batch_writer() as batch:
            for mid in message_ids:
                batch.put_item(Item={"pk": "MSG", "sk": mid, "ttl": ttl})

    # --- thread tails (for stale detection) ------------------------------
    def upsert_thread_tails(self, messages: list[Message]) -> None:
        """Record the newest activity per thread, keeping tails long enough to
        outlive the stale threshold so idle threads can still be flagged."""
        ttl = int(
            (datetime.now(timezone.utc) + timedelta(days=self.s.stale_after_days + 14)).timestamp()
        )
        for thread_id, m in _newest_per_thread(messages).items():
            existing = self._table.get_item(Key={"pk": "THREAD", "sk": thread_id}).get("Item")
            if existing and existing.get("last_activity", "") >= m.received_at.isoformat():
                continue  # we already have equal-or-newer activity for this thread
            self._table.put_item(
                Item={
                    "pk": "THREAD",
                    "sk": thread_id,
                    "subject": m.subject,
                    "sender": m.sender,
                    "last_activity": m.received_at.isoformat(),
                    "from_me": m.from_me,
                    "to_me": m.to_me,
                    "ttl": ttl,
                }
            )

    def load_thread_tails(self) -> list[Message]:
        from boto3.dynamodb.conditions import Key

        items = self._table.query(KeyConditionExpression=Key("pk").eq("THREAD")).get("Items", [])
        return [_tail_to_message(it) for it in items]

    # --- run log ---------------------------------------------------------
    def log_run(self, brief: Brief, *, delivered: bool, error: str | None = None) -> None:
        self._table.put_item(
            Item={
                "pk": "RUN",
                "sk": brief.generated_at.isoformat(),
                "window_start": brief.window_start.isoformat(),
                "reply_today": len(brief.reply_today),
                "fyi": len(brief.fyi),
                "noise": brief.noise_count,
                "stale": len(brief.stale),
                "drafts": sum(1 for t in brief.reply_today if t.draft),
                "delivered": delivered,
                "error": error or "",
            }
        )


def _tail_to_message(item: dict) -> Message:
    return Message(
        id=item["sk"],
        thread_id=item["sk"],
        sender=item.get("sender", ""),
        sender_email="",
        subject=item.get("subject", ""),
        snippet="",  # bodies are never persisted (less PII at rest)
        received_at=datetime.fromisoformat(item["last_activity"]),
        to_me=bool(item.get("to_me", True)),
        from_me=bool(item.get("from_me", False)),
    )


class InMemoryStore:
    """Full-featured fake used by local runs and tests.

    Behaves like ``Store`` but keeps everything in dicts, so a single local run
    can faithfully demonstrate cross-run behaviour (e.g. a thread seeded as
    active days ago now shows up as stale).
    """

    def __init__(self):
        self.last_run: datetime | None = None
        self.processed: set[str] = set()
        self.threads: dict[str, Message] = {}
        self.runs: list[dict] = []

    def seed_thread(self, message: Message) -> None:
        """Pre-populate a thread tail as if seen on an earlier run."""
        self.threads[message.thread_id] = message

    def get_last_run(self):
        return self.last_run

    def set_last_run(self, window_end):
        self.last_run = window_end

    def filter_new(self, message_ids):
        return {m for m in message_ids if m not in self.processed}

    def mark_processed(self, message_ids):
        self.processed.update(message_ids)

    def upsert_thread_tails(self, messages):
        for thread_id, m in _newest_per_thread(messages).items():
            cur = self.threads.get(thread_id)
            if cur is None or m.received_at > cur.received_at:
                self.threads[thread_id] = m

    def load_thread_tails(self):
        return list(self.threads.values())

    def log_run(self, brief, *, delivered, error=None):
        self.runs.append({"delivered": delivered, "error": error})


class NullStore:
    """Minimal no-op store: everything is 'new', nothing persists, no threads.

    Handy for tests that don't care about stale detection or dedup.
    """

    def get_last_run(self):
        return None

    def set_last_run(self, window_end):
        pass

    def filter_new(self, message_ids):
        return set(message_ids)

    def mark_processed(self, message_ids):
        pass

    def upsert_thread_tails(self, messages):
        pass

    def load_thread_tails(self):
        return []

    def log_run(self, brief, *, delivered, error=None):
        log.info(
            "run: reply=%d fyi=%d noise=%d stale=%d delivered=%s",
            len(brief.reply_today), len(brief.fyi), brief.noise_count, len(brief.stale), delivered,
        )
