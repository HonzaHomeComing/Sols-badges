# Sols-badges

Python helper that removes Roblox badges from your inventory **except** badges created by the **Sol's Studio** group (`8509669`).

## How it works

1. Lists every badge on your account via `GET /v1/users/{userId}/badges`
2. Keeps badges whose `creator` is group `Sol's Studio`
3. Deletes the rest via `DELETE /v1/user/badges/{badgeId}`

Dry-run is the default, so you can preview what would be removed before anything is deleted.

## Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Edit `.env` and set `ROBLOSECURITY` to your Roblox cookie value.

### Getting `.ROBLOSECURITY`

1. Log into [roblox.com](https://www.roblox.com) in a browser
2. Open DevTools → Application/Storage → Cookies → `https://www.roblox.com`
3. Copy the value of `.ROBLOSECURITY`

Treat that cookie like a password. Do not share it or commit it.

## Usage

Preview only (no deletions):

```bash
python delete_non_sols_badges.py
```

Delete non–Sol's Studio badges (asks for confirmation):

```bash
python delete_non_sols_badges.py --delete
```

Skip the confirmation prompt:

```bash
python delete_non_sols_badges.py --delete --yes
```

Optional explicit user ID:

```bash
python delete_non_sols_badges.py --user-id 123456789 --delete
```

## Notes

- Deleted badges leave your inventory. You can usually re-earn them by completing the requirements again in-game.
- Roblox may rate-limit large cleanups; the script retries on `429` and pauses briefly between deletes.
- This only affects **your** authenticated account.
