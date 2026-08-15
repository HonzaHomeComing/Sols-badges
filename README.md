# Sols-badges

Windowed tools:

1. **Badge cleaner** — keep Sol's Studio badges, delete the rest
2. **Free item claimer** — scan free catalog items and claim them
3. **Limited deals browser** — browse limiteds by your max price with previews
4. **Spending analyzer** — total Robux spent, categories, EUR/CZK estimates
5. **Discord channel cleaner** — delete human messages; keep bots/apps and webhooks

## Setup

```bash
pip install requests python-dotenv Pillow matplotlib discord.py
```

Or:

```bash
pip install -r requirements.txt
```

## Cookie

Needed for badge cleaner, free item claimer, and spending analyzer (not required for the limited deals browser):

1. Log into [roblox.com](https://www.roblox.com)
2. DevTools → Application/Storage → Cookies → `https://www.roblox.com`
3. Copy `.ROBLOSECURITY`

Treat it like a password. Do not share it.

---

## 1) Badge cleaner

Keeps badges from **Sol's Studio**. Deletes everything else.

Windows: double-click `run.bat`

```bash
python delete_non_sols_badges.py
```

Flow: paste cookie → **Find badges to delete** → review list → **Agree**

---

## 2) Free item claimer

Finds free (0 Robux) **UGC 3D items** from everyone (hats, hair, accessories, Limited U, etc.) and claims them.

Skips classic 2D image shirts/pants/t-shirts by default.

Note: a lot of free Limited U items are **experience-only**. The app will still list in-stock ones and try to claim them, but Roblox may reject purchases that must be taken inside a game.

Windows: double-click `run_free_items.bat`

```bash
python claim_free_items.py
```

Flow: paste cookie → **Find free items** → review list → **Agree — claim listed items**

---

## 3) Limited deals browser

Scans the marketplace for **limited / Limited U** items from **1 R$ up to whatever max price you set** (skips free), shows big thumbnails in the app, and opens the item in **Chrome** when you click it.

Loads **100 paid limiteds per page**. Scroll down and use **Load page N** to continue from the saved catalog cursor. The cursor token, max price, and item list are saved to `limited_deals_browser_state.json` so progress is still there when you reopen the app.

No cookie needed.

Windows: double-click `run_limited_deals.bat`

```bash
python limited_deals_browser.py
```

Flow:

1. Set your **Max price** (any amount)
2. Click **Scan marketplace** (loads the first 100)
3. Browse the preview grid; scroll down and click **Load page 2** for the next 100
4. Click any item → opens in Chrome
5. Close and reopen anytime — progress restores automatically

Options:

- Max price (your choice)
- Clear saved (wipes cursor token + progress)

---

## 4) Spending analyzer

Reads both transaction types from My Transactions:

- **Purchases** — Robux you spent on items / passes / products (category breakdown + graph)
- **Currency Purchases** — Robux packs you bought with real money (actual cash total from known pack prices)

Also estimates EUR / CZK / USD for Robux spent (fallback pack rate), and graphs **when you spent the most Robux**.

Windows: double-click `run_spending.bat`

```bash
python robux_spending_analyzer.py
```

Flow:

1. Paste cookie
2. Pick a fallback Robux pack rate (used only for unmapped pack sizes / spend estimate)
3. Click **Analyze spending**
4. Switch graph range: **1 day / 7 days / 30 days / 1 year / 10 years / Custom**

Notes:

- Uses Roblox transaction history (may not include your entire lifetime)
- Cash total prefers known pack sticker prices from Currency Purchases; unmatched amounts use the fallback rate
- Peak bar on the graph is highlighted in orange

---

## 5) Discord channel cleaner

Deletes messages from **real (human) users** in a Discord channel. Keeps messages from **bots/apps** and **webhooks**.

Uses a **Discord bot token** (not a user account token — self-bots violate Discord ToS).

Setup:

1. [Discord Developer Portal](https://discord.com/developers/applications) → New Application → Bot → copy token
2. Enable **Message Content Intent** under Bot → Privileged Gateway Intents
3. Invite the bot with **Manage Messages** + **Read Message History** (OAuth2 → URL Generator → `bot` scope)
4. Enable Developer Mode in Discord → right-click the channel → Copy Channel ID

Windows: double-click `run_discord_cleaner.bat`

```bash
python discord_channel_cleaner.py
```

Flow: paste bot token + channel ID → **Find human messages** → review list → **Agree — delete listed messages**

Notes:

- Recent messages (&lt;14 days) are bulk-deleted; older ones are deleted one-by-one
- The bot must be in the server and able to see the channel

---

## Notes

- Agree asks one more yes/no confirm (claimer / badge / Discord apps)
- Roblox may rate-limit; the apps retry automatically
- Automating catalog actions can break Roblox TOS — use at your own risk
- Discord user-account automation (self-bots) is against Discord ToS; this tool uses a bot token only
