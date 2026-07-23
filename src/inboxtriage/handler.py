"""Lambda entry point — the agent orchestrator.

EventBridge Scheduler invokes ``handler`` on a cron. It runs the five-step
pipeline and returns a small JSON summary (handy in CloudWatch and for the
optional dashboard). It is written so that a failure in any single message
never aborts the whole run, and so that a crash mid-run does not lose mail (the
checkpoint only advances after a successful send).
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from . import brief as brief_mod
from . import classifier, drafter, stale
from .config import Settings, get_settings
from .email_source import build_source
from .llm_client import LLMClient, default_client
from .models import Message
from .sender import SesSender, subject_for
from .store import Store

log = logging.getLogger()
log.setLevel(logging.INFO)


def run_pipeline(
    settings: Settings,
    llm: LLMClient,
    source,
    store,
    sender,
    *,
    now: datetime | None = None,
) -> dict:
    """The pure orchestration, decoupled from AWS wiring so it can be run with
    fakes locally and in tests."""
    now = now or datetime.now(timezone.utc)

    # 1. Determine the window and FETCH ----------------------------------
    last_run = store.get_last_run()
    window_start = last_run or (now - timedelta(hours=settings.lookback_hours))
    owner = settings.brief_to or ""
    fetched: list[Message] = source.fetch_since(window_start, owner)

    # Dedup so re-runs / overlapping windows never double-count.
    new_ids = store.filter_new([m.id for m in fetched])
    messages = [m for m in fetched if m.id in new_ids]
    log.info("fetched=%d new=%d window_start=%s", len(fetched), len(messages), window_start.isoformat())

    # 2. CLASSIFY + score -------------------------------------------------
    triaged = classifier.classify_all(llm, messages)

    # 3. STALE-thread detection ------------------------------------------
    #    Record this window's activity, then judge staleness against the FULL
    #    set of persisted thread tails — not just tonight's mail. That's the
    #    only way an untouched-for-days thread can surface (nothing new about it
    #    arrives, by definition).
    store.upsert_thread_tails(messages)
    thread_tails = store.load_thread_tails()
    stale_threads = stale.detect(
        thread_tails,
        stale_after_days=settings.stale_after_days,
        now=now,
    )
    # Snippets for nudge drafting come from this window's messages when available.
    last_by_thread = {m.thread_id: m for m in messages}
    stale.add_nudges(llm, stale_threads, last_by_thread)

    # 4. DRAFT replies for the top-N reply-today items --------------------
    from .models import Category

    reply_today = [t for t in triaged if t.category is Category.REPLY_TODAY]
    drafter.draft_top(llm, reply_today, settings.max_drafts)

    # 5. ASSEMBLE + DELIVER ----------------------------------------------
    brief = brief_mod.build_brief(
        llm, triaged, stale_threads, generated_at=now, window_start=window_start
    )
    subject = subject_for(brief)
    html_body = brief_mod.render_html(brief)
    text_body = brief_mod.render_text(brief)

    delivered = False
    error = None
    try:
        sender.send(brief, subject, html_body, text_body)
        delivered = True
    except Exception as exc:  # noqa: BLE001
        error = str(exc)
        log.exception("failed to deliver brief")

    # Persist state only after a successful send so a failed run retries its
    # window next time instead of silently dropping mail.
    if delivered:
        store.mark_processed([m.id for m in messages])
        store.set_last_run(now)
    store.log_run(brief, delivered=delivered, error=error)

    return {
        "window_start": window_start.isoformat(),
        "generated_at": now.isoformat(),
        "fetched": len(fetched),
        "processed": len(messages),
        "reply_today": len(brief.reply_today),
        "fyi": len(brief.fyi),
        "noise": brief.noise_count,
        "stale": len(brief.stale),
        "drafts": sum(1 for t in brief.reply_today if t.draft),
        "delivered": delivered,
        "error": error,
    }


def handler(event, context):  # noqa: ARG001 — Lambda signature
    """AWS Lambda handler invoked by EventBridge Scheduler."""
    settings = get_settings()
    result = run_pipeline(
        settings,
        llm=default_client(),
        source=build_source(settings),
        store=Store(settings),
        sender=SesSender(settings),
    )
    log.info("run complete: %s", result)
    return {"statusCode": 200, "body": result}
