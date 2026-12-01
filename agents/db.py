"""
The agents' own database: FAQs, chat state, concierge runs, the imported mail
template, the on/off switches and the audit log.

SQLite in App Support (mode 0600, outside the repository), like the history
log. MOVEIN_AGENTS_DB overrides the path; tests point it at a scratch file.

What is kept, and what is not: resident records stay in RiseIO. A concierge
run keeps each resident's RiseIO id, a hash of the address it was sent to and
what happened, never a name or address; the preview reads names, units and
addresses from the adapters and holds them in memory only. The audit log
carries actions, counts and outcomes, never resident data.

Schema changes are numbered migrations below, applied in order and recorded in
SQLite's user_version. Add a new entry to MIGRATIONS; never edit an applied one.
"""

from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

APP_SUPPORT = Path.home() / "Library" / "Application Support" / "MoveInTriage"
DB_PATH = APP_SUPPORT / "agents.sqlite3"
_ENV_VAR = "MOVEIN_AGENTS_DB"

MIGRATIONS = [
    # 1: the first schema.
    """
    CREATE TABLE property (
        id            TEXT PRIMARY KEY,
        name          TEXT NOT NULL,
        time_zone     TEXT NOT NULL DEFAULT '',
        experience_cc TEXT NOT NULL DEFAULT '',
        holding_reply TEXT NOT NULL DEFAULT ''
    );
    CREATE TABLE agent_switch (
        property   TEXT NOT NULL,
        agent      TEXT NOT NULL,
        enabled    INTEGER NOT NULL,
        changed_by TEXT NOT NULL DEFAULT '',
        changed_at TEXT NOT NULL,
        PRIMARY KEY (property, agent)
    );
    CREATE TABLE audit (
        id       INTEGER PRIMARY KEY AUTOINCREMENT,
        at       TEXT NOT NULL,
        property TEXT NOT NULL,
        agent    TEXT NOT NULL,
        action   TEXT NOT NULL,
        actor    TEXT NOT NULL,
        result   TEXT NOT NULL,
        detail   TEXT NOT NULL DEFAULT ''
    );
    CREATE INDEX audit_by_property ON audit (property, at);
    CREATE TABLE faq (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        property    TEXT NOT NULL,
        title       TEXT NOT NULL,
        answer      TEXT NOT NULL,
        examples    TEXT NOT NULL DEFAULT '',
        scope_note  TEXT NOT NULL DEFAULT '',
        flag_follow_up INTEGER NOT NULL DEFAULT 0,
        enabled     INTEGER NOT NULL DEFAULT 1,
        created_at  TEXT NOT NULL,
        updated_at  TEXT NOT NULL,
        updated_by  TEXT NOT NULL DEFAULT ''
    );
    CREATE TABLE chat (
        property     TEXT NOT NULL,
        chat_id      TEXT NOT NULL,
        mode         TEXT NOT NULL DEFAULT 'bot',
        urgent       INTEGER NOT NULL DEFAULT 0,
        flag_reason  TEXT NOT NULL DEFAULT '',
        follow_up_faq INTEGER,
        last_faq     INTEGER,
        updated_at   TEXT NOT NULL,
        PRIMARY KEY (property, chat_id)
    );
    CREATE TABLE chat_event (
        property    TEXT NOT NULL,
        event_id    TEXT NOT NULL,
        chat_id     TEXT NOT NULL,
        received_at TEXT NOT NULL,
        outcome     TEXT NOT NULL DEFAULT 'received',
        PRIMARY KEY (property, event_id)
    );
    CREATE TABLE chat_reply (
        idem_key   TEXT PRIMARY KEY,
        property   TEXT NOT NULL,
        event_id   TEXT NOT NULL,
        chat_id    TEXT NOT NULL,
        kind       TEXT NOT NULL,
        faq_id     INTEGER,
        status     TEXT NOT NULL,
        attempts   INTEGER NOT NULL DEFAULT 0,
        error      TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        sent_at    TEXT NOT NULL DEFAULT ''
    );
    CREATE TABLE mail_template (
        property   TEXT NOT NULL,
        name       TEXT NOT NULL,
        subject    TEXT NOT NULL,
        html       TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        updated_by TEXT NOT NULL DEFAULT '',
        PRIMARY KEY (property, name)
    );
    CREATE TABLE mail_template_image (
        property TEXT NOT NULL,
        template TEXT NOT NULL,
        cid      TEXT NOT NULL,
        mime     TEXT NOT NULL,
        data     BLOB NOT NULL,
        PRIMARY KEY (property, template, cid)
    );
    CREATE TABLE concierge_run (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        property    TEXT NOT NULL,
        started_by  TEXT NOT NULL,
        started_at  TEXT NOT NULL,
        range_start TEXT NOT NULL,
        range_end   TEXT NOT NULL,
        entries     INTEGER NOT NULL,
        status      TEXT NOT NULL
    );
    CREATE TABLE staff (
        email     TEXT PRIMARY KEY,
        name      TEXT NOT NULL DEFAULT '',
        signature TEXT NOT NULL DEFAULT ''
    );
    CREATE TABLE concierge_recipient (
        run_id      INTEGER NOT NULL,
        resident_id TEXT NOT NULL,
        email_hash  TEXT NOT NULL DEFAULT '',
        entry_count INTEGER NOT NULL,
        status      TEXT NOT NULL,
        reason      TEXT NOT NULL DEFAULT '',
        sent_at     TEXT NOT NULL DEFAULT '',
        PRIMARY KEY (run_id, resident_id)
    );
    """,
]


def path() -> str:
    return os.environ.get(_ENV_VAR, str(DB_PATH))


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _migrate(conn: sqlite3.Connection) -> None:
    have = conn.execute("PRAGMA user_version").fetchone()[0]
    for number, script in enumerate(MIGRATIONS, start=1):
        if number > have:
            conn.executescript(script)
            conn.execute(f"PRAGMA user_version = {number}")


@contextmanager
def connect():
    target = path()
    Path(target).parent.mkdir(parents=True, exist_ok=True)
    os.close(os.open(target, os.O_CREAT | os.O_RDWR, 0o600))
    os.chmod(target, 0o600)
    conn = sqlite3.connect(target, timeout=20)
    conn.row_factory = sqlite3.Row
    try:
        _migrate(conn)
        yield conn
        conn.commit()
    finally:
        conn.close()


# -- properties -------------------------------------------------------------------

HOLDING_REPLY = "Thank you for reaching out. A member of our team will follow up with you."


def ensure_property(property_id: str, name: str, time_zone: str = "", experience_cc: str = "") -> None:
    """Add a property if it is new. Existing settings are left as staff set them."""
    with connect() as c:
        c.execute("INSERT OR IGNORE INTO property (id, name, time_zone, experience_cc, holding_reply) "
                  "VALUES (?, ?, ?, ?, ?)", (property_id, name, time_zone, experience_cc, HOLDING_REPLY))


def get_property(property_id: str) -> dict | None:
    with connect() as c:
        row = c.execute("SELECT * FROM property WHERE id = ?", (property_id,)).fetchone()
    return dict(row) if row else None


def update_property(property_id: str, **fields) -> None:
    allowed = {k: v for k, v in fields.items() if k in ("name", "time_zone", "experience_cc", "holding_reply")}
    if not allowed:
        return
    with connect() as c:
        c.execute(f"UPDATE property SET {', '.join(f'{k} = ?' for k in allowed)} WHERE id = ?",
                  (*allowed.values(), property_id))


# -- switches ---------------------------------------------------------------------

AGENTS = ("concierge", "faq")


def enabled(property_id: str, agent: str) -> bool:
    """Off until staff turn it on."""
    with connect() as c:
        row = c.execute("SELECT enabled FROM agent_switch WHERE property = ? AND agent = ?",
                        (property_id, agent)).fetchone()
    return bool(row and row["enabled"])


def set_enabled(property_id: str, agent: str, on: bool, actor: str) -> None:
    if agent not in AGENTS:
        raise ValueError(f"unknown agent {agent!r}")
    with connect() as c:
        c.execute("INSERT INTO agent_switch (property, agent, enabled, changed_by, changed_at) VALUES (?, ?, ?, ?, ?) "
                  "ON CONFLICT (property, agent) DO UPDATE SET enabled = excluded.enabled, "
                  "changed_by = excluded.changed_by, changed_at = excluded.changed_at",
                  (property_id, agent, int(on), actor, now()))
    audit(property_id, agent, "switched on" if on else "switched off", actor, "ok")


# -- audit ------------------------------------------------------------------------

def audit(property_id: str, agent: str, action: str, actor: str, result: str, detail: str = "") -> None:
    """One line per agent action: what, when, who started it, the result.
    Never resident data: ids of Housewarm's own records, counts and reasons."""
    with connect() as c:
        c.execute("INSERT INTO audit (at, property, agent, action, actor, result, detail) VALUES (?, ?, ?, ?, ?, ?, ?)",
                  (now(), property_id, agent, action, actor, result, detail[:500]))


def audit_log(property_id: str, limit: int = 200) -> list[dict]:
    with connect() as c:
        rows = c.execute("SELECT * FROM audit WHERE property = ? ORDER BY id DESC LIMIT ?",
                         (property_id, limit)).fetchall()
    return [dict(r) for r in rows]


# -- staff ------------------------------------------------------------------------

def staff_signature(email: str) -> str | None:
    """The signature this staff member set, or None if never set."""
    with connect() as c:
        row = c.execute("SELECT signature FROM staff WHERE email = ?", (email.lower(),)).fetchone()
    return row["signature"] if row else None


def set_staff_signature(email: str, name: str, signature: str) -> None:
    with connect() as c:
        c.execute("INSERT INTO staff (email, name, signature) VALUES (?, ?, ?) ON CONFLICT (email) DO UPDATE SET "
                  "name = excluded.name, signature = excluded.signature", (email.lower(), name, signature))


_PROPERTY_TABLES = ("agent_switch", "audit", "faq", "chat", "chat_event", "chat_reply", "mail_template",
                    "mail_template_image", "concierge_run")


def rename_property(old_id: str, new_id: str, name: str) -> bool:
    """Move everything kept under one property id to another (a property first
    saved under a name with "Welcome Home" in it). Only when the new id is
    unused. True if anything moved."""
    with connect() as c:
        if c.execute("SELECT 1 FROM property WHERE id = ?", (new_id,)).fetchone():
            return False
        if not c.execute("SELECT 1 FROM property WHERE id = ?", (old_id,)).fetchone():
            return False
        c.execute("UPDATE property SET id = ?, name = ? WHERE id = ?", (new_id, name, old_id))
        for table in _PROPERTY_TABLES:
            c.execute(f"UPDATE {table} SET property = ? WHERE property = ?", (new_id, old_id))
    return True
