"""SQLite storage layer for Sports Calendar (multi-user safe)."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

DATA_DIR = Path(os.environ.get("SPORTS_CAL_DATA_DIR", str(Path(__file__).parent / "data")))
DB_PATH = DATA_DIR / "sports_calendar.db"

_lock = threading.RLock()


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def compute_event_hash(ev: dict[str, Any]) -> str:
    payload = {
        "title": ev.get("title", ""),
        "start_utc": ev.get("start_utc", ""),
        "end_utc": ev.get("end_utc", ""),
        "all_day": bool(ev.get("all_day", False)),
        "venue": ev.get("venue", ""),
        "competition": ev.get("competition", ""),
        "description": ev.get("description", ""),
        "status": ev.get("status", "scheduled"),
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def get_conn() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    return conn


def init_db() -> None:
    with _lock:
        conn = get_conn()
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS events (
                    uid TEXT PRIMARY KEY,
                    sport TEXT NOT NULL,
                    title TEXT NOT NULL,
                    subtitle TEXT DEFAULT '',
                    competition TEXT DEFAULT '',
                    start_utc TEXT NOT NULL,
                    end_utc TEXT NOT NULL,
                    all_day INTEGER DEFAULT 0,
                    venue TEXT DEFAULT '',
                    description TEXT DEFAULT '',
                    status TEXT DEFAULT 'scheduled',
                    source TEXT DEFAULT '',
                    source_url TEXT DEFAULT '',
                    content_hash TEXT NOT NULL,
                    first_seen_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    is_new INTEGER DEFAULT 1
                );

                CREATE INDEX IF NOT EXISTS idx_events_sport ON events(sport);
                CREATE INDEX IF NOT EXISTS idx_events_start ON events(start_utc);

                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS users (
                    user_id TEXT PRIMARY KEY,
                    email TEXT UNIQUE NOT NULL,
                    name TEXT DEFAULT '',
                    access_token TEXT DEFAULT '',
                    refresh_token TEXT DEFAULT '',
                    expires_at REAL DEFAULT 0,
                    selected_calendar_id TEXT DEFAULT '',
                    selected_calendar_name TEXT DEFAULT '',
                    enabled_sports TEXT DEFAULT '["man_utd","pakistan_cricket","f1","ufc"]',
                    f1_include_sessions INTEGER DEFAULT 1,
                    reminder_minutes INTEGER DEFAULT 30,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS sessions (
                    token TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS user_sync_map (
                    user_id TEXT NOT NULL,
                    event_uid TEXT NOT NULL,
                    calendar_id TEXT NOT NULL,
                    google_event_id TEXT NOT NULL,
                    synced_hash TEXT NOT NULL,
                    synced_at TEXT NOT NULL,
                    PRIMARY KEY (user_id, event_uid, calendar_id)
                );

                CREATE TABLE IF NOT EXISTS oauth_states (
                    state TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS sync_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id TEXT DEFAULT '',
                    created_at TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    details TEXT DEFAULT ''
                );
                """
            )
            defaults = {
                "enabled_sports": json.dumps(["man_utd", "pakistan_cricket", "f1", "ufc"]),
                "f1_include_sessions": json.dumps(True),
                "auto_sync_hours": json.dumps(6),
                "sport_colors": json.dumps({
                    "man_utd": "11",
                    "pakistan_cricket": "10",
                    "f1": "6",
                    "ufc": "9",
                }),
            }
            for k, v in defaults.items():
                conn.execute(
                    "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                    (k, v),
                )
            conn.commit()
        finally:
            conn.close()


# ---- Global settings ----

def get_setting(key: str, default: Any = None) -> Any:
    with _lock:
        conn = get_conn()
        try:
            row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
            return json.loads(row["value"]) if row else default
        finally:
            conn.close()


def set_setting(key: str, value: Any) -> None:
    with _lock:
        conn = get_conn()
        try:
            conn.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, json.dumps(value)),
            )
            conn.commit()
        finally:
            conn.close()


# ---- OAuth states ----

def create_oauth_state() -> str:
    state = secrets.token_urlsafe(24)
    now = utc_now_iso()
    cutoff = (datetime.now(timezone.utc) - timedelta(minutes=30)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    with _lock:
        conn = get_conn()
        try:
            conn.execute("DELETE FROM oauth_states WHERE created_at < ?", (cutoff,))
            conn.execute("INSERT INTO oauth_states (state, created_at) VALUES (?, ?)", (state, now))
            conn.commit()
        finally:
            conn.close()
    return state


def consume_oauth_state(state: str) -> bool:
    if not state:
        return False
    with _lock:
        conn = get_conn()
        try:
            row = conn.execute("SELECT state FROM oauth_states WHERE state = ?", (state,)).fetchone()
            if not row:
                return False
            conn.execute("DELETE FROM oauth_states WHERE state = ?", (state,))
            conn.commit()
            return True
        finally:
            conn.close()


# ---- Users & sessions ----

def _row_to_user(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if not row:
        return None
    u = dict(row)
    u["f1_include_sessions"] = bool(u.get("f1_include_sessions", 1))
    try:
        u["enabled_sports"] = json.loads(u.get("enabled_sports") or "[]")
    except Exception:
        u["enabled_sports"] = ["man_utd", "pakistan_cricket", "f1", "ufc"]
    return u


def upsert_user(
    email: str,
    name: str,
    access_token: str,
    refresh_token: str,
    expires_at: float,
) -> dict[str, Any]:
    now = utc_now_iso()
    email_norm = email.strip().lower()
    with _lock:
        conn = get_conn()
        try:
            existing = conn.execute(
                "SELECT * FROM users WHERE email = ?", (email_norm,)
            ).fetchone()
            if existing:
                # Preserve existing refresh_token if Google didn't send a new one
                rt = refresh_token or existing["refresh_token"]
                conn.execute(
                    """
                    UPDATE users SET
                        name = ?, access_token = ?, refresh_token = ?,
                        expires_at = ?, updated_at = ?
                    WHERE user_id = ?
                    """,
                    (name or existing["name"], access_token, rt, expires_at, now, existing["user_id"]),
                )
                uid = existing["user_id"]
            else:
                uid = secrets.token_urlsafe(16)
                conn.execute(
                    """
                    INSERT INTO users (
                        user_id, email, name, access_token, refresh_token, expires_at,
                        selected_calendar_id, selected_calendar_name,
                        enabled_sports, f1_include_sessions, reminder_minutes,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, '', '', '["man_utd","pakistan_cricket","f1","ufc"]', 1, 30, ?, ?)
                    """,
                    (uid, email_norm, name, access_token, refresh_token, expires_at, now, now),
                )
            conn.commit()
            row = conn.execute("SELECT * FROM users WHERE user_id = ?", (uid,)).fetchone()
            return _row_to_user(row)  # type: ignore[return-value]
        finally:
            conn.close()


def get_user(user_id: str) -> dict[str, Any] | None:
    if not user_id:
        return None
    with _lock:
        conn = get_conn()
        try:
            row = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
            return _row_to_user(row)
        finally:
            conn.close()


def update_user(user_id: str, **fields: Any) -> dict[str, Any] | None:
    allowed = {
        "access_token",
        "refresh_token",
        "expires_at",
        "selected_calendar_id",
        "selected_calendar_name",
        "enabled_sports",
        "f1_include_sessions",
        "reminder_minutes",
        "name",
    }
    updates = {k: v for k, v in fields.items() if k in allowed}
    if not updates:
        return get_user(user_id)
    if "enabled_sports" in updates and isinstance(updates["enabled_sports"], list):
        updates["enabled_sports"] = json.dumps(updates["enabled_sports"])
    if "f1_include_sessions" in updates:
        updates["f1_include_sessions"] = 1 if updates["f1_include_sessions"] else 0
    updates["updated_at"] = utc_now_iso()

    set_sql = ", ".join(f"{k} = ?" for k in updates.keys())
    params = list(updates.values()) + [user_id]
    with _lock:
        conn = get_conn()
        try:
            conn.execute(f"UPDATE users SET {set_sql} WHERE user_id = ?", params)
            conn.commit()
            row = conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()
            return _row_to_user(row)
        finally:
            conn.close()


def list_syncable_users() -> list[dict[str, Any]]:
    with _lock:
        conn = get_conn()
        try:
            rows = conn.execute(
                "SELECT * FROM users WHERE selected_calendar_id != '' AND refresh_token != ''"
            ).fetchall()
            return [_row_to_user(r) for r in rows if r]  # type: ignore[misc]
        finally:
            conn.close()


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_session(user_id: str, days: int = 30) -> str:
    token = secrets.token_urlsafe(32)
    token_hash = _hash_token(token)
    now = utc_now_iso()
    exp = (datetime.now(timezone.utc) + timedelta(days=days)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    with _lock:
        conn = get_conn()
        try:
            conn.execute("DELETE FROM sessions WHERE expires_at < ?", (now,))
            conn.execute(
                "INSERT INTO sessions (token, user_id, created_at, expires_at) VALUES (?, ?, ?, ?)",
                (token_hash, user_id, now, exp),
            )
            conn.commit()
        finally:
            conn.close()
    return token


def get_session_user(token: str) -> dict[str, Any] | None:
    if not token:
        return None
    token_hash = _hash_token(token)
    now = utc_now_iso()
    with _lock:
        conn = get_conn()
        try:
            row = conn.execute(
                """
                SELECT u.* FROM sessions s
                JOIN users u ON u.user_id = s.user_id
                WHERE s.token = ? AND s.expires_at >= ?
                """,
                (token_hash, now),
            ).fetchone()
            return _row_to_user(row)
        finally:
            conn.close()


def delete_session(token: str) -> None:
    if not token:
        return
    token_hash = _hash_token(token)
    with _lock:
        conn = get_conn()
        try:
            conn.execute("DELETE FROM sessions WHERE token = ?", (token_hash,))
            conn.commit()
        finally:
            conn.close()


# ---- Logs ----

def log_sync(kind: str, summary: str, details: str = "", user_id: str = "") -> None:
    with _lock:
        conn = get_conn()
        try:
            conn.execute(
                "INSERT INTO sync_logs (user_id, created_at, kind, summary, details) VALUES (?, ?, ?, ?, ?)",
                (user_id, utc_now_iso(), kind, summary, details),
            )
            conn.execute(
                "DELETE FROM sync_logs WHERE id NOT IN ("
                "  SELECT id FROM sync_logs ORDER BY id DESC LIMIT 300"
                ")"
            )
            conn.commit()
        finally:
            conn.close()


def get_sync_logs(limit: int = 30, user_id: str = "") -> list[dict[str, Any]]:
    with _lock:
        conn = get_conn()
        try:
            if user_id:
                rows = conn.execute(
                    "SELECT id, created_at, kind, summary, details FROM sync_logs "
                    "WHERE user_id = '' OR user_id = ? ORDER BY id DESC LIMIT ?",
                    (user_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT id, created_at, kind, summary, details FROM sync_logs "
                    "WHERE user_id = '' ORDER BY id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()


# ---- Events ----

def upsert_events(events: list[dict[str, Any]]) -> dict[str, int]:
    """Insert new events or update existing ones if their content changed."""
    now = utc_now_iso()
    stats = {"added": 0, "updated": 0, "unchanged": 0}
    with _lock:
        conn = get_conn()
        try:
            for ev in events:
                uid = ev["uid"]
                h = compute_event_hash(ev)
                existing = conn.execute(
                    "SELECT content_hash FROM events WHERE uid = ?", (uid,)
                ).fetchone()
                if existing is None:
                    conn.execute(
                        """
                        INSERT INTO events (
                            uid, sport, title, subtitle, competition,
                            start_utc, end_utc, all_day, venue, description,
                            status, source, source_url, content_hash,
                            first_seen_at, updated_at, is_new
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
                        """,
                        (
                            uid,
                            ev["sport"],
                            ev["title"],
                            ev.get("subtitle", ""),
                            ev.get("competition", ""),
                            ev["start_utc"],
                            ev["end_utc"],
                            1 if ev.get("all_day") else 0,
                            ev.get("venue", ""),
                            ev.get("description", ""),
                            ev.get("status", "scheduled"),
                            ev.get("source", ""),
                            ev.get("source_url", ""),
                            h,
                            now,
                            now,
                        ),
                    )
                    stats["added"] += 1
                elif existing["content_hash"] != h:
                    conn.execute(
                        """
                        UPDATE events SET
                            sport = ?, title = ?, subtitle = ?, competition = ?,
                            start_utc = ?, end_utc = ?, all_day = ?, venue = ?,
                            description = ?, status = ?, source = ?, source_url = ?,
                            content_hash = ?, updated_at = ?, is_new = 0
                        WHERE uid = ?
                        """,
                        (
                            ev["sport"],
                            ev["title"],
                            ev.get("subtitle", ""),
                            ev.get("competition", ""),
                            ev["start_utc"],
                            ev["end_utc"],
                            1 if ev.get("all_day") else 0,
                            ev.get("venue", ""),
                            ev.get("description", ""),
                            ev.get("status", "scheduled"),
                            ev.get("source", ""),
                            ev.get("source_url", ""),
                            h,
                            now,
                            uid,
                        ),
                    )
                    stats["updated"] += 1
                else:
                    stats["unchanged"] += 1
            conn.commit()
        finally:
            conn.close()
    return stats


def list_events(
    sports: list[str] | None = None,
    include_past: bool = False,
    search: str = "",
    user_id: str = "",
    calendar_id: str = "",
    include_f1_sessions: bool = True,
) -> list[dict[str, Any]]:
    now_iso = utc_now_iso()
    clauses = []
    params: list[Any] = []

    if sports:
        placeholders = ",".join("?" for _ in sports)
        clauses.append(f"e.sport IN ({placeholders})")
        params.extend(sports)

    if not include_past:
        clauses.append("e.end_utc >= ?")
        params.append(now_iso)

    if not include_f1_sessions:
        clauses.append("(e.sport != 'f1' OR e.uid LIKE '%:race')")

    if search.strip():
        like = f"%{search.strip()}%"
        clauses.append(
            "(e.title LIKE ? OR e.competition LIKE ? OR e.venue LIKE ? OR e.subtitle LIKE ?)"
        )
        params.extend([like, like, like, like])

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""

    with _lock:
        conn = get_conn()
        try:
            if user_id and calendar_id:
                query = f"""
                    SELECT e.*, m.google_event_id, m.synced_hash, m.synced_at
                    FROM events e
                    LEFT JOIN user_sync_map m
                      ON m.user_id = ? AND m.event_uid = e.uid AND m.calendar_id = ?
                    {where_sql}
                    ORDER BY e.start_utc ASC
                """
                rows = conn.execute(query, [user_id, calendar_id] + params).fetchall()
            else:
                query = f"""
                    SELECT e.*, NULL AS google_event_id, NULL AS synced_hash, NULL AS synced_at
                    FROM events e
                    {where_sql}
                    ORDER BY e.start_utc ASC
                """
                rows = conn.execute(query, params).fetchall()

            results = []
            for r in rows:
                item = dict(r)
                item["all_day"] = bool(item["all_day"])
                item["is_new"] = bool(item["is_new"])
                if item["google_event_id"]:
                    item["sync_state"] = (
                        "synced"
                        if item["synced_hash"] == item["content_hash"]
                        else "needs_update"
                    )
                else:
                    item["sync_state"] = "pending"
                results.append(item)
            return results
        finally:
            conn.close()


def get_user_sync_entry(user_id: str, event_uid: str, calendar_id: str) -> dict[str, Any] | None:
    with _lock:
        conn = get_conn()
        try:
            row = conn.execute(
                "SELECT * FROM user_sync_map WHERE user_id = ? AND event_uid = ? AND calendar_id = ?",
                (user_id, event_uid, calendar_id),
            ).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()


def set_user_sync_entry(
    user_id: str,
    event_uid: str,
    calendar_id: str,
    google_event_id: str,
    synced_hash: str,
) -> None:
    with _lock:
        conn = get_conn()
        try:
            conn.execute(
                """
                INSERT INTO user_sync_map (user_id, event_uid, calendar_id, google_event_id, synced_hash, synced_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id, event_uid, calendar_id) DO UPDATE SET
                    google_event_id = excluded.google_event_id,
                    synced_hash = excluded.synced_hash,
                    synced_at = excluded.synced_at
                """,
                (user_id, event_uid, calendar_id, google_event_id, synced_hash, utc_now_iso()),
            )
            conn.commit()
        finally:
            conn.close()


def count_events_by_sport(include_past: bool = False, include_f1_sessions: bool = True) -> dict[str, int]:
    now_iso = utc_now_iso()
    clauses = []
    params: list[Any] = []
    if not include_past:
        clauses.append("end_utc >= ?")
        params.append(now_iso)
    if not include_f1_sessions:
        clauses.append("(sport != 'f1' OR uid LIKE '%:race')")
    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with _lock:
        conn = get_conn()
        try:
            rows = conn.execute(
                f"SELECT sport, COUNT(*) AS cnt FROM events {where_sql} GROUP BY sport",
                params,
            ).fetchall()
            return {r["sport"]: r["cnt"] for r in rows}
        finally:
            conn.close()
