# EA Sports FC Mobile Telegram Bot ⚽

A Python Telegram bot (`python-telegram-bot`) that automatically tracks and delivers **EA Sports FC Mobile** updates 24/7 via both **push alerts** and **interactive commands**:

- **📰 Picture News, Patch Notes & Live Events** — monitors the [Official EA Sports FC Mobile News Hub (RU preferred)](https://www.ea.com/ru/games/ea-sports-fc/fc-mobile/news) and delivers the latest 1–2 photo cards (preferred in Russian with automatic Russian translation fallback), in-app full story reading, and extra in-game screenshots directly inside Telegram.
- **⚽ New Players Chapter (RenderZ)** — pulls newly dropped FC Mobile player cards and top new promo OVR cards from [RenderZ](https://renderz.app/) with HD card graphics, main stats, PlayStyles, Meta rating, and full 34-stat breakdowns inside Telegram.
- **🎁 Redeem Codes & Free Rewards** — monitors active FC Mobile redeem code trackers (MrBelieverHub & Beebom, skipping expired/upcoming sections), keeps only the latest 2 active tap-to-copy codes, and links directly to [`redeem.fcm.ea.com`](https://redeem.fcm.ea.com).
- **⏰ Daily / Weekly Reset & Event Countdowns** — sends reminders 30 minutes before reset (`00:30 UTC`), at Daily Reset (`01:00 UTC`) and Weekly Reset (`Thursday 01:00 UTC`), plus custom event countdown alerts at 24h left, 1h left, and end.

---

## Step 1: Create Your Bot Token (1 minute)
1. Open Telegram and message **[@BotFather](https://t.me/BotFather)**.
2. Send `/newbot`, choose a name and username (ending in `bot`), and copy the **HTTP API token**.

---

## Step 2 (Optional): Test Locally First
```powershell
Copy-Item .env.example .env
# Edit .env and paste your TELEGRAM_BOT_TOKEN=...
.venv\Scripts\python.exe main.py
```
Open your bot in Telegram, send `/start`, then send `/id` to copy your numeric **Telegram Chat ID** (you'll use this for `DEFAULT_CHAT_ID` in cloud hosting).

> **Important:** Stop the local bot (`Ctrl+C`) before turning on 24/7 cloud hosting — Telegram only allows one active polling instance per bot token at a time.

---

## Step 3: Deploy 24/7 via GitHub (Runs When Your PC Is Off)

First, push this folder to a **private GitHub repository** (`.env` and `.venv/` are already in `.gitignore` so your token is never committed).

Then pick any of these three platforms:

### Option A: Railway (Simplest Setup)
1. Go to [railway.com](https://railway.com) → **New Project** → **Deploy from GitHub repo** → select your repo.
2. Railway automatically detects `Dockerfile` + `railway.json`.
3. Open **Variables** and add:
   - `TELEGRAM_BOT_TOKEN` = your BotFather token
   - `DEFAULT_CHAT_ID` = your numeric Chat ID from `/id` (keeps you subscribed after redeploys)
4. *(Optional)* Add a **Volume** mounted at `/app/data` to keep your SQLite database (saved events, history) across redeploys.

### Option B: Koyeb (Free Tier Friendly)
1. Go to [koyeb.com](https://www.koyeb.com) → **Create Service** → **GitHub** → select your repo.
2. Choose **Builder: Dockerfile**.
3. Under **Environment Variables**, add:
   - `TELEGRAM_BOT_TOKEN` = your BotFather token
   - `DEFAULT_CHAT_ID` = your numeric Chat ID from `/id`
   - `PORT` = `8000` *(automatically enables the built-in `/health` HTTP endpoint required by Koyeb's health check)*
4. Deploy — your bot runs 24/7 automatically!

### Option C: Render
1. Go to [render.com](https://render.com) → **New** → **Blueprint** (uses `render.yaml`) or **Background Worker** / **Web Service** using **Docker**.
2. Set `TELEGRAM_BOT_TOKEN` and `DEFAULT_CHAT_ID` in Environment Variables.
3. If deploying as a Web Service, Render sets `PORT` automatically and the bot automatically exposes `/health` (`200 OK`).

---

## Commands

| Command | Description |
| --- | --- |
| `/start` | Subscribe to push alerts and open the interactive menu |
| `/news [1\|2]` | Latest 1–2 FC Mobile picture news (Russian preferred) & full story reader |
| `/players [top\|latest]` | New Players chapter — RenderZ card graphics, OVR, Meta & full stats |
| `/codes` | View the latest 2 active FC Mobile redeem codes (tap to copy) |
| `/reset` | Live countdown to Daily (`01:00 UTC`) & Weekly (`Thu 01:00 UTC`) resets |
| `/events` | List your tracked FC Mobile event countdowns |
| `/addevent Name \| 7d` | Track an event (`3d 5h` or `2027-01-15 01:00` UTC) with 24h/1h/end alerts |
| `/delevent ID` | Remove a tracked event |
| `/addcode CODE Reward` | Manually save/track a redeem code (e.g. from a livestream) |
| `/expirecode CODE` | Mark a redeem code as expired |
| `/refresh` | Immediately check all news & redeem code sources |
| `/settings` | Toggle News, Redeem Code, or Reset alerts individually |
| `/id` | Show your numeric Telegram Chat ID (for `DEFAULT_CHAT_ID`) |
| `/stop` | Unsubscribe from automatic push alerts |
| `/help` | Show command list |

---

## Running Tests

```powershell
.venv\Scripts\pytest.exe -v
```
