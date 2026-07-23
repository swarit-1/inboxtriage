"""Stage 2: classify + score each message with the LLM.

One model call per message keeps each prompt small and the classification
reliable (batching many emails into one prompt was tried and produced sloppy,
drifting labels — see docs/article.md "Challenges"). Failures degrade
gracefully: a message the model can't classify is treated as FYI so it always
surfaces to the human rather than being silently dropped.
"""

from __future__ import annotations

import logging

from . import prompts
from .llm_client import LLMClient, extract_json
from .models import Category, Message, Triaged

log = logging.getLogger(__name__)


def classify_one(llm: LLMClient, msg: Message) -> Triaged:
    user = prompts.render(
        "classify",
        sender=msg.sender,
        sender_email=msg.sender_email,
        to_me=msg.to_me,
        subject=msg.subject,
        received_at=msg.received_at.isoformat(),
        snippet=msg.snippet[:1500],
    )
    system = "You are a precise, terse email-triage classifier. Output JSON only."
    try:
        raw = llm.complete(system, user, max_tokens=200)
        data = extract_json(raw)
        category = Category.coerce(str(data.get("category", "")))
        # A bad priority value must not demote an otherwise-valid category —
        # keep the verdict and fall back to priority 0.
        try:
            priority = int(data.get("priority", 0))
        except (TypeError, ValueError):
            priority = 0
        priority = max(0, min(100, priority)) if category is Category.REPLY_TODAY else 0
        reason = str(data.get("reason", ""))[:120]
    except Exception:  # noqa: BLE001 — never let one bad email kill the run
        log.warning("classification failed for %s; defaulting to FYI", msg.id, exc_info=True)
        return Triaged(message=msg, category=Category.FYI, priority=0, reason="unparseable — review")
    return Triaged(message=msg, category=category, priority=priority, reason=reason)


def classify_all(llm: LLMClient, messages: list[Message]) -> list[Triaged]:
    return [classify_one(llm, m) for m in messages]
