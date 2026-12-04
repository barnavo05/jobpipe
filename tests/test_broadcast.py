import pytest

from jobpipe import bot, config, db
from jobpipe.telegram_api import BotBlocked

from test_bot_and_pipeline import cb, msg, signup

ADMIN = 999


@pytest.fixture(autouse=True)
def admin(monkeypatch):
    monkeypatch.setattr(config, "ADMIN_CHAT_ID", str(ADMIN))


def users(tg):
    for chat in (1, 2, 3):
        signup(tg, chat=chat)
    bot.handle_update(tg, msg("/pause", 3))
    tg.sent.clear()


def confirm_button(tg):
    return tg.last["keyboard"][0][0]["callback_data"]


def to(tg, chat):
    return [m for m in tg.sent if m["chat_id"] == str(chat)]


def test_preview_then_send_once(tg):
    users(tg)
    bot.handle_update(tg, msg("/broadcast Two new things <b>live</b>\nSend /eligibility", ADMIN))
    assert "Two new things &lt;b&gt;live&lt;/b&gt;\nSend /eligibility" == tg.sent[-2]["text"]  # preview, escaped
    assert "2 active users" in tg.last["text"]
    assert not to(tg, 1)  # nothing sent before confirming

    data = confirm_button(tg)
    bot.handle_update(tg, cb(data, ADMIN))
    assert len(to(tg, 1)) == len(to(tg, 2)) == 1 and not to(tg, 3)  # paused user skipped
    assert "sent to 2 of 2" in tg.last["text"]

    bot.handle_update(tg, cb(data, ADMIN))  # double tap / Telegram retry
    assert len(to(tg, 1)) == 1
    assert "Already sent" in tg.calls[-1][2]


def test_cancel_sends_nothing(tg):
    users(tg)
    bot.handle_update(tg, msg("/broadcast hello", ADMIN))
    data = confirm_button(tg)
    bot.handle_update(tg, cb(data.replace("bc:send", "bc:cancel"), ADMIN))
    bot.handle_update(tg, cb(data, ADMIN))
    assert not to(tg, 1) and not to(tg, 2)


def test_old_preview_cannot_send_new_draft(tg):
    users(tg)
    bot.handle_update(tg, msg("/broadcast first", ADMIN))
    old = confirm_button(tg)
    bot.handle_update(tg, msg("/broadcast second", ADMIN))
    bot.handle_update(tg, cb(old, ADMIN))
    assert not to(tg, 1)


def test_only_the_owner(tg):
    users(tg)
    bot.handle_update(tg, msg("/broadcast spam", 1))
    assert "/broadcast" not in str(db.kv_get("broadcast:draft"))
    assert db.kv_get("broadcast:draft") is None
    bot.handle_update(tg, msg("/broadcast hi", ADMIN))
    bot.handle_update(tg, cb(confirm_button(tg), 1))  # someone else tapping a forwarded button
    assert not to(tg, 2)


def test_blocked_users_are_paused(tg, monkeypatch):
    users(tg)
    real_send = tg.send

    def send(chat_id, text, keyboard=None):
        if str(chat_id) == "2":
            raise BotBlocked("blocked")
        return real_send(chat_id, text, keyboard)
    bot.handle_update(tg, msg("/broadcast hi", ADMIN))
    data = confirm_button(tg)
    monkeypatch.setattr(tg, "send", send)
    bot.handle_update(tg, cb(data, ADMIN))
    assert not db.get_user("2").active
    assert "1 had blocked the bot" in tg.last["text"]


def test_empty_and_too_long(tg):
    bot.handle_update(tg, msg("/broadcast", ADMIN))
    assert "Usage" in tg.last["text"]
    bot.handle_update(tg, msg("/broadcast " + "x" * 4000, ADMIN))
    assert "Too long" in tg.last["text"]
