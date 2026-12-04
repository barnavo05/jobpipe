"""Telegram bot: signup flow, settings, feedback. Pure update handler + polling runner.

handle_update() is used by both:
  * polling (python -m jobpipe bot --once) on GitHub Actions or your laptop
  * the optional instant webhook (app.py on Vercel)
"""
from __future__ import annotations

import html
import json
import logging
import re
import time

from . import config, db
from .eligibility import BATCH_CHOICES, CGPA_CHOICES, DEGREES, cgpa_label, degree_label
from .models import User
from .normalize import CITIES
from .roles import EXPERIENCE_BUCKETS, ROLES
from .telegram_api import BotBlocked, Telegram, TelegramError

log = logging.getLogger("jobpipe.bot")

LOCATION_CHOICES = ["bengaluru", "hyderabad", "pune", "mumbai", "delhi_ncr", "chennai",
                    "kolkata", "ahmedabad", "india", "remote"]
LOCATION_LABELS = {k: CITIES[k][0] for k in CITIES} | {"india": "Anywhere in India", "remote": "Remote"}

HELP = (
    "Here's what I can do:\n\n"
    "/jobs  get your best new matches right now\n"
    "/me  see your current alert settings\n"
    "/settings  change role, experience or cities\n"
    "/eligibility  set batch, degree, CGPA to hide jobs you can't apply for\n"
    "/exclude intern, sales  hide titles with these words\n"
    "/unhide  show companies you hid again\n"
    "/pause  stop alerts for a while\n"
    "/resume  turn alerts back on\n"
    "/stop  delete all your data\n"
    "/privacy  what I store about you\n\n"
    "Alerts land twice a day, around 8 AM and 6 PM.\n\n"
    "<b>Buttons under each alert</b>\n"
    "👍 Good matches: tells me matching is on track\n"
    "👎 A job doesn't fit: pick the job, then why (wrong role, wrong level, wrong city, can't apply), "
    "or hide that company for good"
)

PRIVACY = (
    "<b>What JobPipe stores</b>\n\n"
    "• Your Telegram chat id and first name, so I can message you\n"
    "• The role, experience and cities you picked\n"
    "• Your graduation year, degree and CGPA range, only if you chose to share them\n"
    "• Which jobs I sent you, your 👍/👎 feedback and companies you hid\n\n"
    "<b>What it never sees</b>\n"
    "Your phone number, username, contacts or other chats. Telegram doesn't share those with bots.\n\n"
    "Nothing is sold or shared. Send /stop and everything about you is deleted instantly.\n"
    "The code is open source on GitHub, so anyone can check this."
)


# ---------------------------------------------------------------- keyboards

def role_keyboard() -> list:
    buttons = [{"text": label, "callback_data": f"role:{key}"} for key, (label, _, _) in ROLES.items()]
    rows = [buttons[i:i + 2] for i in range(0, len(buttons), 2)]
    rows.append([{"text": "✍️ Type my own role", "callback_data": "role:custom"}])
    return rows


def exp_keyboard() -> list:
    return [[{"text": label, "callback_data": f"exp:{key}"}] for key, (label, _, _) in EXPERIENCE_BUCKETS.items()]


def loc_keyboard(selected: list[str]) -> list:
    buttons = [{"text": ("✅ " if k in selected else "") + LOCATION_LABELS[k], "callback_data": f"loc:{k}"}
               for k in LOCATION_CHOICES]
    rows = [buttons[i:i + 2] for i in range(0, len(buttons), 2)]
    rows.append([{"text": "Done ➡️", "callback_data": "loc:done"}])
    return rows


def batch_keyboard(flow: str) -> list:
    """flow "s" = signup (goes on to cities), "e" = /eligibility (goes on to degree)."""
    years = [{"text": str(y), "callback_data": f"bat:{flow}:{y}"} for y in BATCH_CHOICES]
    rows = [years[i:i + 4] for i in range(0, len(years), 4)]
    rows.append([{"text": "Skip", "callback_data": f"bat:{flow}:skip"}])
    return rows


def degree_keyboard() -> list:
    buttons = [{"text": label, "callback_data": f"deg:{key}"} for key, (label, _) in DEGREES.items()]
    rows = [buttons[i:i + 2] for i in range(0, len(buttons), 2)]
    rows.append([{"text": "Skip", "callback_data": "deg:skip"}])
    return rows


def cgpa_keyboard() -> list:
    buttons = [{"text": label, "callback_data": f"cg:{key}"} for key, (label, _) in CGPA_CHOICES.items()]
    return [buttons[:3], buttons[3:], [{"text": "Skip", "callback_data": "cg:skip"}]]


# ---------------------------------------------------------------- text helpers

def describe_eligibility(user: User) -> str | None:
    bits = []
    if user.batch:
        bits.append(f"{user.batch} batch")
    if degree_label(user.degree) and user.degree != "other":
        bits.append(degree_label(user.degree))
    if user.cgpa is not None:
        bits.append(f"CGPA {cgpa_label(user.cgpa)}")
    return ", ".join(bits) or None


def describe(user: User) -> str:
    exp = "any"
    for label, lo, hi in EXPERIENCE_BUCKETS.values():
        if (lo, hi) == (user.exp_min, user.exp_max):
            exp = label
    locs = ", ".join(LOCATION_LABELS.get(l, l) for l in user.locations) or "not set"
    lines = [
        f"<b>Role:</b> {html.escape(user.role_label or 'not set')}",
        f"<b>Experience:</b> {exp}",
        f"<b>Where:</b> {html.escape(locs)}",
    ]
    elig = describe_eligibility(user)
    if elig:
        lines.append(f"<b>Eligibility:</b> {html.escape(elig)} (/eligibility)")
    if user.exclude:
        lines.append(f"<b>Hiding titles with:</b> {html.escape(', '.join(user.exclude))}")
    hidden = db.hidden_companies(user.chat_id)
    if hidden:
        lines.append(f"<b>Hidden companies:</b> {html.escape(', '.join(hidden[-10:]))} (/unhide)")
    lines.append(f"<b>Alerts:</b> {'on ✅' if user.active else 'paused ⏸'}")
    return "\n".join(lines)


def profile_complete(user: User) -> bool:
    return bool((user.role_key or user.keywords) and user.exp_min is not None and user.locations)


# ---------------------------------------------------------------- flow

def ask_role(tg: Telegram, user: User, first_time: bool) -> None:
    name = html.escape(user.name or "there")
    intro = (f"Hey {name} 👋\n\nI scan company career pages and job portals every day and ping you "
             "only when something fits. Takes 20 seconds to set up.\n\n" if first_time else "")
    db.update_user(user.chat_id, state="awaiting_role")
    tg.send(user.chat_id, intro + "<b>What role are you looking for?</b>", role_keyboard())


def ask_exp(tg: Telegram, chat_id: str, label: str) -> None:
    db.update_user(chat_id, state="awaiting_exp")
    tg.send(chat_id, f"Nice, <b>{html.escape(label)}</b>.\n\nHow much experience do you have?", exp_keyboard())


def ask_loc(tg: Telegram, chat_id: str) -> None:
    db.update_user(chat_id, state="awaiting_loc", locations=[])
    tg.send(chat_id, "Where do you want to work? Pick as many as you like, then hit Done.", loc_keyboard([]))


FRESHER_BUCKETS = {"exp_0", "exp_1"}  # who gets asked about batch / degree / CGPA


def asks_eligibility(user: User) -> bool:
    return any((lo, hi) == (user.exp_min, user.exp_max)
               for key, (_, lo, hi) in EXPERIENCE_BUCKETS.items() if key in FRESHER_BUCKETS)


def ask_batch(tg: Telegram, chat_id: str, flow: str) -> None:
    tg.send(chat_id, "<b>When did you graduate, or when will you?</b>\n\n"
                     "Many fresher jobs say \"2025 / 2026 batch only\". I'll skip the ones your batch can't apply for.",
            batch_keyboard(flow))


def ask_degree(tg: Telegram, chat_id: str) -> None:
    tg.send(chat_id, "<b>Which degree?</b> I'll skip jobs that are only for other degrees.", degree_keyboard())


def ask_cgpa(tg: Telegram, chat_id: str) -> None:
    tg.send(chat_id, "<b>Your CGPA?</b> I'll skip jobs that ask for more. Only the range is stored.", cgpa_keyboard())


def eligibility_done(tg: Telegram, chat_id: str) -> None:
    user = db.get_user(chat_id)
    elig = describe_eligibility(user) if user else None
    tg.send(chat_id, (f"Saved 🎓 <b>{html.escape(elig)}</b>\n\nI'll skip jobs whose posting clearly rules you out. "
                      "Anything unclear still reaches you. Change it anytime with /eligibility, "
                      "or remove it with /eligibility clear.") if elig else
            "Okay, nothing saved. You'll see every match. Set it later with /eligibility.")


def finish(tg: Telegram, user: User) -> None:
    user = db.update_user(user.chat_id, state="ready", active=True)
    tg.send(user.chat_id, "You're all set 🎉\n\n" + describe(user) +
            "\n\nNew matches come every morning (~8 AM) and evening (~6 PM). Send /jobs anytime for more.\n" +
            ("Add your degree and CGPA with /eligibility to skip jobs you can't apply for.\n"
             if asks_eligibility(user) and not (user.degree or user.cgpa is not None) else "") +
            "/help shows everything else.")
    send_jobs_now(tg, user, first_time=True)  # don't make anyone wait till tomorrow


JOBS_PER_REQUEST = 5


def send_jobs_now(tg: Telegram, user: User, first_time: bool = False) -> None:
    """On-demand matches from jobs already collected (no scraping per request: fast, never blocked)."""
    from .match import matches_for  # local import keeps bot importable without heavy deps
    from .notify import build_digest, send_digest
    if not profile_complete(user):
        tg.send(user.chat_id, "Let's set you up first. Send /start.")
        return
    picked = matches_for(user, db.recent_jobs(), db.sent_uids(user.chat_id), JOBS_PER_REQUEST,
                         db.disliked_companies(user.chat_id))
    if not picked and first_time:
        tg.send(user.chat_id, "I'm searching LinkedIn, Naukri and Indeed for your role and cities now 🔎\n\n"
                              "Your first matches will arrive with the next digest (around 8 AM or 6 PM). "
                              "You can also try /jobs later today.")
        return
    if not picked:
        tg.send(user.chat_id, "You've seen every match I have right now 🙌\n\n"
                              "New jobs come with the next digest (around 8 AM or 6 PM), "
                              "or widen your search with /settings.")
        return
    text, keyboard = build_digest(user, picked)
    text = text.replace("for you today", "to start with" if first_time else "for you right now", 1)
    send_digest(tg, user, text, keyboard, picked[:text.count("<a href=")])


def handle_message(tg: Telegram, msg: dict) -> None:
    chat = msg.get("chat") or {}
    if chat.get("type") != "private":
        return  # only 1:1 chats
    chat_id = str(chat["id"])
    text = (msg.get("text") or "").strip()
    name = (msg.get("from") or {}).get("first_name", "")
    user = db.get_user(chat_id)
    is_new = user is None
    user = user or db.ensure_user(chat_id, name)
    cmd = text.split()[0].split("@")[0].lower() if text.startswith("/") else ""
    arg = text[len(text.split()[0]):].strip() if cmd else ""

    if cmd == "/start":
        if profile_complete(user) and not is_new:
            tg.send(chat_id, "Welcome back! Here's your setup:\n\n" + describe(user) + "\n\nUse /settings to change it.")
        else:
            ask_role(tg, user, first_time=True)
    elif cmd == "/settings":
        ask_role(tg, user, first_time=False)
    elif cmd == "/eligibility":
        if arg.lower() == "clear":
            db.update_user(chat_id, batch=None, degree=None, cgpa=None)
            tg.send(chat_id, "Cleared. You'll see every match, whatever batch, degree or CGPA it asks for.")
        else:
            current = describe_eligibility(user)
            if current:
                tg.send(chat_id, f"Right now: <b>{html.escape(current)}</b>. Let's update it.")
            ask_batch(tg, chat_id, "e")
    elif cmd == "/me":
        tg.send(chat_id, describe(user) if profile_complete(user) else "No setup yet. Send /start.")
    elif cmd == "/pause":
        db.update_user(chat_id, active=False)
        tg.send(chat_id, "Paused ⏸ No alerts until you send /resume.")
    elif cmd == "/resume":
        if profile_complete(user):
            db.update_user(chat_id, active=True)
            tg.send(chat_id, "Back on ✅ You'll get the next digest (around 8 AM or 6 PM).")
        else:
            ask_role(tg, user, first_time=False)
    elif cmd == "/stop":
        db.delete_user(chat_id)
        tg.send(chat_id, "Done. All your data is deleted. Send /start anytime to come back 👋")
    elif cmd == "/exclude":
        if not arg:
            current = ", ".join(user.exclude) or "nothing"
            tg.send(chat_id, f"Currently hiding: {html.escape(current)}\n\nExample: /exclude intern, sales, java\n"
                             "Clear it with /exclude clear")
        elif arg.lower() == "clear":
            db.update_user(chat_id, exclude=[])
            tg.send(chat_id, "Cleared. Showing everything again.")
        else:
            words = [w.strip() for w in re.split(r"[,\n]", arg) if w.strip()][:15]
            db.update_user(chat_id, exclude=words)
            tg.send(chat_id, f"Got it, I'll hide titles with: {html.escape(', '.join(words))}")
    elif cmd == "/unhide":
        hidden = db.hidden_companies(chat_id)
        if not arg:
            tg.send(chat_id, ("Hidden companies: " + html.escape(", ".join(hidden)) +
                              "\n\nShow one again with /unhide <i>company name</i>, or all with /unhide all")
                    if hidden else "You haven't hidden any companies.")
        elif arg.lower() == "all":
            for name in hidden:
                db.unhide_company(chat_id, name)
            tg.send(chat_id, "Done. Every company can show up again.")
        else:
            db.unhide_company(chat_id, arg)
            tg.send(chat_id, f"Done. {html.escape(arg)} jobs can show up again.")
    elif cmd == "/jobs":
        send_jobs_now(tg, user)
    elif cmd == "/help":
        tg.send(chat_id, HELP)
    elif cmd == "/privacy":
        tg.send(chat_id, PRIVACY)
    elif cmd == "/stats" and config.ADMIN_CHAT_ID and chat_id == str(config.ADMIN_CHAT_ID):
        from .admin import stats_text
        tg.send(chat_id, stats_text())
    elif cmd == "/broadcast" and config.ADMIN_CHAT_ID and chat_id == str(config.ADMIN_CHAT_ID):
        start_broadcast(tg, chat_id, arg)
    elif user.state == "awaiting_custom_role" and text and not cmd:
        label = text[:60]
        keywords = [p.strip() for p in label.split(",") if p.strip()][:3]
        db.update_user(chat_id, role_key=None, role_label=label, keywords=keywords)
        ask_exp(tg, chat_id, label)
    elif is_new or user.state == "new":
        ask_role(tg, user, first_time=True)
    else:
        tg.send(chat_id, "I didn't catch that. Tap a button above, or send /help.")


def start_broadcast(tg: Telegram, chat_id: str, body: str) -> None:
    """Owner only. Shows exactly what users will get, and sends nothing until confirmed."""
    from .admin import MAX_BROADCAST, save_draft
    if not body:
        tg.send(chat_id, "Usage: /broadcast followed by the message, on the same or next lines.\n\n"
                         "I'll show a preview and ask before sending it to anyone.")
        return
    if len(body) > MAX_BROADCAST:
        tg.send(chat_id, f"Too long: {len(body)} characters. Keep it under {MAX_BROADCAST}.")
        return
    draft_id = save_draft(body)
    _, active = db.count_users()
    tg.send(chat_id, html.escape(body, quote=False))  # the preview, exactly as users will see it
    tg.send(chat_id, f"☝️ That's the preview. Send it to <b>{active} active users</b>? Paused users won't get it.",
            [[{"text": f"✅ Send to {active} users", "callback_data": f"bc:send:{draft_id}"},
              {"text": "Cancel", "callback_data": f"bc:cancel:{draft_id}"}]])


def handle_broadcast_button(tg: Telegram, chat_id: str, message_id, value: str) -> str:
    from .admin import BROADCAST_DRAFT, get_draft, is_admin, send_broadcast
    if not is_admin(chat_id):
        return ""
    action, _, draft_id = value.partition(":")
    if message_id:
        tg.edit_keyboard(chat_id, message_id, None)  # one tap only
    if action == "cancel":
        draft = get_draft()
        if draft and draft["id"] == draft_id:
            db.kv_delete(BROADCAST_DRAFT)
        return "Cancelled. Nothing was sent."
    if action == "send":
        report = send_broadcast(tg, draft_id)
        if report is None:
            return "Already sent or replaced by a newer draft. Nothing sent again."
        tg.send(chat_id, f"📣 Broadcast done: sent to {report['sent']} of {report['users']} active users" +
                (f" · {report['blocked']} had blocked the bot" if report["blocked"] else "") +
                (f" · ⚠️ {report['errors']} failed, check the logs" if report["errors"] else ""))
        return "Sent 📣"
    return ""


def handle_callback(tg: Telegram, cb: dict) -> None:
    msg = cb.get("message") or {}
    chat_id = str((msg.get("chat") or {}).get("id") or (cb.get("from") or {}).get("id"))
    message_id = msg.get("message_id")
    data = cb.get("data") or ""
    kind, _, value = data.partition(":")
    user = db.get_user(chat_id) or db.ensure_user(chat_id, (cb.get("from") or {}).get("first_name", ""))
    toast = ""

    if kind == "role":
        if value == "custom":
            db.update_user(chat_id, state="awaiting_custom_role")
            tg.send(chat_id, "Type the role you want, like <i>Prompt Engineer</i> or <i>SAP FICO</i>.\n"
                             "You can add up to 3, comma separated.")
        elif value in ROLES:
            label = ROLES[value][0]
            db.update_user(chat_id, role_key=value, role_label=label, keywords=[])
            ask_exp(tg, chat_id, label)
        if message_id:
            tg.edit_keyboard(chat_id, message_id, None)
    elif kind == "exp" and value in EXPERIENCE_BUCKETS:
        _, lo, hi = EXPERIENCE_BUCKETS[value]
        db.update_user(chat_id, exp_min=lo, exp_max=hi)
        if message_id:
            tg.edit_keyboard(chat_id, message_id, None)
        if value in FRESHER_BUCKETS:
            db.update_user(chat_id, state="awaiting_batch")
            ask_batch(tg, chat_id, "s")
        else:
            ask_loc(tg, chat_id)
    elif kind == "bat":
        flow, _, year = value.partition(":")
        if year == "skip" or (year.isdigit() and int(year) in BATCH_CHOICES):
            if year != "skip":
                db.update_user(chat_id, batch=int(year))
                toast = f"{year} batch 👍"
            if message_id:
                tg.edit_keyboard(chat_id, message_id, None)
            if flow == "e":
                ask_degree(tg, chat_id)
            else:
                ask_loc(tg, chat_id)
    elif kind == "deg" and (value == "skip" or value in DEGREES):
        if value != "skip":
            db.update_user(chat_id, degree=value)
        if message_id:
            tg.edit_keyboard(chat_id, message_id, None)
        ask_cgpa(tg, chat_id)
    elif kind == "cg" and (value == "skip" or value in CGPA_CHOICES):
        if value != "skip":
            db.update_user(chat_id, cgpa=CGPA_CHOICES[value][1])
        if message_id:
            tg.edit_keyboard(chat_id, message_id, None)
        eligibility_done(tg, chat_id)
    elif kind == "loc":
        if value == "done":
            if not user.locations:
                toast = "Pick at least one 🙂"
            else:
                if message_id:
                    tg.edit_keyboard(chat_id, message_id, None)
                finish(tg, user)
        elif value in LOCATION_LABELS:
            locs = list(user.locations)
            locs.remove(value) if value in locs else locs.append(value)
            db.update_user(chat_id, locations=locs)
            if message_id:
                tg.edit_keyboard(chat_id, message_id, loc_keyboard(locs))
    elif kind == "dg":
        toast, alert = handle_digest_button(tg, user, message_id, value)
        if cb.get("id"):
            tg.answer_callback(cb["id"], toast, alert)
        return
    elif kind == "bc":
        toast = handle_broadcast_button(tg, chat_id, message_id, value)
    elif kind == "fb":  # buttons on digests sent before the redesign
        uid, _, val = value.partition(":")
        db.set_feedback(chat_id, uid, -1 if val == "-1" else 1)
        toast = "Got it, fewer like that 👍" if val == "-1" else "Noted 👍"

    if cb.get("id"):
        tg.answer_callback(cb["id"], toast)


REASONS = {
    "role": (db.FB_NOT_ROLE, "🎯 Not my role"),
    "exp": (db.FB_WRONG_EXP, "🧭 Wrong experience level"),
    "city": (db.FB_WRONG_CITY, "📍 Wrong city"),
    "elig": (db.FB_NOT_ELIGIBLE, "🎓 Can't apply (batch, CGPA, degree)"),
    "co": (db.FB_HIDE_COMPANY, None),  # label names the company
}


def _picker_keyboard(n: int) -> list:
    nums = [{"text": f"#{i + 1}", "callback_data": f"dg:pick:{i}"} for i in range(n)]
    return [nums[i:i + 5] for i in range(0, n, 5)] + [[{"text": "↩ Back", "callback_data": "dg:back"}]]


def _reason_keyboard(i: int, company: str) -> list:
    return [
        [{"text": REASONS["role"][1], "callback_data": f"dg:why:{i}:role"},
         {"text": REASONS["exp"][1], "callback_data": f"dg:why:{i}:exp"}],
        [{"text": REASONS["city"][1], "callback_data": f"dg:why:{i}:city"},
         {"text": REASONS["elig"][1], "callback_data": f"dg:why:{i}:elig"}],
        [{"text": f"🚫 Hide all {company[:20]} jobs", "callback_data": f"dg:why:{i}:co"}],
        [{"text": "↩ Back", "callback_data": "dg:off"}],
    ]


def handle_digest_button(tg: Telegram, user: User, message_id, value: str) -> tuple[str, bool]:
    """Every tap answers with what just happened. Returns (popup text, show as alert)."""
    from .notify import digest_keyboard
    chat_id = user.chat_id
    uids = db.digest_uids(chat_id, message_id)
    if not uids:
        return "This alert is too old to rate. Use the buttons on your newest one 🙂", True
    action, _, rest = value.partition(":")
    idx_s, _, reason = rest.partition(":")
    i = int(idx_s) if idx_s.isdigit() else -1

    if action == "good":
        db.set_feedback_if_empty(chat_id, uids, db.FB_GOOD)
        return ("Thanks! 👍 Good to know these fit. If one ever doesn't, tap 👎 and tell me why, "
                "so I can fix it."), True
    if action == "off":
        tg.edit_keyboard(chat_id, message_id, _picker_keyboard(len(uids)))
        return "Which job doesn't fit? Tap its number (the numbers match the list above).", False
    if action == "back":
        tg.edit_keyboard(chat_id, message_id, digest_keyboard())
        return "", False
    if not 0 <= i < len(uids):
        return "", False
    job = db.get_job(uids[i])
    company = job.company if job else "this company"

    if action == "pick":
        tg.edit_keyboard(chat_id, message_id, _reason_keyboard(i, company))
        return f"Why doesn't #{i + 1} fit?", False
    if action == "undo":
        db.unhide_company(chat_id, company)
        tg.edit_keyboard(chat_id, message_id, digest_keyboard())
        return f"Done. {company} jobs can show up again.", True
    if action == "why" and reason in REASONS:
        db.set_feedback(chat_id, uids[i], REASONS[reason][0])
        if reason == "co":
            db.hide_company(chat_id, company)
            tg.edit_keyboard(chat_id, message_id, digest_keyboard(undo_index=i, company=company))
            return f"Done 🚫 You won't get jobs from {company} anymore.\n\nChanged your mind? Tap Undo below.", True
        tg.edit_keyboard(chat_id, message_id, digest_keyboard())
        n = f"#{i + 1}"
        if reason == "role":
            return (f"Got it, {n} isn't your role. Saved, it helps me match better.\n\n"
                    "Tip: hide titles with a word, like /exclude sales"), True
        if reason == "exp":
            exp = next((lbl for lbl, lo, hi in EXPERIENCE_BUCKETS.values() if (lo, hi) == (user.exp_min, user.exp_max)), "any")
            return (f"Got it, {n} is the wrong level. You're set to {exp}. Saved, it helps me match better.\n\n"
                    "Change your level with /settings"), True
        if reason == "elig":
            mine = describe_eligibility(user)
            return (f"Got it, you can't apply to {n}. Saved, it helps me read postings better.\n\n" +
                    (f"You're set to {mine}. Change it with /eligibility" if mine else
                     "Tell me your batch, degree and CGPA with /eligibility and I'll skip jobs like this")), True
        locs = ", ".join(LOCATION_LABELS.get(l, l) for l in user.locations)[:60] or "not set"
        return (f"Got it, {n} is in the wrong place. You're set to {locs}.\n\n"
                "Change your cities with /settings"), True
    return "", False


def handle_update(tg: Telegram, update: dict) -> None:
    try:
        if "callback_query" in update:
            handle_callback(tg, update["callback_query"])
        elif "message" in update:
            handle_message(tg, update["message"])
    except BotBlocked:
        log.info("user blocked the bot during update %s", update.get("update_id"))
    except TelegramError as exc:
        log.warning("telegram error on update %s: %s", update.get("update_id"), exc)


# ---------------------------------------------------------------- polling runner

def set_commands(tg: Telegram) -> None:
    tg.call("setMyCommands", commands=json.dumps([
        {"command": "jobs", "description": "Get matching jobs right now"},
        {"command": "start", "description": "Set up job alerts"},
        {"command": "me", "description": "See your settings"},
        {"command": "settings", "description": "Change role, experience, cities"},
        {"command": "eligibility", "description": "Set batch, degree, CGPA"},
        {"command": "exclude", "description": "Hide titles with certain words"},
        {"command": "unhide", "description": "Show hidden companies again"},
        {"command": "pause", "description": "Pause alerts"},
        {"command": "resume", "description": "Resume alerts"},
        {"command": "stop", "description": "Delete my data"},
        {"command": "privacy", "description": "What the bot stores"},
        {"command": "help", "description": "Help"},
    ]))


def poll(once: bool = False, tg: Telegram | None = None) -> int:
    """Process pending updates. once=True drains the queue and exits (for cron)."""
    tg = tg or Telegram()
    handled = 0
    offset = int(db.kv_get("tg_offset", "0") or 0) or None
    while True:
        try:
            updates = tg.get_updates(offset, timeout=0 if once else 25)
        except TelegramError as exc:
            if "409" in str(exc):  # webhook mode is on: Vercel handles messages, nothing to poll
                log.info("webhook is active, skipping polling")
                return handled
            raise
        for upd in updates:
            handle_update(tg, upd)
            handled += 1
            offset = upd["update_id"] + 1
            db.kv_set("tg_offset", str(offset))
        if once and not updates:
            break
        if not updates:
            time.sleep(0.5)
    return handled
