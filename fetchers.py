"""Live schedule fetchers for Man Utd, Pakistan Cricket, F1, and UFC."""

from __future__ import annotations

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
    "Accept": "application/json,text/html;q=0.9,*/*;q=0.8",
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
    """Normalize ISO timestamp string to YYYY-MM-DDTHH:MM:SSZ."""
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


def _map_espn_status(status_obj: dict[str, Any] | None) -> str:
    if not status_obj:
        return "scheduled"
    st = status_obj.get("type", {}) or {}
    state = (st.get("state") or "").lower()
    name = (st.get("name") or "").lower()
    if "postponed" in name:
        return "postponed"
    if "canceled" in name or "cancelled" in name:
        return "cancelled"
    if state == "in":
        return "live"
    if state == "post":
        return "completed"
    return "scheduled"


def fetch_man_utd() -> list[dict[str, Any]]:
    """Fetch upcoming Manchester United fixtures across major competitions via ESPN."""
    leagues = [
        ("eng.1", "Premier League"),
        ("eng.fa", "FA Cup"),
        ("eng.league_cup", "EFL Cup"),
        ("uefa.champions", "UEFA Champions League"),
        ("uefa.europa", "UEFA Europa League"),
        ("uefa.europa.conf", "UEFA Conference League"),
    ]
    seen: set[str] = set()
    events: list[dict[str, Any]] = []

    for slug, fallback_comp in leagues:
        url = f"https://site.api.espn.com/apis/site/v2/sports/soccer/{slug}/teams/360/schedule?fixture=true"
        try:
            r = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
            if r.status_code != 200:
                continue
            data = r.json()
        except Exception:
            continue

        for ev in data.get("events", []):
            eid = str(ev.get("id", ""))
            if not eid or eid in seen:
                continue
            seen.add(eid)

            date_raw = ev.get("date")
            if not date_raw:
                continue
            start_utc = _to_iso_utc(date_raw)
            end_utc = _add_hours_iso(start_utc, 2.0)

            comp_info = (ev.get("competitions") or [{}])[0]
            venue_obj = comp_info.get("venue") or {}
            venue_parts = [
                venue_obj.get("fullName", ""),
                (venue_obj.get("address") or {}).get("city", ""),
            ]
            venue = ", ".join(p for p in venue_parts if p)

            # Build clear match title: Home vs Away
            competitors = comp_info.get("competitors") or []
            home = next((c for c in competitors if c.get("homeAway") == "home"), None)
            away = next((c for c in competitors if c.get("homeAway") == "away"), None)
            if home and away:
                h_name = (home.get("team") or {}).get("displayName", "Home")
                a_name = (away.get("team") or {}).get("displayName", "Away")
                title = f"{h_name} vs {a_name}"
                is_home = str((home.get("team") or {}).get("id", "")) == "360"
                subtitle = "Home" if is_home else "Away"
            else:
                title = ev.get("name") or "Manchester United Match"
                subtitle = ""

            league_obj = ev.get("league") or {}
            competition = league_obj.get("name") or fallback_comp
            status = _map_espn_status(comp_info.get("status") or ev.get("status"))
            link = ""
            for l in ev.get("links", []):
                if l.get("href"):
                    link = l["href"]
                    break

            events.append(
                {
                    "uid": f"man_utd:{eid}",
                    "sport": "man_utd",
                    "title": title,
                    "subtitle": subtitle,
                    "competition": competition,
                    "start_utc": start_utc,
                    "end_utc": end_utc,
                    "all_day": False,
                    "venue": venue,
                    "description": f"{competition}\n{title}" + (f"\nVenue: {venue}" if venue else ""),
                    "status": status,
                    "source": "ESPN",
                    "source_url": link,
                }
            )

    return events


def _extract_balanced_json(text: str, start_idx: int) -> str | None:
    """Extract a balanced JSON object/array starting at start_idx."""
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
    """Fetch upcoming Pakistan international cricket matches from Cricbuzz schedule payload."""
    url = "https://www.cricbuzz.com/cricket-team/pakistan/3/schedule"
    r = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    raw = r.text

    # Unescape Next.js RSC payload fragments where matchDetailsMap is embedded
    unescaped = raw.replace('\\"', '"').replace("\\\\", "\\")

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
        if end_ms:
            try:
                end_utc = _ms_to_iso_utc(end_ms)
                # Sanity check: ensure end is after start
                if end_utc <= start_utc:
                    raise ValueError("end <= start")
            except Exception:
                hrs = 8.0 if match_format == "ODI" else (4.0 if "T20" in match_format else 8.0)
                end_utc = _add_hours_iso(start_utc, hrs)
        else:
            hrs = 8.0 if match_format == "ODI" else (4.0 if "T20" in match_format else 8.0)
            end_utc = _add_hours_iso(start_utc, hrs)

        match_desc = info.get("matchDesc") or ""
        series_name = info.get("seriesName") or "International Cricket"
        venue_info = info.get("venueInfo") or {}
        venue_parts = [venue_info.get("ground", ""), venue_info.get("city", "")]
        venue = ", ".join(p for p in venue_parts if p)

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
    """Fetch F1 race calendar for current & next year via ESPN (supplemented by Jolpica)."""
    now = datetime.now(timezone.utc)
    years = [now.year, now.year + 1]
    events: list[dict[str, Any]] = []
    seen: set[str] = set()

    for year in years:
        # 1. Try ESPN F1 calendar
        espn_url = f"https://site.api.espn.com/apis/site/v2/sports/racing/f1/scoreboard?dates={year}"
        try:
            r = requests.get(espn_url, headers=HEADERS, timeout=TIMEOUT)
            if r.status_code == 200:
                data = r.json()
                for ev in data.get("events", []):
                    eid = str(ev.get("id", ""))
                    if not eid:
                        continue
                    gp_name = ev.get("name") or ev.get("shortName") or f"F1 Grand Prix {year}"
                    circuit_info = ev.get("circuit") or {}
                    venue_parts = [
                        circuit_info.get("fullName", ""),
                        (circuit_info.get("address") or {}).get("city", ""),
                        (circuit_info.get("address") or {}).get("country", ""),
                    ]
                    venue = ", ".join(p for p in venue_parts if p)

                    session_label_map = {
                        "FP1": "Practice 1",
                        "FP2": "Practice 2",
                        "FP3": "Practice 3",
                        "SS": "Sprint Qualifying",
                        "SQ": "Sprint Qualifying",
                        "SR": "Sprint Race",
                        "SPR": "Sprint Race",
                        "QUAL": "Qualifying",
                        "RACE": "Race",
                    }
                    competitions = ev.get("competitions") or []
                    race_comp = None
                    session_comps: list[tuple[dict[str, Any], str]] = []
                    for c in competitions:
                        ctype = ((c.get("type") or {}).get("abbreviation") or "").upper()
                        cname = ((c.get("type") or {}).get("text") or "").lower()
                        label = session_label_map.get(ctype) or (c.get("type") or {}).get("text") or ctype
                        if ctype == "RACE" or "race" in cname and ctype not in ("SR", "SPR"):
                            race_comp = c
                        elif ctype in session_label_map or any(
                            k in cname for k in ("qualifying", "sprint", "practice")
                        ):
                            session_comps.append((c, label or "Session"))

                    if include_sessions and session_comps:
                        for sc, st_label in session_comps:
                            sc_id = str(sc.get("id", ""))
                            sc_date = sc.get("date")
                            if not sc_date:
                                continue
                            uid = f"f1:{eid}:{sc_id}"
                            if uid in seen:
                                continue
                            seen.add(uid)
                            start_utc = _to_iso_utc(sc_date)
                            end_utc = _add_hours_iso(start_utc, 1.0 if "practice" in st_label.lower() else 1.25)
                            events.append(
                                {
                                    "uid": uid,
                                    "sport": "f1",
                                    "title": f"{gp_name} — {st_label}",
                                    "subtitle": st_label,
                                    "competition": f"Formula 1 {year}",
                                    "start_utc": start_utc,
                                    "end_utc": end_utc,
                                    "all_day": False,
                                    "venue": venue,
                                    "description": f"Formula 1 {year}\n{gp_name} ({st_label})" + (f"\nCircuit: {venue}" if venue else ""),
                                    "status": _map_espn_status(sc.get("status")),
                                    "source": "ESPN",
                                    "source_url": f"https://www.espn.com/f1/race/_/id/{eid}",
                                }
                            )

                    # Main Race (or weekend event if no separate race session)
                    target = race_comp or ev
                    race_date = target.get("date") or ev.get("date")
                    if not race_date:
                        continue
                    uid = f"f1:{eid}:race"
                    if uid in seen:
                        continue
                    seen.add(uid)
                    start_utc = _to_iso_utc(race_date)
                    end_utc = _add_hours_iso(start_utc, 2.0)
                    label = "Race" if race_comp else "Grand Prix Weekend"
                    events.append(
                        {
                            "uid": uid,
                            "sport": "f1",
                            "title": f"{gp_name}" + (" — Race" if race_comp else ""),
                            "subtitle": label,
                            "competition": f"Formula 1 {year}",
                            "start_utc": start_utc,
                            "end_utc": end_utc,
                            "all_day": False,
                            "venue": venue,
                            "description": f"Formula 1 {year}\n{gp_name} ({label})" + (f"\nCircuit: {venue}" if venue else ""),
                            "status": _map_espn_status(target.get("status") or ev.get("status")),
                            "source": "ESPN",
                            "source_url": f"https://www.espn.com/f1/race/_/id/{eid}",
                        }
                    )
        except Exception:
            pass

        # 2. If ESPN had no events for this year, fall back to Jolpica/Ergast
        if not any(e["competition"] == f"Formula 1 {year}" for e in events):
            try:
                jurl = f"https://api.jolpi.ca/ergast/f1/{year}.json"
                r = requests.get(jurl, headers=HEADERS, timeout=TIMEOUT)
                if r.status_code == 200:
                    races = r.json().get("MRData", {}).get("RaceTable", {}).get("Races", [])
                    for rc in races:
                        rd = rc.get("round", "")
                        name = rc.get("raceName", f"F1 Round {rd}")
                        date_str = rc.get("date")
                        time_str = rc.get("time") or "14:00:00Z"
                        if not date_str:
                            continue
                        start_utc = _to_iso_utc(f"{date_str}T{time_str}")
                        end_utc = _add_hours_iso(start_utc, 2.0)
                        circ = rc.get("Circuit") or {}
                        loc = circ.get("Location") or {}
                        venue = ", ".join(p for p in [circ.get("circuitName", ""), loc.get("locality", ""), loc.get("country", "")] if p)
                        uid = f"f1:jolpica:{year}:{rd}:race"
                        if uid in seen:
                            continue
                        seen.add(uid)
                        events.append(
                            {
                                "uid": uid,
                                "sport": "f1",
                                "title": f"{name} — Race",
                                "subtitle": f"Round {rd}",
                                "competition": f"Formula 1 {year}",
                                "start_utc": start_utc,
                                "end_utc": end_utc,
                                "all_day": False,
                                "venue": venue,
                                "description": f"Formula 1 {year} (Round {rd})\n{name}" + (f"\nCircuit: {venue}" if venue else ""),
                                "status": "scheduled",
                                "source": "Jolpica F1",
                                "source_url": rc.get("url", ""),
                            }
                        )
            except Exception:
                pass

    return events


def fetch_ufc() -> list[dict[str, Any]]:
    """Fetch upcoming UFC events via ESPN scoreboard over the next 240 days."""
    now = datetime.now(timezone.utc)
    start_str = (now - timedelta(days=1)).strftime("%Y%m%d")
    end_str = (now + timedelta(days=240)).strftime("%Y%m%d")
    url = f"https://site.api.espn.com/apis/site/v2/sports/mma/ufc/scoreboard?dates={start_str}-{end_str}&limit=100"

    r = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
    r.raise_for_status()
    data = r.json()

    events: list[dict[str, Any]] = []
    seen: set[str] = set()

    for ev in data.get("events", []):
        eid = str(ev.get("id", ""))
        if not eid or eid in seen:
            continue
        seen.add(eid)

        date_raw = ev.get("date")
        if not date_raw:
            continue
        start_utc = _to_iso_utc(date_raw)
        end_utc = _add_hours_iso(start_utc, 4.0)

        name = ev.get("name") or ev.get("shortName") or "UFC Event"
        comps = ev.get("competitions") or []
        venue = ""
        if comps:
            vobj = comps[0].get("venue") or {}
            addr = vobj.get("address") or {}
            venue = ", ".join(p for p in [vobj.get("fullName", ""), addr.get("city", ""), addr.get("country", "")] if p)

        # Pull top bout as subtitle if available
        main_event = ""
        if comps:
            last_comp = comps[-1]
            fighters = [
                ((c.get("athlete") or {}).get("displayName") or "")
                for c in (last_comp.get("competitors") or [])
            ]
            fighters = [f for f in fighters if f]
            if len(fighters) == 2:
                main_event = f"{fighters[0]} vs {fighters[1]}"

        is_ppv = bool(re.match(r"^UFC\s+\d+", name, re.IGNORECASE))
        competition = "UFC PPV" if is_ppv else "UFC Fight Night"
        link = ""
        for l in ev.get("links", []):
            if l.get("href"):
                link = l["href"]
                break

        events.append(
            {
                "uid": f"ufc:{eid}",
                "sport": "ufc",
                "title": name,
                "subtitle": main_event or competition,
                "competition": competition,
                "start_utc": start_utc,
                "end_utc": end_utc,
                "all_day": False,
                "venue": venue,
                "description": (
                    f"{name}\n"
                    + (f"Main Event: {main_event}\n" if main_event else "")
                    + (f"Venue: {venue}" if venue else "")
                ).strip(),
                "status": _map_espn_status(ev.get("status")),
                "source": "ESPN",
                "source_url": link,
            }
        )

    return events


def fetch_all(
    enabled_sports: list[str] | None = None,
    f1_include_sessions: bool = True,
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """Fetch schedules for enabled sports. Returns (events, per_sport_report)."""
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
