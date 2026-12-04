"""Storage layer. Same SQL runs on SQLite (local dev) and Postgres (Supabase free tier)."""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from functools import lru_cache

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import Engine

from . import config
from .models import Job, User, utcnow_iso

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS users (
        chat_id TEXT PRIMARY KEY,
        name TEXT,
        role_key TEXT,
        role_label TEXT,
        keywords TEXT DEFAULT '[]',
        exp_min INTEGER,
        exp_max INTEGER,
        locations TEXT DEFAULT '[]',
        exclude TEXT DEFAULT '[]',
        batch INTEGER,
        degree TEXT,
        cgpa REAL,
        state TEXT DEFAULT 'new',
        active INTEGER DEFAULT 0,
        created_at TEXT,
        updated_at TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS jobs (
        uid TEXT PRIMARY KEY,
        source TEXT,
        title TEXT,
        company TEXT,
        location TEXT,
        url TEXT,
        description TEXT,
        is_remote INTEGER DEFAULT 0,
        exp_min INTEGER,
        exp_max INTEGER,
        posted_at TEXT,
        fetched_at TEXT
    )""",
    "CREATE INDEX IF NOT EXISTS idx_jobs_fetched ON jobs (fetched_at)",
    # When each job was seen. Outlives the jobs table (180 vs 30 days) so a job that
    # vanishes and comes back is recognised as a repost. See freshness.py.
    """CREATE TABLE IF NOT EXISTS job_history (
        uid TEXT PRIMARY KEY,
        first_seen TEXT,
        last_seen TEXT,
        first_posted TEXT,
        last_posted TEXT,
        reposts INTEGER DEFAULT 0
    )""",
    "CREATE INDEX IF NOT EXISTS idx_job_history_last_seen ON job_history (last_seen)",

    """CREATE TABLE IF NOT EXISTS sent (
        chat_id TEXT,
        uid TEXT,
        sent_at TEXT,
        feedback INTEGER,
        PRIMARY KEY (chat_id, uid)
    )""",
    "CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT)",
    """CREATE TABLE IF NOT EXISTS runs (
        ran_at TEXT,
        kind TEXT,
        scanned INTEGER,
        kept INTEGER,
        new_jobs INTEGER
    )""",
    "CREATE INDEX IF NOT EXISTS idx_runs_ran_at ON runs (ran_at)",
    # Which jobs (in order) a digest message showed, so its buttons can say "job #3".
    """CREATE TABLE IF NOT EXISTS digests (
        chat_id TEXT,
        message_id INTEGER,
        uids TEXT,
        sent_at TEXT,
        PRIMARY KEY (chat_id, message_id)
    )""",
]

# Feedback codes stored in sent.feedback
FB_GOOD = 1
FB_LEGACY_DOWN = -1   # old "👎 n" buttons
FB_NOT_ROLE = -2
FB_WRONG_EXP = -3
FB_WRONG_CITY = -4
FB_HIDE_COMPANY = -5
FB_NOT_ELIGIBLE = -6


_SUPABASE_DIRECT = re.compile(
    r"^(?P<scheme>[a-z+]+://)(?P<user>postgres(?:\.[a-z0-9]+)?):(?P<pw>[^@]*)@db\.(?P<ref>[a-z0-9]+)\.supabase\.co"
    r"(?::\d+)?(?:/.*)?$")


def _supabase_direct_to_pooler(url: str) -> str:
    """Supabase's "Direct connection" URL is IPv6 only, and GitHub runners are IPv4 only.
    If SUPABASE_POOLER_HOST is set, quietly rewrite a direct URL to the session pooler."""
    pooler = config.SUPABASE_POOLER_HOST
    m = _SUPABASE_DIRECT.match(url)
    if not (pooler and m):
        return url
    # Anything after the host (even a second pasted address) is dropped; Supabase's db is always "postgres".
    return f"{m['scheme']}postgres.{m['ref']}:{m['pw']}@{pooler}:5432/postgres"


def _normalize_url(url: str) -> str:
    url = _supabase_direct_to_pooler(url)
    # Supabase hands out postgres:// or postgresql:// URLs; use the psycopg v3 driver.
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix):]
    return url


@lru_cache(maxsize=4)
def engine(url: str | None = None) -> Engine:
    return create_engine(_normalize_url(url or config.DATABASE_URL), pool_pre_ping=True, future=True)


_ADDED_USER_COLUMNS = [("batch", "INTEGER"), ("degree", "TEXT"), ("cgpa", "REAL")]

TABLES = ["users", "jobs", "sent", "kv", "runs", "digests", "job_history"]


def _lockdown_statements() -> list[str]:
    """Supabase also exposes every table in the public schema through its web API.
    Turning on row level security with no policies, and revoking the API roles,
    closes that door. JobPipe connects as the table owner, which RLS doesn't affect."""
    stmts = []
    for t in TABLES:
        stmts.append(f"ALTER TABLE {t} ENABLE ROW LEVEL SECURITY")
        stmts.append(f"""DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
                REVOKE ALL ON TABLE {t} FROM anon, authenticated;
            END IF; END $$""")
    return stmts


def init_db(url: str | None = None) -> None:
    eng = engine(url)
    with eng.begin() as conn:
        for stmt in SCHEMA:
            conn.execute(text(stmt))
        # Columns added after launch: CREATE TABLE IF NOT EXISTS won't add them to an existing table.
        have = {c["name"] for c in inspect(conn).get_columns("users")}
        for col, kind in _ADDED_USER_COLUMNS:
            if col not in have:
                conn.execute(text(f"ALTER TABLE users ADD COLUMN {col} {kind}"))
        if eng.dialect.name == "postgresql":
            for stmt in _lockdown_statements():
                conn.execute(text(stmt))
        # One time: start job_history from the jobs already stored. last_seen stays empty:
        # old rows never recorded later sightings, so a gap from fetched_at would be fake.
        claimed = conn.execute(text("INSERT INTO kv (key, value) VALUES ('migrated:job_history', '1') "
                                    "ON CONFLICT (key) DO NOTHING")).rowcount
        if claimed:
            conn.execute(text(
                "INSERT INTO job_history (uid, first_seen, last_seen, first_posted, last_posted, reposts) "
                "SELECT uid, fetched_at, NULL, posted_at, posted_at, 0 FROM jobs WHERE true "
                "ON CONFLICT (uid) DO NOTHING"))


# ---------------------------------------------------------------- users

USER_FIELDS = ["name", "role_key", "role_label", "keywords", "exp_min", "exp_max",
               "locations", "exclude", "batch", "degree", "cgpa", "state", "active"]
_JSON_FIELDS = {"keywords", "locations", "exclude"}


def _row_to_user(row) -> User:
    m = row._mapping
    return User(
        chat_id=m["chat_id"], name=m["name"] or "",
        role_key=m["role_key"], role_label=m["role_label"],
        keywords=json.loads(m["keywords"] or "[]"),
        exp_min=m["exp_min"], exp_max=m["exp_max"],
        locations=json.loads(m["locations"] or "[]"),
        exclude=json.loads(m["exclude"] or "[]"),
        batch=m.get("batch"), degree=m.get("degree"),
        cgpa=float(m["cgpa"]) if m.get("cgpa") is not None else None,
        state=m["state"] or "new", active=bool(m["active"]),
    )


def get_user(chat_id: str) -> User | None:
    with engine().connect() as conn:
        row = conn.execute(text("SELECT * FROM users WHERE chat_id = :c"), {"c": str(chat_id)}).first()
    return _row_to_user(row) if row else None


def ensure_user(chat_id: str, name: str = "") -> User:
    now = utcnow_iso()
    with engine().begin() as conn:
        conn.execute(text(
            "INSERT INTO users (chat_id, name, created_at, updated_at) VALUES (:c, :n, :t, :t) "
            "ON CONFLICT (chat_id) DO NOTHING"), {"c": str(chat_id), "n": name, "t": now})
    return get_user(chat_id)  # type: ignore[return-value]


def update_user(chat_id: str, **fields) -> User:
    bad = set(fields) - set(USER_FIELDS)
    if bad:
        raise ValueError(f"unknown user fields: {bad}")
    params = {"c": str(chat_id), "t": utcnow_iso()}
    sets = []
    for key, value in fields.items():
        if key in _JSON_FIELDS:
            value = json.dumps(value)
        elif key == "active":
            value = int(bool(value))
        params[key] = value
        sets.append(f"{key} = :{key}")
    sets.append("updated_at = :t")
    with engine().begin() as conn:
        conn.execute(text(f"UPDATE users SET {', '.join(sets)} WHERE chat_id = :c"), params)
    return get_user(chat_id)  # type: ignore[return-value]


def delete_user(chat_id: str) -> None:
    with engine().begin() as conn:
        conn.execute(text("DELETE FROM sent WHERE chat_id = :c"), {"c": str(chat_id)})
        conn.execute(text("DELETE FROM digests WHERE chat_id = :c"), {"c": str(chat_id)})
        conn.execute(text("DELETE FROM kv WHERE key = :k"), {"k": f"hidden:{chat_id}"})
        conn.execute(text("DELETE FROM users WHERE chat_id = :c"), {"c": str(chat_id)})


def active_users() -> list[User]:
    with engine().connect() as conn:
        rows = conn.execute(text("SELECT * FROM users WHERE active = 1")).all()
    return [_row_to_user(r) for r in rows]


def count_users() -> tuple[int, int]:
    with engine().connect() as conn:
        total = conn.execute(text("SELECT COUNT(*) FROM users")).scalar_one()
        active = conn.execute(text("SELECT COUNT(*) FROM users WHERE active = 1")).scalar_one()
    return total, active


# ---------------------------------------------------------------- jobs

def insert_jobs(jobs: list[Job]) -> int:
    """Insert new jobs, skip ones we already have. Returns number of new rows."""
    unique: dict[str, Job] = {}
    for j in jobs:
        unique.setdefault(j.uid, j)
    if not unique:
        return 0
    existing: set[str] = set()
    uids = list(unique)
    with engine().connect() as conn:
        for i in range(0, len(uids), 500):
            chunk = uids[i:i + 500]
            params = {f"u{n}": u for n, u in enumerate(chunk)}
            placeholders = ", ".join(f":u{n}" for n in range(len(chunk)))
            rows = conn.execute(text(f"SELECT uid FROM jobs WHERE uid IN ({placeholders})"), params).all()
            existing.update(r[0] for r in rows)
    fresh = [j for u, j in unique.items() if u not in existing]
    if not fresh:
        return 0
    sql = text(
        "INSERT INTO jobs (uid, source, title, company, location, url, description, is_remote, "
        "exp_min, exp_max, posted_at, fetched_at) VALUES (:uid, :source, :title, :company, :location, "
        ":url, :description, :is_remote, :exp_min, :exp_max, :posted_at, :fetched_at) "
        "ON CONFLICT (uid) DO NOTHING")
    with engine().begin() as conn:
        conn.execute(sql, [{
            "uid": j.uid, "source": j.source, "title": j.title, "company": j.company,
            "location": j.location, "url": j.url, "description": j.description,
            "is_remote": int(j.is_remote), "exp_min": j.exp_min, "exp_max": j.exp_max,
            "posted_at": j.posted_at, "fetched_at": j.fetched_at,
        } for j in fresh])
    return len(fresh)


def _row_to_job(row) -> Job:
    m = row._mapping
    return Job(source=m["source"], title=m["title"], company=m["company"], location=m["location"],
               url=m["url"], description=m["description"] or "", is_remote=bool(m["is_remote"]),
               posted_at=m["posted_at"], exp_min=m["exp_min"], exp_max=m["exp_max"],
               uid=m["uid"], fetched_at=m["fetched_at"], first_seen=m.get("h_first_seen"),
               first_posted=m.get("h_first_posted"), reposts=int(m.get("h_reposts") or 0))


_JOB_SELECT = ("SELECT j.*, h.first_seen AS h_first_seen, h.first_posted AS h_first_posted, "
               "h.reposts AS h_reposts FROM jobs j LEFT JOIN job_history h ON h.uid = j.uid ")


def record_seen(jobs: list[Job], now: datetime | None = None) -> int:
    """Update job_history for every job seen in this collection run. Returns new reposts found."""
    from .freshness import next_history
    now = now or datetime.now(timezone.utc)
    unique: dict[str, Job] = {}
    for j in jobs:
        unique.setdefault(j.uid, j)
    if not unique:
        return 0
    cols = ["uid", "first_seen", "last_seen", "first_posted", "last_posted", "reposts"]
    existing: dict[str, dict] = {}
    uids = list(unique)
    with engine().connect() as conn:
        for i in range(0, len(uids), 500):
            chunk = uids[i:i + 500]
            params = {f"u{n}": u for n, u in enumerate(chunk)}
            ph = ", ".join(f":u{n}" for n in range(len(chunk)))
            for r in conn.execute(text(f"SELECT {', '.join(cols)} FROM job_history WHERE uid IN ({ph})"), params):
                existing[r[0]] = dict(zip(cols, r))
    rows = [next_history(existing.get(u), j, now) for u, j in unique.items()]
    new_reposts = sum(1 for r in rows if r["reposts"] > int((existing.get(r["uid"]) or {}).get("reposts") or 0))
    with engine().begin() as conn:
        conn.execute(text(
            "INSERT INTO job_history (uid, first_seen, last_seen, first_posted, last_posted, reposts) "
            "VALUES (:uid, :first_seen, :last_seen, :first_posted, :last_posted, :reposts) "
            "ON CONFLICT (uid) DO UPDATE SET last_seen = excluded.last_seen, "
            "first_posted = excluded.first_posted, last_posted = excluded.last_posted, "
            "reposts = excluded.reposts"), rows)
    return new_reposts


def recent_jobs(days: int | None = None) -> list[Job]:
    since = (datetime.now(timezone.utc) - timedelta(days=days or config.JOB_LOOKBACK_DAYS)).replace(microsecond=0).isoformat()
    with engine().connect() as conn:
        rows = conn.execute(text(_JOB_SELECT + "WHERE j.fetched_at >= :s ORDER BY j.fetched_at DESC"), {"s": since}).all()
    return [_row_to_job(r) for r in rows]


def get_job(uid: str) -> Job | None:
    with engine().connect() as conn:
        row = conn.execute(text(_JOB_SELECT + "WHERE j.uid = :u"), {"u": uid}).first()
    return _row_to_job(row) if row else None


def prune_jobs(days: int | None = None) -> int:
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days or config.JOB_RETENTION_DAYS)).isoformat()
    with engine().begin() as conn:
        res = conn.execute(text("DELETE FROM jobs WHERE fetched_at < :c"), {"c": cutoff})
        conn.execute(text("DELETE FROM digests WHERE sent_at < :c"), {"c": cutoff})
        history_cutoff = (datetime.now(timezone.utc) - timedelta(days=config.HISTORY_RETENTION_DAYS)).isoformat()
        conn.execute(text("DELETE FROM job_history WHERE last_seen < :c"), {"c": history_cutoff})
    return res.rowcount or 0


# ---------------------------------------------------------------- sent / feedback

def sent_uids(chat_id: str) -> set[str]:
    with engine().connect() as conn:
        rows = conn.execute(text("SELECT uid FROM sent WHERE chat_id = :c"), {"c": str(chat_id)}).all()
    return {r[0] for r in rows}


def mark_sent(chat_id: str, uids: list[str]) -> None:
    if not uids:
        return
    now = utcnow_iso()
    with engine().begin() as conn:
        conn.execute(text("INSERT INTO sent (chat_id, uid, sent_at) VALUES (:c, :u, :t) "
                          "ON CONFLICT (chat_id, uid) DO NOTHING"),
                     [{"c": str(chat_id), "u": uid, "t": now} for uid in uids])


def set_feedback(chat_id: str, uid: str, value: int) -> None:
    with engine().begin() as conn:
        conn.execute(text("UPDATE sent SET feedback = :v WHERE chat_id = :c AND uid = :u"),
                     {"v": value, "c": str(chat_id), "u": uid})


def set_feedback_if_empty(chat_id: str, uids: list[str], value: int) -> None:
    if not uids:
        return
    with engine().begin() as conn:
        conn.execute(text("UPDATE sent SET feedback = :v WHERE chat_id = :c AND uid = :u AND feedback IS NULL"),
                     [{"v": value, "c": str(chat_id), "u": u} for u in uids])


def hidden_companies(chat_id: str) -> list[str]:
    """Companies the user chose to hide. Kept in kv so it survives old jobs being pruned."""
    return json.loads(kv_get(f"hidden:{chat_id}") or "[]")


def hide_company(chat_id: str, company: str) -> None:
    names = hidden_companies(chat_id)
    if company.lower() not in {n.lower() for n in names}:
        kv_set(f"hidden:{chat_id}", json.dumps((names + [company])[-200:]))


def unhide_company(chat_id: str, company: str) -> bool:
    names = hidden_companies(chat_id)
    keep = [n for n in names if n.lower() != company.lower().strip()]
    kv_set(f"hidden:{chat_id}", json.dumps(keep))
    with engine().begin() as conn:  # forget old 👎 taps too, or the company would stay muted
        conn.execute(text(
            "UPDATE sent SET feedback = NULL WHERE chat_id = :c AND feedback IN (-1, -5) AND uid IN "
            "(SELECT uid FROM jobs WHERE LOWER(company) = :co)"), {"c": str(chat_id), "co": company.lower().strip()})
    return len(keep) != len(names)


def disliked_companies(chat_id: str, threshold: int = 2) -> set[str]:
    """Companies to skip for this user: ones they hid, plus (old buttons) 2+ thumbs down."""
    with engine().connect() as conn:
        rows = conn.execute(text(
            "SELECT j.company, COUNT(*) FROM sent s JOIN jobs j ON j.uid = s.uid "
            "WHERE s.chat_id = :c AND s.feedback = -1 GROUP BY j.company"), {"c": str(chat_id)}).all()
    return {r[0].lower() for r in rows if r[1] >= threshold} | {n.lower() for n in hidden_companies(chat_id)}


# ---------------------------------------------------------------- digests

def save_digest(chat_id: str, message_id, uids: list[str]) -> None:
    if not message_id or not uids:
        return
    with engine().begin() as conn:
        conn.execute(text("INSERT INTO digests (chat_id, message_id, uids, sent_at) VALUES (:c, :m, :u, :t) "
                          "ON CONFLICT (chat_id, message_id) DO NOTHING"),
                     {"c": str(chat_id), "m": int(message_id), "u": json.dumps(uids), "t": utcnow_iso()})


def digest_uids(chat_id: str, message_id) -> list[str]:
    if not message_id:
        return []
    with engine().connect() as conn:
        row = conn.execute(text("SELECT uids FROM digests WHERE chat_id = :c AND message_id = :m"),
                           {"c": str(chat_id), "m": int(message_id)}).first()
    return json.loads(row[0]) if row else []


# ---------------------------------------------------------------- kv

def kv_get(key: str, default: str | None = None) -> str | None:
    with engine().connect() as conn:
        row = conn.execute(text("SELECT value FROM kv WHERE key = :k"), {"k": key}).first()
    return row[0] if row else default


# ---------------------------------------------------------------- usage numbers

def log_run(kind: str, scanned: int, kept: int, new_jobs: int) -> None:
    with engine().begin() as conn:
        conn.execute(text("INSERT INTO runs (ran_at, kind, scanned, kept, new_jobs) VALUES (:t, :k, :s, :p, :n)"),
                     {"t": utcnow_iso(), "k": kind, "s": scanned, "p": kept, "n": new_jobs})


def stats() -> dict:
    """Headline numbers for /stats, reports and your resume."""
    week = (datetime.now(timezone.utc) - timedelta(days=7)).replace(microsecond=0).isoformat()
    day = (datetime.now(timezone.utc) - timedelta(days=1)).replace(microsecond=0).isoformat()
    q = {
        "users": "SELECT COUNT(*) FROM users",
        "active_users": "SELECT COUNT(*) FROM users WHERE active = 1",
        "new_users_7d": "SELECT COUNT(*) FROM users WHERE created_at >= :week",
        "jobs_in_pool": "SELECT COUNT(*) FROM jobs",
        "scanned_7d": "SELECT COALESCE(SUM(scanned), 0) FROM runs WHERE ran_at >= :week",
        "new_jobs_7d": "SELECT COALESCE(SUM(new_jobs), 0) FROM runs WHERE ran_at >= :week",
        "sent_24h": "SELECT COUNT(*) FROM sent WHERE sent_at >= :day",
        "sent_7d": "SELECT COUNT(*) FROM sent WHERE sent_at >= :week",
        "sent_total": "SELECT COUNT(*) FROM sent",
        "thumbs_down": "SELECT COUNT(*) FROM sent WHERE feedback < 0",
        "thumbs_up": "SELECT COUNT(*) FROM sent WHERE feedback > 0",
    }
    with engine().connect() as conn:
        return {k: int(conn.execute(text(sql), {"week": week, "day": day}).scalar_one() or 0) for k, sql in q.items()}


def kv_claim(key: str, value: str = "1") -> bool:
    """Atomically take a one-time slot. True only for the first caller, ever."""
    with engine().begin() as conn:
        res = conn.execute(text("INSERT INTO kv (key, value) VALUES (:k, :v) ON CONFLICT (key) DO NOTHING"),
                           {"k": key, "v": value})
    return (res.rowcount or 0) == 1


def kv_delete(key: str) -> None:
    with engine().begin() as conn:
        conn.execute(text("DELETE FROM kv WHERE key = :k"), {"k": key})


def kv_set(key: str, value: str) -> None:
    with engine().begin() as conn:
        conn.execute(text("INSERT INTO kv (key, value) VALUES (:k, :v) "
                          "ON CONFLICT (key) DO UPDATE SET value = excluded.value"), {"k": key, "v": value})
