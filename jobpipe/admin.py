"""Messages for the owner: /stats text and short run reports (needs ADMIN_CHAT_ID)."""
from __future__ import annotations

import logging

from . import config, db

log = logging.getLogger("jobpipe.admin")


def stats_text() -> str:
    s = db.stats()
    return (
        "<b>📊 JobPipe stats</b>\n\n"
        f"👥 Users: <b>{s['users']}</b> ({s['active_users']} active, +{s['new_users_7d']} this week)\n"
        f"🔎 Listings scanned (7 days): <b>{s['scanned_7d']:,}</b>\n"
        f"🆕 New jobs found (7 days): {s['new_jobs_7d']:,}\n"
        f"🗂 Jobs in pool now: {s['jobs_in_pool']:,}\n"
        f"📨 Jobs sent: {s['sent_24h']} today · {s['sent_7d']} this week · {s['sent_total']:,} all time\n"
        f"👍 Good matches: {s['thumbs_up']} · 👎 Didn't fit: {s['thumbs_down']}"
    )


def digest_line(report: dict) -> str:
    """One readable line for a digest run report."""
    when = "Evening" if report.get("period") == "pm" else "Morning"
    if "skipped" in report:
        return ""
    n = report.get("notify", {}) or {}
    c = report.get("collect", {}) or {}
    line = (f"✅ {when} digest: sent {n.get('jobs_sent', 0)} jobs to {n.get('notified', 0)} "
            f"of {n.get('users', 0)} users")
    if c.get("new_jobs") is not None:
        line += f" · {c['new_jobs']} new jobs found"
    if n.get("ineligible"):
        line += f" · {n['ineligible']} skipped as not eligible"
    if n.get("blocked"):
        line += f" · {n['blocked']} blocked the bot"
    if n.get("errors") or "error" in c:
        line += " · ⚠️ some errors, check the logs"
    return line


def send(text: str) -> None:
    """Best effort: a report must never break a run."""
    if not (config.ADMIN_CHAT_ID and config.TELEGRAM_BOT_TOKEN and text):
        return
    try:
        from .telegram_api import Telegram
        Telegram().send(config.ADMIN_CHAT_ID, text)
    except Exception as exc:
        log.warning("admin message failed: %s", exc)


# ---------------------------------------------------------------- broadcast

BROADCAST_DRAFT = "broadcast:draft"
MAX_BROADCAST = 3500  # Telegram allows 4096; leave room


def is_admin(chat_id) -> bool:
    return bool(config.ADMIN_CHAT_ID) and str(chat_id) == str(config.ADMIN_CHAT_ID)


def save_draft(body: str) -> str:
    """Store the message waiting for confirmation. Returns its id (a new draft replaces the old one)."""
    import json
    import time
    draft_id = str(int(time.time() * 1000))
    db.kv_set(BROADCAST_DRAFT, json.dumps({"id": draft_id, "text": body}))
    return draft_id


def get_draft() -> dict | None:
    import json
    raw = db.kv_get(BROADCAST_DRAFT)
    return json.loads(raw) if raw else None


def send_broadcast(tg, draft_id: str) -> dict | None:
    """Send the confirmed draft to every active user, once. None if this draft was already
    sent or replaced (a double tap or a Telegram retry must never message people twice)."""
    import html
    import time
    from .telegram_api import BotBlocked, TelegramError
    draft = get_draft()
    if not draft or draft["id"] != draft_id or not db.kv_claim(f"broadcast:sent:{draft_id}"):
        return None
    db.kv_delete(BROADCAST_DRAFT)
    body = html.escape(draft["text"], quote=False)
    report = {"users": 0, "sent": 0, "blocked": 0, "errors": 0}
    for user in db.active_users():
        report["users"] += 1
        try:
            tg.send(user.chat_id, body)
            report["sent"] += 1
        except BotBlocked:
            db.update_user(user.chat_id, active=False)
            report["blocked"] += 1
        except TelegramError as exc:
            log.warning("broadcast to user ...%s failed: %s", str(user.chat_id)[-3:], exc)
            report["errors"] += 1
        time.sleep(0.05)  # stay well under Telegram's ~30 msg/sec
    return report
