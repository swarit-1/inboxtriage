"""Stage 4: draft suggested replies for the top-N reply-today items.

DRAFT ONLY. This module produces text that ends up *in the brief email* for the
human to approve, copy, or ignore. It has no capability to send anything — that
is a structural guarantee, not a config flag: there is simply no send path here.
"""

from __future__ import annotations

import logging

from . import prompts
from .llm_client import LLMClient
from .models import Triaged

log = logging.getLogger(__name__)


def draft_top(llm: LLMClient, reply_today: list[Triaged], max_drafts: int) -> None:
    """Attach a suggested draft to the highest-priority reply-today items.

    Mutates the Triaged objects in place. Sorted by priority descending so the
    drafting budget is spent on what matters most.
    """
    system = (
        "You draft email replies for a busy professional to review. "
        "You never send; you only suggest. Output the draft body only."
    )
    ranked = sorted(reply_today, key=lambda t: t.priority, reverse=True)
    for t in ranked[:max_drafts]:
        try:
            t.draft = llm.complete(
                system,
                prompts.render(
                    "draft",
                    sender=t.message.sender,
                    sender_email=t.message.sender_email,
                    subject=t.message.subject,
                    snippet=t.message.snippet[:1500],
                ),
                max_tokens=400,
            ).strip()
        except Exception:  # noqa: BLE001
            log.warning("draft failed for %s", t.id, exc_info=True)
            t.draft = None
