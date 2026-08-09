# Sols-badges

Windowed Python helper that removes Roblox badges from your inventory **except** badges created by the **Sol's Studio** group (`8509669`).

## How it works

1. Lists every badge on your account via `GET /v1/users/{userId}/badges`
2. Keeps badges whose `creator` is group `Sol's Studio`
3. Deletes the rest via `DELETE /v1/user/badges/{badgeId}`

## Setup

```bash
python -m venv .venv
# Windows:
.venv\Scripts\activate
# macOS / Linux:
source .venv/bin/activate

pip install -r requirements.txt
cp .env.example .env
```

Optional: put `ROBLOSECURITY` in `.env` so the window pre-fills it.

### Getting `.ROBLOSECURITY`

1. Log into [roblox.com](https://www.roblox.com) in a browser
2. Open DevTools → Application/Storage → Cookies → `https://www.roblox.com`
3. Copy the value of `.ROBLOSECURITY`

Treat that cookie like a password. Do not share it or commit it.

## Usage (window)

Double-click `run.bat` on Windows, or:

```bash
python delete_non_sols_badges.py
```

In the window:

1. Paste your `.ROBLOSECURITY` cookie
2. Click **Scan badges** to preview what will be kept/removed
3. Click **Delete non–Sol's Studio** to remove the rest (asks for confirmation)

## Usage (terminal)

```bash
python delete_non_sols_badges.py --cli
python delete_non_sols_badges.py --cli --delete
python delete_non_sols_badges.py --cli --delete --yes
```

## Notes

- Requires a normal Python install with Tk support (included with most Windows Python installs).
- Deleted badges leave your inventory. You can usually re-earn them by completing the requirements again in-game.
- Roblox may rate-limit large cleanups; the app retries on `429` and pauses briefly between deletes.
- This only affects **your** authenticated account.
