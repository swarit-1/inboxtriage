"""Unit tests for the pure pipeline stages — no AWS, no network."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import pytest  # noqa: E402

from inboxtriage import brief as brief_mod  # noqa: E402
from inboxtriage import classifier, drafter, stale  # noqa: E402
from inboxtriage.config import Settings  # noqa: E402
from inboxtriage.email_source import FakeSource  # noqa: E402
from inboxtriage.handler import run_pipeline  # noqa: E402
from inboxtriage.llm_client import ScriptedClient, extract_json  # noqa: E402
from inboxtriage.models import Category, Message  # noqa: E402
from inboxtriage.sender import ConsoleSender  # noqa: E402
from inboxtriage.store import InMemoryStore, NullStore  # noqa: E402

NOW = datetime(2026, 7, 22, 6, 0, tzinfo=timezone.utc)


def _msg(mid, subject, snippet, hours_ago=2, **kw):
    return Message(
        id=mid,
        thread_id=kw.get("thread_id", mid),
        sender=kw.get("sender", "Someone"),
        sender_email=kw.get("sender_email", "someone@x.com"),
        subject=subject,
        snippet=snippet,
        received_at=NOW - timedelta(hours=hours_ago),
        to_me=kw.get("to_me", True),
        from_me=kw.get("from_me", False),
    )


# --------------------------------------------------------------------------- #
def test_category_coerce():
    assert Category.coerce("Reply Today") is Category.REPLY_TODAY
    assert Category.coerce("reply today please") is Category.REPLY_TODAY
    assert Category.coerce("FYI / Read") is Category.FYI
    assert Category.coerce("something to read") is Category.FYI
    assert Category.coerce("Noise / Auto-archive candidate") is Category.NOISE
    assert Category.coerce("garbage") is Category.NOISE


def test_extract_json_tolerates_fences_and_prose():
    assert extract_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert extract_json('Sure! Here you go: {"category": "FYI / Read"} done') == {
        "category": "FYI / Read"
    }
    assert extract_json('[{"x": 1}, {"y": 2}]') == [{"x": 1}, {"y": 2}]
    with pytest.raises(ValueError):
        extract_json("no json here")


def test_extract_json_ignores_braces_inside_strings():
    assert extract_json('{"reason": "use the } brace"}') == {"reason": "use the } brace"}
    assert extract_json('{"a": "esc \\" and }"}') == {"a": 'esc " and }'}


def test_classifier_defaults_to_fyi_on_bad_json():
    llm = ScriptedClient(lambda s, u: "the model rambled and returned no json")
    t = classifier.classify_one(llm, _msg("m1", "Hi", "hello"))
    assert t.category is Category.FYI  # graceful degradation, never dropped


def test_classifier_parses_reply_today_and_clamps_priority():
    llm = ScriptedClient(lambda s, u: json.dumps({"category": "Reply Today", "priority": 999, "reason": "x"}))
    t = classifier.classify_one(llm, _msg("m2", "Urgent", "please reply"))
    assert t.category is Category.REPLY_TODAY
    assert t.priority == 100  # clamped to 0..100


def test_classifier_keeps_category_when_priority_unparseable():
    llm = ScriptedClient(
        lambda s, u: json.dumps({"category": "Reply Today", "priority": "high", "reason": "x"})
    )
    t = classifier.classify_one(llm, _msg("m3", "Hi", "hello"))
    assert t.category is Category.REPLY_TODAY  # verdict kept, not demoted to FYI
    assert t.priority == 0  # bad priority falls back to 0


def test_imap_header_parsing_is_robust():
    """Malformed Date headers fall back instead of raising, and RFC 2047
    encoded subjects/senders are decoded for the brief."""
    from inboxtriage.email_source import _decode_header, _parse_date

    assert _parse_date("not a date").tzinfo is not None  # falls back to now()
    assert _decode_header("=?UTF-8?B?UsO8Y2tmcmFnZQ==?=") == "Rückfrage"
    assert _decode_header("plain subject") == "plain subject"


def test_imap_to_message_decodes_encoded_headers():
    import email as email_mod

    from inboxtriage.email_source import ImapSource, _parse_date

    raw = (
        b"From: =?UTF-8?B?SsO8cmdlbg==?= <j@x.de>\r\n"
        b"To: me@x.com\r\n"
        b"Subject: =?UTF-8?B?UsO8Y2tmcmFnZSB6dW0gVmVydHJhZw==?=\r\n"
        b"Date: Tue, 21 Jul 2026 22:00:00 +0000\r\n"
        b"Message-ID: <abc@x.de>\r\n\r\nHallo"
    )
    parsed = email_mod.message_from_bytes(raw)
    m = ImapSource._to_message("1", parsed, _parse_date(parsed.get("Date")), "me@x.com")
    assert m.subject == "Rückfrage zum Vertrag"
    assert m.sender == "Jürgen"
    assert m.to_me is True


def test_stale_detection_flags_owner_last_message():
    msgs = [
        _msg("s1", "Re: intro", "I'll follow up next week.", hours_ago=24 * 5,
             from_me=True, thread_id="t1"),
        _msg("s2", "Fresh thread", "just now", hours_ago=1, thread_id="t2"),
    ]
    result = stale.detect(msgs, stale_after_days=3, now=NOW)
    ids = {s.thread_id for s in result}
    assert "t1" in ids
    assert "t2" not in ids
    assert result[0].days_idle == 5


def test_drafter_only_drafts_top_n():
    llm = ScriptedClient(lambda s, u: "Sure, here's a draft.")
    from inboxtriage.models import Triaged

    # Build reply-today items directly with descending priorities.
    items = [Triaged(_msg(f"m{i}", f"s{i}", "body"), Category.REPLY_TODAY, priority=100 - i) for i in range(5)]
    drafter.draft_top(llm, items, max_drafts=3)
    drafted = [t for t in items if t.draft]
    assert len(drafted) == 3
    # The three drafted are the highest-priority ones.
    assert {t.priority for t in drafted} == {100, 99, 98}


def test_render_text_and_html_smoke():
    llm = ScriptedClient(lambda s, u: "Two-sentence opener.")
    from inboxtriage.models import Triaged

    triaged = [
        Triaged(_msg("a", "Contract", "sign please"), Category.REPLY_TODAY, priority=90, reason="deadline"),
        Triaged(_msg("b", "Invoice", "fyi"), Category.FYI),
        Triaged(_msg("c", "Newsletter", "spam"), Category.NOISE),
    ]
    b = brief_mod.build_brief(llm, triaged, [], generated_at=NOW, window_start=NOW - timedelta(hours=24))
    text = brief_mod.render_text(b)
    html = brief_mod.render_html(b)
    assert "REPLY TODAY (1)" in text
    assert "Contract" in html
    assert b.noise_count == 1
    assert "never sends" in html


def test_end_to_end_pipeline_delivers_and_logs():
    settings = Settings(email_source="fake", brief_to="me@x.com", brief_from="me@x.com", max_drafts=2)

    def responder(system, user):
        # Key off the message subject, which is unique per email — NOT a generic
        # word like "urgent" that also appears in the prompt instructions.
        if "triage classifier" in system.lower():
            if "urgent thing" in user.lower():
                return json.dumps({"category": "Reply Today", "priority": 80, "reason": "urgent"})
            return json.dumps({"category": "FYI / Read", "priority": 0, "reason": "fyi"})
        return "generated text"

    llm = ScriptedClient(responder)
    msgs = [
        _msg("m1", "Urgent thing", "please respond soon"),
        _msg("m2", "Newsletter", "read me"),
    ]
    result = run_pipeline(
        settings, llm=llm, source=FakeSource(msgs), store=NullStore(),
        sender=ConsoleSender(), now=NOW,
    )
    assert result["delivered"] is True
    assert result["processed"] == 2
    assert result["reply_today"] == 1
    assert result["error"] is None


def test_stale_thread_surfaces_from_persisted_state_not_current_window():
    """The core fix: a thread idle beyond the threshold is flagged even though
    nothing about it arrives in tonight's fetch window."""
    settings = Settings(
        email_source="fake", brief_to="me@x.com", brief_from="me@x.com", stale_after_days=3
    )
    llm = ScriptedClient(lambda s, u: json.dumps({"category": "FYI / Read", "priority": 0, "reason": "x"}))

    store = InMemoryStore()
    # A thread last active 6 days ago, owner sent the last message — seeded as if
    # from an earlier run. It is NOT in tonight's fetch.
    store.seed_thread(
        _msg("old", "Re: intro", "following up next week", hours_ago=24 * 6,
             from_me=True, thread_id="t-old")
    )
    fresh = [_msg("n1", "Fresh note", "hello", hours_ago=2, thread_id="t-fresh")]

    result = run_pipeline(
        settings, llm=llm, source=FakeSource(fresh), store=store,
        sender=ConsoleSender(), now=NOW,
    )
    assert result["processed"] == 1  # only the fresh message was triaged
    assert result["stale"] == 1  # but the 6-day-idle thread still surfaced


def test_dedup_skips_already_processed():
    class SeenStore(NullStore):
        def filter_new(self, message_ids):
            return set()  # pretend everything is already processed

    settings = Settings(email_source="fake", brief_to="me@x.com", brief_from="me@x.com")
    llm = ScriptedClient(lambda s, u: json.dumps({"category": "FYI / Read", "priority": 0, "reason": "x"}))
    result = run_pipeline(
        settings, llm=llm, source=FakeSource([_msg("m1", "s", "b")]),
        store=SeenStore(), sender=ConsoleSender(), now=NOW,
    )
    assert result["fetched"] == 1
    assert result["processed"] == 0  # deduped away
