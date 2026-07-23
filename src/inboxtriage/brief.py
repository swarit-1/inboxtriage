"""Stage 5: assemble the morning brief and render it to HTML + text.

Rendering is pure (no AWS, no LLM except the opener summary which is passed in)
so the exact email can be snapshotted in a test and previewed locally.
"""

from __future__ import annotations

import html
from datetime import datetime

from . import prompts
from .llm_client import LLMClient
from .models import Brief, Category, StaleThread, Triaged


def build_brief(
    llm: LLMClient,
    triaged: list[Triaged],
    stale: list[StaleThread],
    *,
    generated_at: datetime,
    window_start: datetime,
) -> Brief:
    reply = sorted(
        [t for t in triaged if t.category is Category.REPLY_TODAY],
        key=lambda t: t.priority,
        reverse=True,
    )
    fyi = [t for t in triaged if t.category is Category.FYI]
    noise = sum(1 for t in triaged if t.category is Category.NOISE)

    brief = Brief(
        generated_at=generated_at,
        window_start=window_start,
        reply_today=reply,
        fyi=fyi,
        noise_count=noise,
        stale=stale,
    )
    brief.summary = _summary(llm, brief)
    return brief


def _summary(llm: LLMClient, brief: Brief) -> str:
    top_items = "\n".join(
        f"- [{t.priority}] {t.message.sender}: {t.message.subject}" for t in brief.reply_today[:5]
    ) or "- (none)"
    stale_items = "\n".join(
        f"- {s.subject} ({s.days_idle}d idle)" for s in brief.stale[:5]
    ) or "- (none)"
    try:
        return llm.complete(
            "You write a calm two-sentence morning-brief opener. Plain text only.",
            prompts.render(
                "summary",
                reply_count=len(brief.reply_today),
                fyi_count=len(brief.fyi),
                noise_count=brief.noise_count,
                stale_count=len(brief.stale),
                top_items=top_items,
                stale_items=stale_items,
            ),
            max_tokens=160,
        ).strip()
    except Exception:  # noqa: BLE001 — fall back to a deterministic opener
        n = len(brief.reply_today)
        return (
            f"You have {n} email{'s' if n != 1 else ''} that likely need a reply today, "
            f"plus {len(brief.fyi)} to skim and {brief.noise_count} you can ignore."
        )


# --------------------------------------------------------------------------- #
# Rendering
# --------------------------------------------------------------------------- #
def render_text(brief: Brief) -> str:
    L: list[str] = []
    L.append("INBOXTRIAGE — MORNING BRIEF")
    L.append(brief.generated_at.strftime("%A, %d %B %Y · %H:%M UTC"))
    L.append("")
    L.append(brief.summary)
    L.append("")
    L.append(f"REPLY TODAY ({len(brief.reply_today)})")
    L.append("-" * 32)
    for i, t in enumerate(brief.reply_today, 1):
        L.append(f"{i}. [{t.priority:>3}] {t.message.sender} — {t.message.subject}")
        if t.reason:
            L.append(f"      why: {t.reason}")
        if t.draft:
            L.append("      suggested draft:")
            for line in t.draft.splitlines():
                L.append(f"      | {line}")
        L.append("")
    if brief.stale:
        L.append(f"STALE — NEEDS A NUDGE ({len(brief.stale)})")
        L.append("-" * 32)
        for s in brief.stale:
            L.append(f"• {s.subject} — {s.days_idle}d quiet ({s.other_party})")
            if s.suggested_nudge:
                L.append(f"    nudge: {s.suggested_nudge}")
        L.append("")
    L.append(f"FYI / READ ({len(brief.fyi)})")
    L.append("-" * 32)
    for t in brief.fyi:
        L.append(f"• {t.message.sender} — {t.message.subject}")
    L.append("")
    L.append(f"Noise auto-classified and skipped: {brief.noise_count}")
    L.append("")
    L.append("Drafts are suggestions only — nothing was sent. — InboxTriage")
    return "\n".join(L)


def _esc(s: str) -> str:
    return html.escape(s or "", quote=True)


def render_html(brief: Brief) -> str:
    def draft_block(t: Triaged) -> str:
        if not t.draft:
            return ""
        return (
            '<div style="margin-top:8px;padding:10px 12px;background:#f4f6f8;'
            'border-left:3px solid #6b8cae;border-radius:4px;white-space:pre-wrap;'
            'font-size:13px;color:#333;">'
            f"<strong style='color:#6b8cae;'>Suggested draft</strong><br>{_esc(t.draft)}</div>"
        )

    reply_rows = "".join(
        f"""
        <tr><td style="padding:12px 0;border-bottom:1px solid #eee;">
          <div>
            <span style="display:inline-block;min-width:34px;font-weight:700;color:#c0392b;">{t.priority}</span>
            <strong>{_esc(t.message.sender)}</strong>
            <span style="color:#888;">&nbsp;·&nbsp;{_esc(t.message.subject)}</span>
          </div>
          <div style="color:#999;font-size:12px;margin-left:34px;">{_esc(t.reason)}</div>
          {draft_block(t)}
        </td></tr>"""
        for t in brief.reply_today
    ) or '<tr><td style="padding:12px 0;color:#888;">Nothing needs a reply today. 🎉</td></tr>'

    stale_rows = "".join(
        f"""
        <tr><td style="padding:8px 0;border-bottom:1px solid #eee;">
          <strong>{_esc(s.subject)}</strong>
          <span style="color:#999;">— {s.days_idle}d quiet · {_esc(s.other_party)}</span>
          {f'<div style="color:#6b8cae;font-size:13px;margin-top:4px;">↪ {_esc(s.suggested_nudge)}</div>' if s.suggested_nudge else ''}
        </td></tr>"""
        for s in brief.stale
    )
    stale_section = (
        f"""
      <h2 style="font-size:14px;text-transform:uppercase;letter-spacing:.05em;color:#555;margin:28px 0 6px;">
        Stale — needs a nudge ({len(brief.stale)})</h2>
      <table width="100%" cellpadding="0" cellspacing="0">{stale_rows}</table>"""
        if brief.stale
        else ""
    )

    fyi_rows = "".join(
        f'<li style="margin:4px 0;color:#444;"><strong>{_esc(t.message.sender)}</strong>'
        f' — {_esc(t.message.subject)}</li>'
        for t in brief.fyi
    ) or '<li style="color:#888;">Nothing to skim.</li>'

    return f"""<!doctype html>
<html><body style="margin:0;padding:0;background:#eceff1;font-family:-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;">
  <div style="max-width:640px;margin:0 auto;padding:24px;">
    <div style="background:#fff;border-radius:10px;padding:28px 32px;box-shadow:0 1px 4px rgba(0,0,0,.08);">
      <div style="border-bottom:2px solid #6b8cae;padding-bottom:12px;margin-bottom:18px;">
        <div style="font-size:20px;font-weight:800;color:#2c3e50;">☕ InboxTriage — Morning Brief</div>
        <div style="color:#999;font-size:12px;">{brief.generated_at.strftime('%A, %d %B %Y · %H:%M UTC')}</div>
      </div>
      <p style="font-size:15px;line-height:1.5;color:#333;">{_esc(brief.summary)}</p>

      <h2 style="font-size:14px;text-transform:uppercase;letter-spacing:.05em;color:#555;margin:24px 0 4px;">
        Reply today ({len(brief.reply_today)})</h2>
      <table width="100%" cellpadding="0" cellspacing="0">{reply_rows}</table>
      {stale_section}

      <h2 style="font-size:14px;text-transform:uppercase;letter-spacing:.05em;color:#555;margin:28px 0 6px;">
        FYI / read ({len(brief.fyi)})</h2>
      <ul style="padding-left:18px;margin:0;font-size:14px;">{fyi_rows}</ul>

      <p style="color:#999;font-size:12px;margin-top:24px;">
        {brief.noise_count} message(s) auto-classified as noise and skipped.<br>
        Drafts are <strong>suggestions only</strong> — InboxTriage never sends or deletes anything.
      </p>
    </div>
    <div style="text-align:center;color:#aab;font-size:11px;margin-top:14px;">
      Generated autonomously by InboxTriage · triggered by EventBridge Scheduler
    </div>
  </div>
</body></html>"""
