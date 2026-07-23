#!/usr/bin/env python3
"""Run the full pipeline locally with fake mail and a scripted model.

    python scripts/local_run.py            # prints the brief to the console
    python scripts/local_run.py --html out.html   # also writes the HTML brief

No AWS credentials, no network. This is the fastest way to eyeball prompt/brief
changes and is what CI exercises.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from inboxtriage import brief as brief_mod  # noqa: E402
from inboxtriage.config import Settings  # noqa: E402
from inboxtriage.email_source import FakeSource  # noqa: E402
from inboxtriage.handler import run_pipeline  # noqa: E402
from inboxtriage.llm_client import ScriptedClient  # noqa: E402
from inboxtriage.models import Message  # noqa: E402
from inboxtriage.sender import ConsoleSender  # noqa: E402
from inboxtriage.store import InMemoryStore  # noqa: E402

NOW = datetime(2026, 7, 22, 6, 0, tzinfo=timezone.utc)
OWNER = "me@example.com"


def _msg(hours_ago, sender, addr, subject, snippet, **kw) -> Message:
    return Message(
        id=f"<{subject[:10]}@x>",
        thread_id=kw.get("thread_id", f"t-{subject[:6]}"),
        sender=sender,
        sender_email=addr,
        subject=subject,
        snippet=snippet,
        received_at=NOW - timedelta(hours=hours_ago),
        to_me=kw.get("to_me", True),
        from_me=kw.get("from_me", False),
    )


def sample_messages() -> list[Message]:
    """The overnight batch — everything that landed inside the fetch window."""
    return [
        _msg(3, "Dana Lee", "dana@client.com", "Contract sign-off needed today",
             "Hi — can you confirm the revised SOW today so legal can countersign before EOD? Blocking us."),
        _msg(5, "Priya Raman", "priya@team.io", "Re: Q3 roadmap review",
             "Do you want the review Thursday or Friday? Need to book the room."),
        _msg(6, "AWS Billing", "no-reply@aws.amazon.com", "Your July invoice is ready",
             "Your invoice for July is now available in the console."),
        _msg(7, "TechCrunch", "newsletter@tc.com", "The 10 startups to watch",
             "This week in tech: a roundup of funding rounds and product launches."),
        _msg(8, "Sam Okoro", "sam@partner.co", "Quick question on the API limits",
             "What's the current rate limit on the batch endpoint? Planning our load test."),
    ]


def stale_seed() -> Message:
    """A thread the owner replied to 5 days ago and has heard nothing since.

    In production this tail would already be in DynamoDB from the run 5 days
    ago; here we seed it so a single local run shows the stale-nudge feature.
    """
    return _msg(24 * 5, "me", OWNER, "Re: Design partner intro",
                "Great chatting — I'll send the deck over shortly and follow up next week.",
                from_me=True, thread_id="t-design")


def scripted_responder(system: str, user: str) -> str:
    """A tiny heuristic 'model' so local runs look realistic without Bedrock."""
    u = user.lower()
    if "classify" in system.lower() or "triage classifier" in system.lower() or "buckets" in u:
        if "contract sign-off" in u:
            return json.dumps({"category": "Reply Today", "priority": 95, "reason": "EOD legal deadline"})
        if "roadmap review" in u:
            return json.dumps({"category": "Reply Today", "priority": 70, "reason": "scheduling decision needed"})
        if "api limits" in u:
            return json.dumps({"category": "Reply Today", "priority": 55, "reason": "partner blocked on answer"})
        if "invoice" in u:
            return json.dumps({"category": "FYI / Read", "priority": 0, "reason": "billing FYI"})
        if "startups to watch" in u:
            return json.dumps({"category": "Noise / Auto-archive candidate", "priority": 0, "reason": "newsletter"})
        return json.dumps({"category": "FYI / Read", "priority": 0, "reason": "default"})
    if "draft" in system.lower():
        if "contract sign-off" in u:
            return "Hi Dana — yes, confirming today. I'll send the signed SOW within the hour so legal can countersign before EOD. [flag any last redlines]"
        if "roadmap review" in u:
            return "Hi Priya — Friday works better for me. Go ahead and book the room; I'll bring the draft roadmap. [confirm time]"
        if "api limits" in u:
            return "Hi Sam — the batch endpoint is currently at [confirm rate] req/s. Happy to bump it for your load test if you send a window."
        return "Thanks for this — I'll take a look and get back to you shortly. [add specifics]"
    if "nudge" in system.lower() or "follow-up" in system.lower():
        return "Circling back on the design-partner intro — still keen to send that deck over, does next week work?"
    # summary opener
    return "You have three emails that need a reply today; the most pressing is Dana Lee's contract sign-off, due end of day. One thread with a design partner has gone quiet for five days and is worth a nudge."


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--html", metavar="PATH", help="also write the HTML brief here")
    args = ap.parse_args()

    settings = Settings(
        email_source="fake", brief_to=OWNER, brief_from=OWNER, stale_after_days=3, max_drafts=3
    )
    llm = ScriptedClient(scripted_responder)

    store = InMemoryStore()
    store.seed_thread(stale_seed())  # as if this thread was seen on an earlier run

    sender = ConsoleSender()
    result = run_pipeline(
        settings, llm=llm, source=FakeSource(sample_messages()),
        store=store, sender=sender, now=NOW,
    )
    print("\n--- run summary ---")
    print(json.dumps(result, indent=2))

    if args.html:
        # Re-run assembly to capture the HTML brief for preview. A fresh seeded
        # store keeps this identical to the console run above.
        from inboxtriage import classifier, drafter, stale
        from inboxtriage.models import Category

        msgs = sample_messages()
        triaged = classifier.classify_all(llm, msgs)
        reply = [t for t in triaged if t.category is Category.REPLY_TODAY]
        drafter.draft_top(llm, reply, 3)
        tails = [stale_seed()] + msgs
        st = stale.detect(tails, stale_after_days=3, now=NOW)
        stale.add_nudges(llm, st, {m.thread_id: m for m in msgs})
        b = brief_mod.build_brief(llm, triaged, st, generated_at=NOW, window_start=NOW - timedelta(hours=24))
        Path(args.html).write_text(brief_mod.render_html(b), encoding="utf-8")
        print(f"\nHTML brief written to {args.html}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
