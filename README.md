# Sports Calendar

A clean, multi-user web app that tracks upcoming fixtures and events for:

- **Manchester United** (Premier League, FA Cup, EFL Cup, Champions League / Europa / Conference League)
- **Pakistan Cricket Team** (ODI, T20I, Test international fixtures)
- **Formula 1** (Grand Prix weekends + optional Practice, Qualifying & Sprint sessions)
- **UFC** (Fight Nights & numbered PPVs)

Visitors have two simple ways to sync to Google Calendar:
1. **Continue with Google** — sign in with their Google account, pick any calendar linked to that account (or create a new one), and stay automatically updated when new events are announced or rescheduled.
2. **Subscribe URL (`.ics`)** — zero login required; copy the live `/feed.ics` link and paste it into Google Calendar (**Other calendars → From URL**).

---

## Run locally

```powershell
cd c:\Users\muqta\Desktop\AntiGravity\Calender
python app.py
```

Open `http://127.0.0.1:8765`.

---

## Deploy as a public website (Render / Railway)

### 1. Push to GitHub
Push this folder to a GitHub repository (`.gitignore` already excludes `data/` and secrets).

### 2. Deploy on Render (or Railway)
- **Render**: Create a new **Web Service** (or **Blueprint** using `render.yaml`) connected to your GitHub repo.
- **Railway**: Create a new project → **Deploy from GitHub repo** (auto-detects `Dockerfile`), and mount a persistent volume at `/app/data` if you want synced user sessions to survive restarts.

### 3. Enable "Continue with Google" (one-time owner setup)
Visitors never see Client IDs or secrets—only a clean **Continue with Google** button. You set these up once:

1. Go to [Google Cloud Console → Credentials](https://console.cloud.google.com/apis/credentials) and enable the **Google Calendar API**.
2. Configure **OAuth consent screen** (External). Add test users while testing, or publish the app when ready.
3. Create an **OAuth 2.0 Client ID** (type: **Web application**) and add this **Authorized redirect URI**:
   ```text
   https://YOUR-LIVE-DOMAIN/auth/callback
   ```
4. Add these environment variables on your host:
   - `GOOGLE_CLIENT_ID`
   - `GOOGLE_CLIENT_SECRET`
   - `PUBLIC_BASE_URL` (e.g. `https://sports-calendar.onrender.com`)
   - `AUTO_SYNC_HOURS` (default `6`)
   - `SPORTS_CAL_DATA_DIR` (e.g. `/app/data`)

> Even before setting `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET`, the website works publicly for everyone via the **Subscribe URL (`.ics`)** tab!
