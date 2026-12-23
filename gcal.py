"""Multi-user Google Calendar sync engine and iCalendar (.ics) generator."""

from __future__ import annotations

import json
import os
import time
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

import db
from fetchers import SPORT_META

DATA_DIR = Path(os.environ.get("SPORTS_CAL_DATA_DIR", str(Path(__file__).parent / "data")))
CREDS_PATH = DATA_DIR / "google_credentials.json"

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO_URL = "https://www.googleapis.com/oauth2/v2/userinfo"
GOOGLE_CAL_BASE = "https://www.googleapis.com/calendar/v3"
SCOPES = "openid email profile https://www.googleapis.com/auth/calendar"


def load_oauth_client() -> dict[str, str] | None:
    """Load OAuth client from environment variables (recommended) or local file."""
    env_id = (os.environ.get("GOOGLE_CLIENT_ID") or "").strip()
    env_secret = (os.environ.get("GOOGLE_CLIENT_SECRET") or "").strip()
    if env_id and env_secret:
        return {"client_id": env_id, "client_secret": env_secret}

    if CREDS_PATH.exists():
        try:
            data = json.loads(CREDS_PATH.read_text(encoding="utf-8"))
            block = data.get("web") or data.get("installed") or data
            cid = (block.get("client_id") or "").strip()
            sec = (block.get("client_secret") or "").strip()
            if cid and sec:
                return {"client_id": cid, "client_secret": sec}
        except Exception:
            pass
    return None


def is_configured() -> bool:
    return load_oauth_client() is not None


def build_auth_url(redirect_uri: str) -> str:
    client = load_oauth_client()
    if not client:
        raise ValueError(
            "Google Sign-In is not configured on this server yet. "
            "Set GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET environment variables."
        )
    state = db.create_oauth_state()
    params = {
        "client_id": client["client_id"],
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": SCOPES,
        "access_type": "offline",
        "prompt": "consent select_account",
        "state": state,
    }
    return f"{GOOGLE_AUTH_URL}?{urllib.parse.urlencode(params)}"


def exchange_code_for_user(code: str, state: str, redirect_uri: str) -> dict[str, Any]:
    if not db.consume_oauth_state(state):
        raise ValueError("Invalid or expired sign-in state. Please try again.")

    client = load_oauth_client()
    if not client:
        raise ValueError("Google Sign-In is not configured on this server.")

    r = requests.post(
        GOOGLE_TOKEN_URL,
        data={
            "code": code,
            "client_id": client["client_id"],
            "client_secret": client["client_secret"],
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
        },
        timeout=15,
    )
    if r.status_code != 200:
        raise RuntimeError(f"Google sign-in failed (HTTP {r.status_code}). Please try again.")

    token = r.json()
    access_token = token["access_token"]
    refresh_token = token.get("refresh_token", "")
    expires_at = time.time() + int(token.get("expires_in", 3600)) - 60

    email = ""
    name = ""
    try:
        ui = requests.get(
            GOOGLE_USERINFO_URL,
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=10,
        )
        if ui.status_code == 200:
            info = ui.json()
            email = info.get("email", "")
            name = info.get("name", "")
    except Exception:
        pass

    if not email:
        try:
            pr = requests.get(
                f"{GOOGLE_CAL_BASE}/calendars/primary",
                headers={"Authorization": f"Bearer {access_token}"},
                timeout=10,
            )
            if pr.status_code == 200:
                email = pr.json().get("id", "")
        except Exception:
            pass

    if not email:
        raise RuntimeError("Could not retrieve Google account email.")

    user = db.upsert_user(
        email=email,
        name=name,
        access_token=access_token,
        refresh_token=refresh_token,
        expires_at=expires_at,
    )
    db.log_sync("auth", f"Signed in with Google ({email})", user_id=user["user_id"])
    return user


def _get_valid_access_token(user: dict[str, Any]) -> str:
    if user.get("access_token") and time.time() < float(user.get("expires_at", 0)):
        return user["access_token"]

    refresh_token = user.get("refresh_token", "")
    client = load_oauth_client()
    if not refresh_token or not client:
        raise RuntimeError("Your Google session expired. Please sign in again.")

    r = requests.post(
        GOOGLE_TOKEN_URL,
        data={
            "refresh_token": refresh_token,
            "client_id": client["client_id"],
            "client_secret": client["client_secret"],
            "grant_type": "refresh_token",
        },
        timeout=15,
    )
    if r.status_code != 200:
        raise RuntimeError("Failed to refresh Google session. Please sign in again.")

    new_tok = r.json()
    new_access = new_tok["access_token"]
    new_exp = time.time() + int(new_tok.get("expires_in", 3600)) - 60
    updates: dict[str, Any] = {"access_token": new_access, "expires_at": new_exp}
    if new_tok.get("refresh_token"):
        updates["refresh_token"] = new_tok["refresh_token"]
    db.update_user(user["user_id"], **updates)
    return new_access


def _api_headers(user: dict[str, Any]) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {_get_valid_access_token(user)}",
        "Content-Type": "application/json",
    }


def list_calendars(user: dict[str, Any]) -> list[dict[str, Any]]:
    r = requests.get(
        f"{GOOGLE_CAL_BASE}/users/me/calendarList",
        headers=_api_headers(user),
        params={"minAccessRole": "writer", "showHidden": "false"},
        timeout=15,
    )
    if r.status_code != 200:
        raise RuntimeError(f"Failed to load calendars (HTTP {r.status_code}).")
    items = r.json().get("items", [])
    return [
        {
            "id": item["id"],
            "summary": item.get("summary", item["id"]),
            "primary": bool(item.get("primary", False)),
            "backgroundColor": item.get("backgroundColor", "#4285F4"),
            "accessRole": item.get("accessRole", ""),
            "timeZone": item.get("timeZone", "UTC"),
        }
        for item in items
    ]


def create_calendar(user: dict[str, Any], summary: str, description: str = "Synced by Sports Calendar") -> dict[str, Any]:
    r = requests.post(
        f"{GOOGLE_CAL_BASE}/calendars",
        headers=_api_headers(user),
        json={"summary": summary.strip(), "description": description},
        timeout=15,
    )
    if r.status_code not in (200, 201):
        raise RuntimeError(f"Failed to create calendar (HTTP {r.status_code}).")
    item = r.json()
    db.log_sync("calendar", f"Created calendar: {item.get('summary')}", user_id=user["user_id"])
    return {
        "id": item["id"],
        "summary": item.get("summary", summary),
        "primary": False,
        "backgroundColor": "#10b981",
        "accessRole": "owner",
        "timeZone": item.get("timeZone", "UTC"),
    }


def _to_google_event_body(
    ev: dict[str, Any],
    sport_colors: dict[str, str],
    reminder_minutes: int,
) -> dict[str, Any]:
    sport_meta = SPORT_META.get(ev["sport"], {})
    prefix = sport_meta.get("short", ev["sport"])
    summary = f"[{prefix}] {ev['title']}"

    if ev.get("status") == "cancelled":
        summary = f"CANCELLED: {summary}"
    elif ev.get("status") == "postponed":
        summary = f"POSTPONED: {summary}"

    desc_lines = []
    if ev.get("description"):
        desc_lines.append(ev["description"])
    if ev.get("source_url"):
        desc_lines.append(f"\nMore info: {ev['source_url']}")
    desc_lines.append(f"\nAuto-synced by Sports Calendar ({ev.get('source', 'Live Feed')})")

    body: dict[str, Any] = {
        "summary": summary,
        "description": "\n".join(desc_lines).strip(),
        "location": ev.get("venue", ""),
        "start": {"dateTime": ev["start_utc"], "timeZone": "UTC"},
        "end": {"dateTime": ev["end_utc"], "timeZone": "UTC"},
        "extendedProperties": {
            "private": {
                "sports_cal_uid": ev["uid"],
                "sports_cal_sport": ev["sport"],
            }
        },
        "reminders": {
            "useDefault": False,
            "overrides": (
                [{"method": "popup", "minutes": int(reminder_minutes)}]
                if int(reminder_minutes) > 0
                else []
            ),
        },
    }

    color_id = sport_colors.get(ev["sport"]) or sport_meta.get("gcal_color")
    if color_id:
        body["colorId"] = str(color_id)
    return body


def _find_existing_google_event_id(cal_id_enc: str, uid: str, headers: dict[str, str]) -> str | None:
    try:
        r = requests.get(
            f"{GOOGLE_CAL_BASE}/calendars/{cal_id_enc}/events",
            headers=headers,
            params={"privateExtendedProperty": f"sports_cal_uid={uid}", "maxResults": 1},
            timeout=10,
        )
        if r.status_code == 200:
            items = r.json().get("items", [])
            if items:
                return items[0]["id"]
    except Exception:
        pass
    return None


def sync_to_google_calendar(user: dict[str, Any], calendar_id: str | None = None) -> dict[str, Any]:
    """Create new events and update changed events on this user's selected Google Calendar."""
    target_cal = (calendar_id or user.get("selected_calendar_id") or "").strip()
    if not target_cal:
        raise ValueError("Please pick a Google Calendar to sync to first.")

    user_id = user["user_id"]
    enabled = user.get("enabled_sports") or list(SPORT_META.keys())
    include_f1_sessions = bool(user.get("f1_include_sessions", True))
    reminder_minutes = int(user.get("reminder_minutes", 30))
    sport_colors = db.get_setting("sport_colors", {})

    events = db.list_events(
        sports=enabled,
        include_past=False,
        user_id=user_id,
        calendar_id=target_cal,
        include_f1_sessions=include_f1_sessions,
    )

    headers = _api_headers(user)
    cal_id_enc = urllib.parse.quote(target_cal, safe="")

    created = 0
    updated = 0
    skipped = 0
    errors: list[str] = []

    for ev in events:
        uid = ev["uid"]
        content_hash = ev["content_hash"]
        existing = db.get_user_sync_entry(user_id, uid, target_cal)
        body = _to_google_event_body(ev, sport_colors, reminder_minutes)

        try:
            if existing and existing["synced_hash"] == content_hash:
                skipped += 1
                continue

            if existing:
                ev_id_enc = urllib.parse.quote(existing["google_event_id"], safe="")
                r = requests.patch(
                    f"{GOOGLE_CAL_BASE}/calendars/{cal_id_enc}/events/{ev_id_enc}",
                    headers=headers,
                    json=body,
                    timeout=15,
                )
                if r.status_code == 404:
                    existing = None
                elif r.status_code not in (200, 201):
                    errors.append(f"{ev['title']}: HTTP {r.status_code}")
                    continue
                else:
                    db.set_user_sync_entry(user_id, uid, target_cal, existing["google_event_id"], content_hash)
                    updated += 1
                    continue

            remote_id = _find_existing_google_event_id(cal_id_enc, uid, headers)
            if remote_id:
                ev_id_enc = urllib.parse.quote(remote_id, safe="")
                r = requests.patch(
                    f"{GOOGLE_CAL_BASE}/calendars/{cal_id_enc}/events/{ev_id_enc}",
                    headers=headers,
                    json=body,
                    timeout=15,
                )
                if r.status_code in (200, 201):
                    db.set_user_sync_entry(user_id, uid, target_cal, remote_id, content_hash)
                    updated += 1
                    continue

            r = requests.post(
                f"{GOOGLE_CAL_BASE}/calendars/{cal_id_enc}/events",
                headers=headers,
                json=body,
                timeout=15,
            )
            if r.status_code in (200, 201):
                new_id = r.json()["id"]
                db.set_user_sync_entry(user_id, uid, target_cal, new_id, content_hash)
                created += 1
            else:
                errors.append(f"{ev['title']}: HTTP {r.status_code}")
        except Exception as exc:
            errors.append(f"{ev['title']}: {exc}")

    cal_name = user.get("selected_calendar_name") or target_cal
    summary = f"Synced to {cal_name}: {created} added, {updated} updated, {skipped} unchanged"
    if errors:
        summary += f", {len(errors)} errors"
    db.log_sync("google_sync", summary, "\n".join(errors[:10]), user_id=user_id)

    return {
        "calendar_id": target_cal,
        "calendar_name": cal_name,
        "created": created,
        "updated": updated,
        "skipped": skipped,
        "errors": errors,
        "total": len(events),
    }


def sync_all_connected_users() -> dict[str, Any]:
    """Background helper: sync all users who have signed in and picked a calendar."""
    users = db.list_syncable_users()
    ok = 0
    failed = 0
    for u in users:
        try:
            sync_to_google_calendar(u)
            ok += 1
        except Exception as exc:
            failed += 1
            db.log_sync("error", f"Auto-sync failed: {exc}", user_id=u["user_id"])
    return {"users": len(users), "ok": ok, "failed": failed}


def _ics_escape(text: str) -> str:
    return (
        (text or "")
        .replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\r\n", "\\n")
        .replace("\r", "\\n")
        .replace("\n", "\\n")
    )


def _ics_dt(iso_utc: str) -> str:
    dt = datetime.fromisoformat(iso_utc.replace("Z", "+00:00")).astimezone(timezone.utc)
    return dt.strftime("%Y%m%dT%H%M%SZ")


def build_ics(sports: list[str] | None = None, include_f1_sessions: bool = True) -> str:
    """Generate a standards-compliant RFC 5545 iCalendar (.ics) feed."""
    events = db.list_events(
        sports=sports,
        include_past=False,
        include_f1_sessions=include_f1_sessions,
    )
    now_stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    cal_name = "Sports Calendar"
    if sports and len(sports) == 1:
        meta = SPORT_META.get(sports[0], {})
        if meta.get("name"):
            cal_name = f"{meta['name']} Schedule"

    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Sports Calendar Sync//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        f"X-WR-CALNAME:{_ics_escape(cal_name)}",
        "X-WR-TIMEZONE:UTC",
        "REFRESH-INTERVAL;VALUE=DURATION:PT6H",
        "X-PUBLISHED-TTL:PT6H",
    ]

    for ev in events:
        meta = SPORT_META.get(ev["sport"], {})
        prefix = meta.get("short", ev["sport"])
        summary = f"[{prefix}] {ev['title']}"
        if ev.get("status") == "cancelled":
            summary = f"CANCELLED: {summary}"
        elif ev.get("status") == "postponed":
            summary = f"POSTPONED: {summary}"

        uid = f"{ev['uid']}@sportscal.app"
        desc = ev.get("description", "")
        if ev.get("source_url"):
            desc = f"{desc}\n{ev['source_url']}" if desc else ev["source_url"]

        lines.extend(
            [
                "BEGIN:VEVENT",
                f"UID:{_ics_escape(uid)}",
                f"DTSTAMP:{now_stamp}",
                f"DTSTART:{_ics_dt(ev['start_utc'])}",
                f"DTEND:{_ics_dt(ev['end_utc'])}",
                f"SUMMARY:{_ics_escape(summary)}",
                f"DESCRIPTION:{_ics_escape(desc)}",
                f"LOCATION:{_ics_escape(ev.get('venue', ''))}",
                f"CATEGORIES:{_ics_escape(meta.get('name', ev['sport']))}",
                "STATUS:CANCELLED" if ev.get("status") == "cancelled" else "STATUS:CONFIRMED",
                "END:VEVENT",
            ]
        )

    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"
