"""SQLite-хранилище: пользователи, сессии, предприятия (JSON), телеметрия."""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import sqlite3
import threading
import time
from pathlib import Path

DB_PATH = Path(os.environ.get("QAZTWIN_DB", Path(__file__).resolve().parents[1] / "qaztwin.db"))
_lock = threading.Lock()


def _conn() -> sqlite3.Connection:
    c = sqlite3.connect(DB_PATH, check_same_thread=False)
    c.row_factory = sqlite3.Row
    return c


def init_db():
    with _lock, _conn() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS users (id INTEGER PRIMARY KEY, email TEXT UNIQUE NOT NULL,
            name TEXT, pw_hash TEXT NOT NULL, salt TEXT NOT NULL, created REAL);
        CREATE TABLE IF NOT EXISTS sessions (token TEXT PRIMARY KEY, user_id INTEGER NOT NULL, created REAL);
        CREATE TABLE IF NOT EXISTS enterprises (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
            slug TEXT, data TEXT NOT NULL, updated REAL);
        CREATE TABLE IF NOT EXISTS telemetry (id INTEGER PRIMARY KEY, enterprise_id INTEGER, node_id TEXT,
            ts TEXT, received REAL, metrics TEXT, alarms TEXT);
        """)


def _hash(pw: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), 120_000).hex()


def create_user(email: str, pw: str, name: str = "") -> int:
    salt = secrets.token_hex(16)
    with _lock, _conn() as c:
        cur = c.execute("INSERT INTO users(email,name,pw_hash,salt,created) VALUES(?,?,?,?,?)",
                        (email.lower().strip(), name, _hash(pw, salt), salt, time.time()))
        return cur.lastrowid


def check_user(email: str, pw: str) -> int | None:
    with _conn() as c:
        r = c.execute("SELECT * FROM users WHERE email=?", (email.lower().strip(),)).fetchone()
    if r and secrets.compare_digest(r["pw_hash"], _hash(pw, r["salt"])):
        return r["id"]
    return None


def get_user(uid: int) -> dict | None:
    with _conn() as c:
        r = c.execute("SELECT id,email,name FROM users WHERE id=?", (uid,)).fetchone()
    return dict(r) if r else None


def user_by_email(email: str) -> dict | None:
    with _conn() as c:
        r = c.execute("SELECT id,email,name FROM users WHERE email=?", (email.lower().strip(),)).fetchone()
    return dict(r) if r else None


def new_session(uid: int) -> str:
    tok = secrets.token_urlsafe(32)
    with _lock, _conn() as c:
        c.execute("INSERT INTO sessions(token,user_id,created) VALUES(?,?,?)", (tok, uid, time.time()))
    return tok


def session_user(tok: str | None) -> int | None:
    if not tok:
        return None
    with _conn() as c:
        r = c.execute("SELECT user_id FROM sessions WHERE token=?", (tok,)).fetchone()
    return r["user_id"] if r else None


def drop_session(tok: str):
    with _lock, _conn() as c:
        c.execute("DELETE FROM sessions WHERE token=?", (tok,))


def list_enterprises(uid: int) -> list[dict]:
    with _conn() as c:
        rows = c.execute("SELECT id,slug,data,updated FROM enterprises WHERE user_id=? ORDER BY id", (uid,)).fetchall()
    out = []
    for r in rows:
        d = json.loads(r["data"])
        out.append({"id": r["id"], "slug": r["slug"], "name": d.get("name"), "industry": d.get("industry")})
    return out


def get_enterprise(eid: int, uid: int | None = None) -> dict | None:
    with _conn() as c:
        if uid is None:
            r = c.execute("SELECT * FROM enterprises WHERE id=?", (eid,)).fetchone()
        else:
            r = c.execute("SELECT * FROM enterprises WHERE id=? AND user_id=?", (eid, uid)).fetchone()
    if not r:
        return None
    d = json.loads(r["data"])
    d["id"] = r["id"]
    return d


def _unique_slug(c: sqlite3.Connection, slug: str | None, eid: int) -> str:
    """Slug — адрес предприятия для webhook. Он должен быть уникальным во всей базе."""
    base = slug or "enterprise"
    taken = c.execute("SELECT 1 FROM enterprises WHERE slug=? AND id<>?", (base, eid)).fetchone()
    return f"{base}-{eid}" if taken else base


def save_enterprise(uid: int, data: dict, eid: int | None = None) -> int:
    data = {k: v for k, v in data.items() if k != "id"}
    with _lock, _conn() as c:
        if not eid:
            eid = c.execute("INSERT INTO enterprises(user_id,slug,data,updated) VALUES(?,?,?,?)",
                            (uid, None, "{}", time.time())).lastrowid
        data["slug"] = _unique_slug(c, data.get("slug"), eid)
        c.execute("UPDATE enterprises SET data=?, slug=?, updated=? WHERE id=? AND user_id=?",
                  (json.dumps(data, ensure_ascii=False), data["slug"], time.time(), eid, uid))
        return eid


def delete_enterprise(eid: int, uid: int):
    with _lock, _conn() as c:
        c.execute("DELETE FROM enterprises WHERE id=? AND user_id=?", (eid, uid))


def enterprise_by_slug(slug: str, owner_email: str | None = None) -> dict | None:
    query = "SELECT e.id FROM enterprises e JOIN users u ON u.id=e.user_id WHERE e.slug=?"
    args = (slug,)
    if owner_email:
        query += " AND u.email=?"
        args += (owner_email,)
    with _conn() as c:
        rows = c.execute(query + " ORDER BY e.id LIMIT 2", args).fetchall()
    if owner_email and rows:
        return get_enterprise(rows[0]["id"])  # демо-кабинет: первое предприятие с этим адресом
    return get_enterprise(rows[0]["id"]) if len(rows) == 1 else None


def update_enterprise_raw(eid: int, data: dict):
    data = {k: v for k, v in data.items() if k != "id"}
    with _lock, _conn() as c:
        c.execute("UPDATE enterprises SET data=?, updated=? WHERE id=?",
                  (json.dumps(data, ensure_ascii=False), time.time(), eid))


def add_telemetry(eid: int, node_id: str, ts: str, metrics: dict, alarms: list):
    with _lock, _conn() as c:
        c.execute("INSERT INTO telemetry(enterprise_id,node_id,ts,received,metrics,alarms) VALUES(?,?,?,?,?,?)",
                  (eid, node_id, ts, time.time(), json.dumps(metrics), json.dumps(alarms, ensure_ascii=False)))


def recent_telemetry(eid: int, limit: int = 60) -> list[dict]:
    with _conn() as c:
        rows = c.execute("SELECT * FROM telemetry WHERE enterprise_id=? ORDER BY id DESC LIMIT ?", (eid, limit)).fetchall()
    return [{"node_id": r["node_id"], "ts": r["ts"], "received": r["received"],
             "metrics": json.loads(r["metrics"]), "alarms": json.loads(r["alarms"])} for r in reversed(rows)]


def clear_telemetry(eid: int):
    with _lock, _conn() as c:
        c.execute("DELETE FROM telemetry WHERE enterprise_id=?", (eid,))
