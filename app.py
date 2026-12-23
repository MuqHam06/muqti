"""Multi-user web server and auto-sync scheduler for Sports Calendar."""

from __future__ import annotations

import http.cookies
import json
import mimetypes
import os
import threading
import time
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import db
import fetchers
import gcal

PORT = int(os.environ.get("PORT", os.environ.get("SPORTS_CAL_PORT", "8765")))
HOST = os.environ.get("HOST", "0.0.0.0" if "PORT" in os.environ else "127.0.0.1")
PUBLIC_BASE_URL = (os.environ.get("PUBLIC_BASE_URL") or "").strip().rstrip("/")
AUTO_SYNC_HOURS = int(os.environ.get("AUTO_SYNC_HOURS", "6"))
SESSION_COOKIE = "sc_session"

STATIC_DIR = Path(__file__).parent / "static"

_refresh_lock = threading.Lock()
_last_refresh_ts = 0.0
REFRESH_COOLDOWN_SEC = int(os.environ.get("REFRESH_COOLDOWN_SEC", "300"))
MAX_BODY_BYTES = 64 * 1024  # 64 KB
_rate_lock = threading.Lock()
_ip_hits: dict[str, list[float]] = {}
_VALID_SPORTS = set(fetchers.SPORT_META.keys())
_last_refresh_info: dict[str, Any] = {
    "last_run": None,
    "report": {},
    "stats": {},
}


def _allow_rate(ip: str, bucket: str, limit: int, window_sec: int) -> bool:
    key = f"{bucket}:{ip}"
    now = time.time()
    cutoff = now - window_sec
    with _rate_lock:
        hits = [t for t in _ip_hits.get(key, []) if t >= cutoff]
        if len(hits) >= limit:
            _ip_hits[key] = hits
            return False
        hits.append(now)
        _ip_hits[key] = hits
        if len(_ip_hits) > 5000:
            # Periodic cleanup to prevent unbounded memory growth
            stale = [k for k, v in _ip_hits.items() if not v or v[-1] < cutoff]
            for k in stale:
                _ip_hits.pop(k, None)
        return True


def _sanitize_text(val: Any, max_len: int = 100) -> str:
    s = "".join(ch for ch in str(val or "") if ch.isprintable()).strip()
    return s[:max_len]


def perform_refresh(also_sync_users: bool = False) -> dict[str, Any]:
    """Fetch latest events for all 4 sports and optionally sync connected users."""
    if not _refresh_lock.acquire(blocking=False):
        return {"busy": True, "message": "A refresh is already running."}
    try:
        events, report = fetchers.fetch_all(
            enabled_sports=list(fetchers.SPORT_META.keys()),
            f1_include_sessions=True,
        )
        stats = db.upsert_events(events)

        summary_parts = [
            f"{stats['added']} new",
            f"{stats['updated']} updated",
            f"{stats['unchanged']} unchanged",
        ]
        failed = [k for k, v in report.items() if not v.get("ok")]
        detail_lines = [
            f"{fetchers.SPORT_META.get(k, {}).get('name', k)}: "
            + (f"{v['count']} events" if v.get("ok") else f"ERROR - {v.get('error')}")
            for k, v in report.items()
        ]
        db.log_sync(
            "fetch",
            "Refreshed schedules: "
            + ", ".join(summary_parts)
            + (f" ({len(failed)} failed)" if failed else ""),
            "\n".join(detail_lines),
        )

        sync_summary = None
        if also_sync_users and gcal.is_configured():
            sync_summary = gcal.sync_all_connected_users()

        _last_refresh_info.update(
            {
                "last_run": db.utc_now_iso(),
                "report": report,
                "stats": stats,
            }
        )
        return {
            "ok": True,
            "last_run": _last_refresh_info["last_run"],
            "report": report,
            "stats": stats,
            "sync_summary": sync_summary,
        }
    finally:
        _refresh_lock.release()


def _auto_sync_loop() -> None:
    """Background thread that fetches new events and updates all connected Google Calendars."""
    try:
        counts = db.count_events_by_sport(include_past=False)
        if sum(counts.values()) == 0:
            perform_refresh(also_sync_users=False)
    except Exception:
        pass

    last_auto_ts = time.time()
    while True:
        time.sleep(30)
        try:
            if AUTO_SYNC_HOURS <= 0:
                continue
            if time.time() - last_auto_ts >= AUTO_SYNC_HOURS * 3600:
                perform_refresh(also_sync_users=True)
                last_auto_ts = time.time()
        except Exception:
            pass


def _public_user_view(user: dict[str, Any] | None) -> dict[str, Any] | None:
    if not user:
        return None
    return {
        "email": user["email"],
        "name": user.get("name", ""),
        "selected_calendar_id": user.get("selected_calendar_id", ""),
        "selected_calendar_name": user.get("selected_calendar_name", ""),
        "enabled_sports": user.get("enabled_sports", list(fetchers.SPORT_META.keys())),
        "f1_include_sessions": bool(user.get("f1_include_sessions", True)),
        "reminder_minutes": int(user.get("reminder_minutes", 30)),
    }


class AppHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        return

    def _client_ip(self) -> str:
        xff = self.headers.get("X-Forwarded-For", "").split(",")[0].strip()
        if xff:
            return xff[:64]
        return self.client_address[0] if self.client_address else "unknown"

    def _base_url(self) -> str:
        if PUBLIC_BASE_URL:
            return PUBLIC_BASE_URL
        proto_raw = self.headers.get("X-Forwarded-Proto", "http").split(",")[0].strip().lower()
        proto = proto_raw if proto_raw in ("http", "https") else "http"
        raw_host = (self.headers.get("Host") or f"127.0.0.1:{PORT}").strip()
        # Allow only valid hostname[:port] characters
        host = "".join(ch for ch in raw_host if ch.isalnum() or ch in ".-:[]")
        if not host:
            host = f"127.0.0.1:{PORT}"
        return f"{proto}://{host}".rstrip("/")

    def _add_security_headers(self, is_html: bool = False) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
        if self._is_https():
            self.send_header("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        if is_html:
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; "
                "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
                "font-src 'self' https://fonts.gstatic.com; "
                "script-src 'self'; "
                "img-src 'self' data:; "
                "connect-src 'self'; "
                "frame-ancestors 'none'; "
                "base-uri 'self';",
            )

    def _check_same_origin(self) -> bool:
        origin = (self.headers.get("Origin") or "").strip()
        if not origin:
            return True
        allowed = self._base_url()
        if origin.rstrip("/") == allowed:
            return True
        # Also allow local loopback matches when developing
        parsed_o = urllib.parse.urlparse(origin)
        if parsed_o.hostname in ("127.0.0.1", "localhost") and not PUBLIC_BASE_URL:
            return True
        return False

    def _is_https(self) -> bool:
        return self._base_url().startswith("https://")

    def _redirect_uri(self) -> str:
        return f"{self._base_url()}/auth/callback"

    def _session_token(self) -> str:
        raw_cookie = self.headers.get("Cookie", "")
        if not raw_cookie:
            return ""
        c = http.cookies.SimpleCookie()
        try:
            c.load(raw_cookie)
        except Exception:
            return ""
        morsel = c.get(SESSION_COOKIE)
        return morsel.value if morsel else ""

    def _current_user(self) -> dict[str, Any] | None:
        return db.get_session_user(self._session_token())

    def _cookie_header(self, token: str, max_age: int = 30 * 24 * 3600) -> str:
        parts = [
            f"{SESSION_COOKIE}={token}",
            "Path=/",
            f"Max-Age={max_age}",
            "HttpOnly",
            "SameSite=Lax",
        ]
        if self._is_https():
            parts.append("Secure")
        return "; ".join(parts)

    def _send_json(self, data: Any, status: int = 200, extra_headers: dict[str, str] | None = None) -> None:
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self._add_security_headers(is_html=False)
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length < 0:
            raise ValueError("Invalid Content-Length")
        if length > MAX_BODY_BYTES:
            raise OverflowError("Request body too large")
        if length == 0:
            return {}
        raw = self.rfile.read(length).decode("utf-8")
        return json.loads(raw) if raw.strip() else {}

    def _redirect(self, location: str, set_cookie: str | None = None) -> None:
        self.send_response(302)
        self.send_header("Location", location)
        if set_cookie:
            self.send_header("Set-Cookie", set_cookie)
        self.end_headers()

    def _serve_static(self, rel_path: str) -> None:
        static_root = STATIC_DIR.resolve()
        if rel_path in ("", "/"):
            file_path = static_root / "index.html"
        else:
            safe = os.path.normpath(rel_path.lstrip("/"))
            file_path = (static_root / safe).resolve()
            if not file_path.is_relative_to(static_root):
                self.send_error(403)
                return

        if not file_path.exists() or not file_path.is_file():
            self.send_error(404)
            return

        mime, _ = mimetypes.guess_type(str(file_path))
        is_html = file_path.suffix.lower() == ".html"
        data = file_path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", f"{mime or 'application/octet-stream'}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self._add_security_headers(is_html=is_html)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path == "/health":
            self._send_json({"ok": True, "time": db.utc_now_iso()})
            return

        if path == "/api/events":
            user = self._current_user()
            sports_param = (qs.get("sports", [""])[0] or "").strip()
            sports = [s for s in sports_param.split(",") if s] if sports_param else None
            include_past = qs.get("include_past", ["false"])[0].lower() == "true"
            include_f1_sessions = qs.get("f1_sessions", ["true"])[0].lower() != "false"
            search = qs.get("q", [""])[0]
            events = db.list_events(
                sports=sports,
                include_past=include_past,
                search=search,
                user_id=user["user_id"] if user else "",
                calendar_id=user["selected_calendar_id"] if user else "",
                include_f1_sessions=include_f1_sessions,
            )
            counts = db.count_events_by_sport(
                include_past=include_past,
                include_f1_sessions=include_f1_sessions,
            )
            self._send_json(
                {
                    "events": events,
                    "counts": counts,
                    "sports_meta": fetchers.SPORT_META,
                    "last_refresh": _last_refresh_info["last_run"],
                }
            )
            return

        if path == "/api/status":
            user = self._current_user()
            self._send_json(
                {
                    "google_configured": gcal.is_configured(),
                    "user": _public_user_view(user),
                    "base_url": self._base_url(),
                    "auto_sync_hours": AUTO_SYNC_HOURS,
                    "sports_meta": fetchers.SPORT_META,
                    "last_refresh": _last_refresh_info["last_run"],
                }
            )
            return

        if path == "/api/logs":
            user = self._current_user()
            self._send_json(
                {"logs": db.get_sync_logs(limit=40, user_id=user["user_id"] if user else "")}
            )
            return

        if path == "/api/google/calendars":
            user = self._current_user()
            if not user:
                self._send_json({"error": "Please sign in with Google first."}, status=401)
                return
            try:
                cals = gcal.list_calendars(user)
                self._send_json({"calendars": cals})
            except Exception as exc:
                self._send_json({"error": str(exc)}, status=400)
            return

        if path == "/auth/login":
            if not _allow_rate(self._client_ip(), "auth", limit=15, window_sec=300):
                self._redirect("/?gcal_error=Too+many+sign-in+attempts.+Please+wait+a+few+minutes.")
                return
            try:
                url = gcal.build_auth_url(self._redirect_uri())
                self._redirect(url)
            except Exception as exc:
                self._redirect(f"/?gcal_error={urllib.parse.quote(str(exc)[:180])}")
            return

        if path == "/auth/callback":
            code = (qs.get("code", [""])[0] or "").strip()
            state = (qs.get("state", [""])[0] or "").strip()
            err = (qs.get("error", [""])[0] or "").strip()
            if err:
                self._redirect("/?gcal_error=Google+sign-in+was+cancelled.")
                return
            try:
                user = gcal.exchange_code_for_user(code, state, self._redirect_uri())
                sess_token = db.create_session(user["user_id"])
                self._redirect("/?gcal_connected=1", set_cookie=self._cookie_header(sess_token))
            except Exception:
                self._redirect("/?gcal_error=Sign-in+failed.+Please+try+again.")
            return

        if path == "/feed.ics":
            sports_param = (qs.get("sports", [""])[0] or "").strip()
            sports = (
                [s for s in sports_param.split(",") if s]
                if sports_param
                else list(fetchers.SPORT_META.keys())
            )
            f1_sessions = qs.get("f1_sessions", ["1"])[0] not in ("0", "false")
            ics_text = gcal.build_ics(sports=sports, include_f1_sessions=f1_sessions)
            raw = ics_text.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/calendar; charset=utf-8")
            self.send_header("Cache-Control", "public, max-age=1800")
            if qs.get("download", ["0"])[0] == "1":
                self.send_header("Content-Disposition", 'attachment; filename="sports-calendar.ics"')
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return

        self._serve_static(path)

    def do_POST(self) -> None:
        global _last_refresh_ts
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if not self._check_same_origin():
            self._send_json({"error": "Cross-origin request rejected."}, status=403)
            return

        if not _allow_rate(self._client_ip(), "post", limit=30, window_sec=60):
            self._send_json({"error": "Too many requests. Please slow down."}, status=429)
            return

        try:
            body = self._read_json()
        except OverflowError:
            self._send_json({"error": "Request body too large."}, status=413)
            return
        except Exception:
            self._send_json({"error": "Invalid JSON body"}, status=400)
            return

        if path == "/api/refresh":
            user = self._current_user()
            now_ts = time.time()
            if not user and (now_ts - _last_refresh_ts) < REFRESH_COOLDOWN_SEC:
                wait = int(REFRESH_COOLDOWN_SEC - (now_ts - _last_refresh_ts))
                self._send_json(
                    {
                        "ok": True,
                        "cached": True,
                        "stats": _last_refresh_info.get("stats", {"added": 0, "updated": 0, "unchanged": 0}),
                        "last_run": _last_refresh_info.get("last_run"),
                        "message": f"Schedules were just refreshed. Next manual refresh in {wait}s.",
                    }
                )
                return
            res = perform_refresh(also_sync_users=False)
            if res.get("ok"):
                _last_refresh_ts = time.time()
            # If this visitor is signed in and has a selected calendar, sync theirs immediately too
            user_sync = None
            if user and user.get("selected_calendar_id") and gcal.is_configured():
                try:
                    fresh_user = db.get_user(user["user_id"])
                    if fresh_user:
                        user_sync = gcal.sync_to_google_calendar(fresh_user)
                except Exception as exc:
                    user_sync = {"error": str(exc)}
            res["user_sync"] = user_sync
            self._send_json(res, status=200 if not res.get("busy") else 409)
            return

        if path == "/api/google/logout":
            tok = self._session_token()
            if tok:
                db.delete_session(tok)
            self._send_json(
                {"ok": True},
                extra_headers={"Set-Cookie": self._cookie_header("", max_age=0)},
            )
            return

        user = self._current_user()
        if not user:
            self._send_json({"error": "Please sign in with Google first."}, status=401)
            return

        if path == "/api/user/preferences":
            raw_sports = body.get("enabled_sports", user.get("enabled_sports"))
            if isinstance(raw_sports, list):
                enabled_sports = [s for s in raw_sports if s in _VALID_SPORTS] or list(_VALID_SPORTS)
            else:
                enabled_sports = user.get("enabled_sports")
            try:
                rem = max(0, min(1440, int(body.get("reminder_minutes", user.get("reminder_minutes", 30)))))
            except Exception:
                rem = 30
            updated = db.update_user(
                user["user_id"],
                selected_calendar_id=_sanitize_text(body.get("selected_calendar_id", user.get("selected_calendar_id", "")), 256),
                selected_calendar_name=_sanitize_text(body.get("selected_calendar_name", user.get("selected_calendar_name", "")), 120),
                enabled_sports=enabled_sports,
                f1_include_sessions=bool(body.get("f1_include_sessions", user.get("f1_include_sessions", True))),
                reminder_minutes=rem,
            )
            self._send_json({"ok": True, "user": _public_user_view(updated)})
            return

        if path == "/api/google/create-calendar":
            name = _sanitize_text(body.get("summary"), 100)
            if not name:
                self._send_json({"error": "Calendar name is required."}, status=400)
                return
            try:
                cal = gcal.create_calendar(user, name)
                db.update_user(
                    user["user_id"],
                    selected_calendar_id=cal["id"],
                    selected_calendar_name=cal["summary"],
                )
                self._send_json({"ok": True, "calendar": cal})
            except Exception as exc:
                self._send_json({"error": str(exc)}, status=400)
            return

        if path == "/api/google/sync":
            cal_id = _sanitize_text(body.get("calendar_id"), 256) or None
            cal_name = _sanitize_text(body.get("calendar_name"), 120)
            if cal_id:
                db.update_user(
                    user["user_id"],
                    selected_calendar_id=cal_id,
                    selected_calendar_name=cal_name or user.get("selected_calendar_name") or cal_id,
                )
                user = db.get_user(user["user_id"]) or user
            try:
                res = gcal.sync_to_google_calendar(user, calendar_id=cal_id)
                self._send_json({"ok": True, "result": res})
            except Exception as exc:
                db.log_sync("error", f"Google Calendar sync failed: {exc}", user_id=user["user_id"])
                self._send_json({"error": str(exc)}, status=400)
            return

        self.send_error(404)


def main() -> None:
    db.init_db()
    server = ThreadingHTTPServer((HOST, PORT), AppHandler)
    t = threading.Thread(target=_auto_sync_loop, daemon=True)
    t.start()

    display_host = "127.0.0.1" if HOST == "0.0.0.0" else HOST
    url = PUBLIC_BASE_URL or f"http://{display_host}:{PORT}"
    print(f"\nSports Calendar is running on {HOST}:{PORT} ({url})")
    print("Press Ctrl+C to stop.\n")

    if "PORT" not in os.environ and os.environ.get("SPORTS_CAL_NO_BROWSER", "0") != "1":
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down...")
        server.server_close()


if __name__ == "__main__":
    main()
