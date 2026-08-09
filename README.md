# Sols-badges

Windowed Roblox badge cleaner for **Sol's Studio**.

## What it does

1. You paste your `.ROBLOSECURITY` cookie
2. It shows **every badge it will delete**
3. You press **Agree** to delete them

Sol's Studio badges are kept. Everything else is removed.

## Setup

```bash
pip install requests python-dotenv
```

Or:

```bash
pip install -r requirements.txt
```

## Run the window

Windows: double-click `run.bat`

Or:

```bash
python delete_non_sols_badges.py
```

## Cookie

1. Log into [roblox.com](https://www.roblox.com)
2. DevTools → Application/Storage → Cookies → `https://www.roblox.com`
3. Copy `.ROBLOSECURITY`

Treat it like a password. Do not share it.

## Notes

- Pressing Agree asks one more yes/no confirm
- Deletes run in parallel (default 12 at once) — drag **Speed** higher if you want it faster
- It only slows down when Roblox actually rate-limits (`429`)
- Cancelling stops the current scan/delete
- This only affects the account from your cookie
