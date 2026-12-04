from jobpipe import bot, db, eligibility, notify
from jobpipe.eligibility import blocker, read, tag
from jobpipe.match import matches_for
from jobpipe.models import Job, User
from jobpipe.normalize import finalize

from test_bot_and_pipeline import CHAT, cb, msg, signup


def job(desc, title="Data Analyst", company="Acme"):
    return finalize(Job(source="greenhouse", title=title, company=company, location="Bengaluru, India",
                        url=f"https://x/{abs(hash(desc))}", description=desc))


def fresher(**kw):
    base = dict(chat_id="1", role_key="data_analyst", role_label="Data Analyst", exp_min=0, exp_max=0,
                locations=["bengaluru"], active=True)
    return User(**{**base, **kw})


# ---------------------------------------------------------------- reading postings

def test_batches():
    assert read("Open to 2025 and 2026 batch only.").batches == {2025, 2026}
    assert read("Eligibility: 2024-2026 batch").batches == {2024, 2025, 2026}
    assert read("Batch: 2025, 2026").batches == {2025, 2026}
    assert read("Graduating in 2026? Apply now.").batches == {2026}
    assert read("Year of passing: 2024 / 2025").batches == {2024, 2025}
    assert read("Freshers (2025 passouts) welcome").batches == {2025}
    assert read("2026 B.Tech graduates").batches == {2026}
    # years that are not about who can apply
    assert not read("Founded in 2015 and serving graduates across India.").batches
    assert not read("Named a Great Place to Work in 2024. Graduates welcome.").batches
    assert not read("Revenue grew 40% in 2025 and our 2026 roadmap is ambitious.").batches


def test_cgpa_and_percentage():
    assert read("Minimum 7 CGPA").min_cgpa == 7
    assert read("CGPA of 7.5 and above").min_cgpa == 7.5
    assert read("CGPA >= 8").min_cgpa == 8
    assert read("GPA 3.5/4 required").min_cgpa is None  # 4-point scale, not ours
    assert read("minimum of 65% in 10th, 12th and graduation").min_pct == 65
    assert read("60% throughout academics").min_pct == 60
    assert read("20% hike on offer").min_pct is None


def test_degrees():
    assert read("Qualification: BE/B.Tech in CSE or IT").degrees == {"btech"}
    assert read("Eligibility: B.Tech / MCA graduates").degrees == {"btech", "mca"}
    assert not read("MBA preferred.").degrees  # soft wording is not a rule
    assert not read("Eligibility: B.Tech or equivalent").degrees
    assert not read("Any graduate can apply. B.Tech students love it here.").degrees
    assert not read("We build tools for MBA students.").degrees  # not a requirement line


def test_tag():
    assert tag(job("Eligibility: B.Tech / MCA, 2025 and 2026 batch, minimum 7 CGPA")) == \
        "🎓 2025, 2026 batch · 7+ CGPA · B.Tech, MCA"
    assert tag(job("2023-2025 batch")) == "🎓 2023 to 2025 batch"
    assert tag(job("Great team, great snacks")) == ""


# ---------------------------------------------------------------- matching

def test_blocker_is_lenient():
    posting = job("Eligibility: B.Tech only, 2025 / 2026 batch, minimum 7.5 CGPA")
    assert blocker(posting, fresher()) is None  # told us nothing: never filtered
    assert blocker(posting, fresher(batch=2026, degree="btech", cgpa=7.9)) is None
    assert blocker(posting, fresher(batch=2024)) == "batch"
    assert blocker(posting, fresher(batch=2026, cgpa=6.9)) == "cgpa"
    assert blocker(posting, fresher(batch=2026, degree="bcom")) == "degree"
    assert blocker(posting, fresher(degree="mtech")) is None  # M.Tech holders have a B.Tech
    assert blocker(posting, fresher(degree="other")) is None
    assert blocker(job("Hiring data analysts"), fresher(batch=2022, cgpa=5.9, degree="bcom")) is None


def test_cgpa_or_percentage():
    posting = job("Minimum 70% aggregate or 7 CGPA")
    assert blocker(posting, fresher(cgpa=6.9)) == "cgpa"
    assert blocker(posting, fresher(cgpa=7.9)) is None
    assert blocker(job("Minimum 65% marks in graduation"), fresher(cgpa=6.9)) is None


def test_matches_skip_ineligible_and_rank_own_batch_first():
    user = fresher(batch=2026)
    jobs = [job("Open to 2024 batch only", company="A"), job("Freshers welcome", company="B"),
            job("2026 batch hiring", company="C")]
    counts = {}
    picked = matches_for(user, jobs, set(), 10, counts=counts)
    assert [j.company for j in picked] == ["C", "B"]
    assert counts == {"ineligible": 1}


# ---------------------------------------------------------------- bot

def test_eligibility_command_flow(tg):
    signup(tg, batch="2025")
    assert db.get_user(str(CHAT)).batch == 2025
    bot.handle_update(tg, msg("/eligibility"))
    assert "2025 batch" in tg.sent[-2]["text"] and "When did you graduate" in tg.last["text"]
    bot.handle_update(tg, cb("bat:e:2026"))
    assert "Which degree" in tg.last["text"]
    bot.handle_update(tg, cb("deg:btech"))
    assert "CGPA" in tg.last["text"]
    bot.handle_update(tg, cb("cg:7"))
    assert "2026 batch, B.Tech / B.E., CGPA 7 to 7.9" in tg.last["text"]
    u = db.get_user(str(CHAT))
    assert (u.batch, u.degree, u.cgpa) == (2026, "btech", 7.9)
    bot.handle_update(tg, msg("/me"))
    assert "Eligibility:" in tg.last["text"]
    bot.handle_update(tg, msg("/eligibility clear"))
    u = db.get_user(str(CHAT))
    assert (u.batch, u.degree, u.cgpa) == (None, None, None)


def test_senior_users_are_not_asked(tg):
    signup(tg, exp="exp:exp_3")
    assert not any("When did you graduate" in m["text"] for m in tg.sent)
    assert "/eligibility" not in tg.sent[-2]["text"]


def test_skip_keeps_everything(tg):
    signup(tg, batch="skip")
    bot.handle_update(tg, msg("/eligibility"))
    for data in ("bat:e:skip", "deg:skip", "cg:skip"):
        bot.handle_update(tg, cb(data))
    assert "nothing saved" in tg.last["text"]


def test_cant_apply_feedback(tg):
    signup(tg, batch="2026")
    db.insert_jobs([job("Open to 2026 batch")])
    notify.run(tg=tg)
    mid = tg.last["message_id"]
    assert "🎓 2026 batch" in tg.last["text"]
    bot.handle_update(tg, cb("dg:pick:0", mid=mid))
    keyboard = tg.calls[-2][3]
    assert any(b["callback_data"] == "dg:why:0:elig" for row in keyboard for b in row)
    bot.handle_update(tg, cb("dg:why:0:elig", mid=mid))
    answer = tg.calls[-1]
    assert "can't apply" in answer[2] and "2026 batch" in answer[2]
    with db.engine().connect() as conn:
        assert conn.exec_driver_sql("SELECT feedback FROM sent").scalar_one() == db.FB_NOT_ELIGIBLE


def test_old_database_gets_new_columns(tmp_path):
    from sqlalchemy import create_engine, inspect
    url = f"sqlite:///{tmp_path / 'old.db'}"
    eng = create_engine(url)
    with eng.begin() as conn:  # a users table from before this feature
        conn.exec_driver_sql("CREATE TABLE users (chat_id TEXT PRIMARY KEY, name TEXT, role_key TEXT, role_label TEXT,"
                             " keywords TEXT DEFAULT '[]', exp_min INTEGER, exp_max INTEGER, locations TEXT DEFAULT '[]',"
                             " exclude TEXT DEFAULT '[]', state TEXT DEFAULT 'new', active INTEGER DEFAULT 0,"
                             " created_at TEXT, updated_at TEXT)")
        conn.exec_driver_sql("INSERT INTO users (chat_id, name) VALUES ('9', 'Old')")
    db.init_db(url)
    db.init_db(url)  # second run is a no-op
    cols = {c["name"] for c in inspect(eng).get_columns("users")}
    assert {"batch", "degree", "cgpa"} <= cols
