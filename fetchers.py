"""Live schedule fetchers for Man Utd, Pakistan Cricket, F1, and UFC.

Uses cloud-friendly public sources (GitHub raw JSON/ICS, fixtur.es, Cricbuzz)
so deployments on Railway/Render/Fly.io never hit datacenter IP blocks.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any

import requests

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json,text/calendar,text/html;q=0.9,*/*;q=0.8",
}

TIMEOUT = 15

SPORT_META = {
    "man_utd": {
        "name": "Manchester United",
        "short": "Man Utd",
        "category": "Football",
        "color": "#DA291C",
        "gcal_color": "11",
    },
    "pakistan_cricket": {
        "name": "Pakistan Cricket",
        "short": "Pakistan",
        "category": "Cricket",
        "color": "#016D3C",
        "gcal_color": "10",
    },
    "f1": {
        "name": "Formula 1",
        "short": "F1",
        "category": "Motorsport",
        "color": "#E10600",
        "gcal_color": "6",
    },
    "ufc": {
        "name": "UFC",
        "short": "UFC",
        "category": "MMA",
        "color": "#2563EB",
        "gcal_color": "9",
    },
}


def _to_iso_utc(dt_str: str) -> str:
    s = dt_str.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _add_hours_iso(start_iso: str, hours: float) -> str:
    dt = datetime.fromisoformat(start_iso.replace("Z", "+00:00"))
    return (dt + timedelta(hours=hours)).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _ms_to_iso_utc(ms: int | str) -> str:
    dt = datetime.fromtimestamp(int(ms) / 1000.0, tz=timezone.utc)
    return dt.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _ics_unescape(val: str) -> str:
    return (
        val.replace("\\n", "\n")
        .replace("\\N", "\n")
        .replace("\\,", ",")
        .replace("\\;", ";")
        .replace("\\\\", "\\")
    )


def _parse_ics_datetime(raw: str) -> tuple[str | None, bool]:
    """Parse ICS DTSTART/DTEND value -> (iso_utc, is_all_day)."""
    s = raw.strip()
    if re.fullmatch(r"\d{8}", s):
        dt = datetime.strptime(s, "%Y%m%d").replace(tzinfo=timezone.utc)
        return dt.isoformat().replace("+00:00", "Z"), True
    if re.fullmatch(r"\d{8}T\d{6}Z", s):
        dt = datetime.strptime(s, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        return dt.isoformat().replace("+00:00", "Z"), False
    if re.fullmatch(r"\d{8}T\d{6}", s):
        dt = datetime.strptime(s, "%Y%m%dT%H%M%S").replace(tzinfo=timezone.utc)
        return dt.isoformat().replace("+00:00", "Z"), False
    return None, False


def _parse_ics_events(ics_text: str) -> list[dict[str, str]]:
    """Minimal RFC 5545 VEVENT parser with line unfolding."""
    # Unfold CRLF/LF + space/tab continuation lines
    raw_lines = ics_text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    lines: list[str] = []
    for ln in raw_lines:
        if ln.startswith((" ", "\t")) and lines:
            lines[-1] += ln[1:]
        else:
            lines.append(ln)

    events: list[dict[str, str]] = []
    cur: dict[str, str] | None = None
    for ln in lines:
        if ln == "BEGIN:VEVENT":
            cur = {}
        elif ln == "END:VEVENT":
            if cur is not None:
                events.append(cur)
                cur = None
        elif cur is not None and ":" in ln:
            key_part, val = ln.split(":", 1)
            key = key_part.split(";", 1)[0].upper()
            cur[key] = _ics_unescape(val)
    return events


def _short_id(raw: str) -> str:
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]


def fetch_man_utd() -> list[dict[str, Any]]:
    """Fetch upcoming Manchester United fixtures via fixtur.es public ICS feed."""
    now = datetime.now(timezone.utc)
    cutoff_iso = (now - timedelta(days=1)).replace(microsecond=0).isoformat().replace("+00:00", "Z")

    r = requests.get("https://ics.fixtur.es/v2/manchester-united.ics", headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    vevents = _parse_ics_events(r.text)

    events: list[dict[str, Any]] = []
    seen: set[str] = set()

    for ve in vevents:
        start_raw = ve.get("DTSTART", "")
        start_utc, all_day = _parse_ics_datetime(start_raw)
        if not start_utc or start_utc < cutoff_iso:
            continue

        end_raw = ve.get("DTEND", "")
        end_utc, _ = _parse_ics_datetime(end_raw) if end_raw else (None, False)
        if not end_utc or end_utc <= start_utc:
            end_utc = _add_hours_iso(start_utc, 2.0)

        raw_uid = ve.get("UID") or f"{start_utc}:{ve.get('SUMMARY', '')}"
        uid = f"man_utd:{_short_id(raw_uid)}"
        if uid in seen:
            continue
        seen.add(uid)

        title = (ve.get("SUMMARY") or "Manchester United Match").strip()
        # Normalize "Team A - Team B" -> "Team A vs Team B"
        if " - " in title:
            title = title.replace(" - ", " vs ", 1)

        venue = (ve.get("LOCATION") or "").strip()
        desc = (ve.get("DESCRIPTION") or "").strip()
        # Clean promotional footer from fixtur.es description
        desc_lines = [
            ln for ln in desc.splitlines()
            if "fixtur.es" not in ln.lower() and "buy me a coffee" not in ln.lower()
        ]
        clean_desc = "\n".join(desc_lines).strip() or title

        status = "scheduled"
        st_raw = (ve.get("STATUS") or "").upper()
        if st_raw == "CANCELLED":
            status = "cancelled"
        elif "postponed" in title.lower():
            status = "postponed"

        events.append(
            {
                "uid": uid,
                "sport": "man_utd",
                "title": title,
                "subtitle": "Football",
                "competition": "Manchester United Fixture",
                "start_utc": start_utc,
                "end_utc": end_utc,
                "all_day": all_day,
                "venue": venue,
                "description": clean_desc,
                "status": status,
                "source": "fixtur.es",
                "source_url": "https://fixtur.es/en/team/manchester-united",
            }
        )

    return events


def _extract_balanced_json(text: str, start_idx: int) -> str | None:
    if start_idx < 0 or start_idx >= len(text):
        return None
    opener = text[start_idx]
    closer = "}" if opener == "{" else "]"
    depth = 0
    in_str = False
    escape = False
    for i in range(start_idx, len(text)):
        ch = text[i]
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
        else:
            if ch == '"':
                in_str = True
            elif ch == opener:
                depth += 1
            elif ch == closer:
                depth -= 1
                if depth == 0:
                    return text[start_idx : i + 1]
    return None


def fetch_pakistan_cricket() -> list[dict[str, Any]]:
    """Fetch upcoming Pakistan international cricket matches from Cricbuzz."""
    url = "https://www.cricbuzz.com/cricket-team/pakistan/3/schedule"
    r = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    unescaped = r.text.replace('\\"', '"').replace("\\\\", "\\")

    events: list[dict[str, Any]] = []
    seen: set[str] = set()

    for m in re.finditer(r'"matchInfo"\s*:\s*\{', unescaped):
        brace_start = unescaped.find("{", m.start())
        snippet = _extract_balanced_json(unescaped, brace_start)
        if not snippet:
            continue
        try:
            info = json.loads(snippet)
        except Exception:
            continue

        mid = str(info.get("matchId", ""))
        if not mid or mid in seen:
            continue

        t1 = info.get("team1") or {}
        t2 = info.get("team2") or {}
        t1_name = t1.get("teamName", "")
        t2_name = t2.get("teamName", "")
        if "pakistan" not in t1_name.lower() and "pakistan" not in t2_name.lower():
            continue

        start_ms = info.get("startDate")
        if not start_ms:
            continue
        try:
            start_utc = _ms_to_iso_utc(start_ms)
        except Exception:
            continue

        match_format = (info.get("matchFormat") or "").upper()
        end_ms = info.get("endDate")
        hrs = 8.0 if match_format == "ODI" else (4.0 if "T20" in match_format else 8.0)
        if end_ms:
            try:
                end_utc = _ms_to_iso_utc(end_ms)
                if end_utc <= start_utc:
                    end_utc = _add_hours_iso(start_utc, hrs)
            except Exception:
                end_utc = _add_hours_iso(start_utc, hrs)
        else:
            end_utc = _add_hours_iso(start_utc, hrs)

        match_desc = info.get("matchDesc") or ""
        series_name = info.get("seriesName") or "International Cricket"
        venue_info = info.get("venueInfo") or {}
        venue = ", ".join(p for p in [venue_info.get("ground", ""), venue_info.get("city", "")] if p)

        title = f"{t1_name} vs {t2_name}"
        if match_desc:
            title = f"{title} — {match_desc}"

        state_raw = (info.get("state") or "").lower()
        if "complete" in state_raw:
            status = "completed"
        elif "progress" in state_raw or "live" in state_raw:
            status = "live"
        elif "abandon" in state_raw or "cancel" in state_raw:
            status = "cancelled"
        else:
            status = "scheduled"

        seen.add(mid)
        events.append(
            {
                "uid": f"pakistan_cricket:{mid}",
                "sport": "pakistan_cricket",
                "title": title,
                "subtitle": match_format or "Match",
                "competition": series_name,
                "start_utc": start_utc,
                "end_utc": end_utc,
                "all_day": False,
                "venue": venue,
                "description": (
                    f"{series_name}\n"
                    f"Format: {match_format or 'International'}\n"
                    f"Status: {info.get('status', 'Scheduled')}"
                    + (f"\nVenue: {venue}" if venue else "")
                ),
                "status": status,
                "source": "Cricbuzz",
                "source_url": f"https://www.cricbuzz.com/live-cricket-scores/{mid}",
            }
        )

    return events


def fetch_f1(include_sessions: bool = True) -> list[dict[str, Any]]:
    """Fetch F1 calendar via sportstimes/f1 GitHub JSON (cloud-friendly, full session times)."""
    now = datetime.now(timezone.utc)
    years = [now.year, now.year + 1]
    events: list[dict[str, Any]] = []
    seen: set[str] = set()

    session_labels = {
        "fp1": ("Practice 1", 1.0),
        "fp2": ("Practice 2", 1.0),
        "fp3": ("Practice 3", 1.0),
        "sprintQualifying": ("Sprint Qualifying", 1.0),
        "sprint": ("Sprint Race", 1.0),
        "qualifying": ("Qualifying", 1.25),
        "gp": ("Race", 2.0),
    }

    for year in years:
        url = f"https://raw.githubusercontent.com/sportstimes/f1/main/_db/f1/{year}.json"
        try:
            r = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
            if r.status_code != 200:
                continue
            data = r.json()
        except Exception:
            continue

        for race in data.get("races", []):
            rd = race.get("round", "")
            slug = race.get("slug") or f"round-{rd}"
            raw_name = race.get("name") or f"Round {rd}"
            gp_name = raw_name if "grand prix" in raw_name.lower() else f"{raw_name} Grand Prix"
            venue = (race.get("location") or "").strip()
            sessions = race.get("sessions") or {}
            canceled = bool(race.get("canceled", False))
            status = "cancelled" if canceled else "scheduled"

            for s_key, s_dt in sessions.items():
                if not s_dt:
                    continue
                if not include_sessions and s_key != "gp":
                    continue
                label, dur_hrs = session_labels.get(s_key, (s_key.title(), 1.25))
                start_utc = _to_iso_utc(s_dt)
                end_utc = _add_hours_iso(start_utc, dur_hrs)
                # Keep ":race" suffix for main race so UI/filter can toggle sessions cleanly
                uid_suffix = "race" if s_key == "gp" else s_key
                uid = f"f1:{year}:{slug}:{uid_suffix}"
                if uid in seen:
                    continue
                seen.add(uid)

                events.append(
                    {
                        "uid": uid,
                        "sport": "f1",
                        "title": f"{gp_name} — {label}",
                        "subtitle": f"Round {rd} · {label}",
                        "competition": f"Formula 1 {year}",
                        "start_utc": start_utc,
                        "end_utc": end_utc,
                        "all_day": False,
                        "venue": venue,
                        "description": (
                            f"Formula 1 {year} (Round {rd})\n"
                            f"{gp_name} — {label}"
                            + (f"\nLocation: {venue}" if venue else "")
                        ),
                        "status": status,
                        "source": "F1 Calendar",
                        "source_url": "https://f1calendar.com/",
                    }
                )

    return events


def fetch_ufc() -> list[dict[str, Any]]:
    """Fetch upcoming UFC events via clarencechaan/ufc-cal GitHub ICS (includes full fight cards)."""
    now = datetime.now(timezone.utc)
    cutoff_iso = (now - timedelta(days=1)).replace(microsecond=0).isoformat().replace("+00:00", "Z")

    r = requests.get("https://raw.githubusercontent.com/clarencechaan/ufc-cal/ics/UFC.ics", headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    vevents = _parse_ics_events(r.text)

    events: list[dict[str, Any]] = []
    seen: set[str] = set()

    for ve in vevents:
        start_raw = ve.get("DTSTART", "")
        start_utc, all_day = _parse_ics_datetime(start_raw)
        if not start_utc or start_utc < cutoff_iso:
            continue

        end_raw = ve.get("DTEND", "")
        end_utc, _ = _parse_ics_datetime(end_raw) if end_raw else (None, False)
        if not end_utc or end_utc <= start_utc:
            end_utc = _add_hours_iso(start_utc, 4.0)

        raw_uid = ve.get("UID") or f"{start_utc}:{ve.get('SUMMARY', '')}"
        uid = f"ufc:{_short_id(raw_uid)}"
        if uid in seen:
            continue
        seen.add(uid)

        title = (ve.get("SUMMARY") or "UFC Event").strip()
        is_ppv = bool(re.match(r"^UFC\s+\d+", title, re.IGNORECASE))
        competition = "UFC PPV" if is_ppv else "UFC Fight Night"
        venue = (ve.get("LOCATION") or "").strip()
        desc = (ve.get("DESCRIPTION") or "").strip()
        source_url = raw_uid if raw_uid.startswith("http") else "https://www.ufc.com/events"

        events.append(
            {
                "uid": uid,
                "sport": "ufc",
                "title": title,
                "subtitle": competition,
                "competition": competition,
                "start_utc": start_utc,
                "end_utc": end_utc,
                "all_day": all_day,
                "venue": venue,
                "description": desc or title,
                "status": "cancelled" if (ve.get("STATUS") or "").upper() == "CANCELLED" else "scheduled",
                "source": "UFC Calendar",
                "source_url": source_url,
            }
        )

    return events


def fetch_all(
    enabled_sports: list[str] | None = None,
    f1_include_sessions: bool = True,
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    targets = enabled_sports or list(SPORT_META.keys())
    all_events: list[dict[str, Any]] = []
    report: dict[str, dict[str, Any]] = {}

    dispatch = {
        "man_utd": fetch_man_utd,
        "pakistan_cricket": fetch_pakistan_cricket,
        "f1": lambda: fetch_f1(include_sessions=f1_include_sessions),
        "ufc": fetch_ufc,
    }

    for sport in targets:
        fn = dispatch.get(sport)
        if not fn:
            continue
        try:
            evs = fn()
            all_events.extend(evs)
            report[sport] = {"ok": True, "count": len(evs), "error": ""}
        except Exception as exc:
            report[sport] = {"ok": False, "count": 0, "error": str(exc)}

    return all_events, report
