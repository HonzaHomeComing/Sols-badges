# Sols-badges

Windowed Roblox tools:

1. **Badge cleaner** — keep Sol's Studio badges, delete the rest
2. **Free item claimer** — scan free catalog items and claim them

## Setup

```bash
pip install requests python-dotenv
```

Or:

```bash
pip install -r requirements.txt
```

## Cookie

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

Options in the window:

- **Skip already owned**
- **Include classic image shirts/pants** (off by default)
- **Roblox official only** (off by default — leave off for community UGC)
- **Max scan pages** (120 items per page)
- **Speed** parallel claims

CLI example:

```bash
python claim_free_items.py --cli --claim --yes
python claim_free_items.py --cli --max-pages 100 --claim
python claim_free_items.py --cli --include-classic-shirts --claim
```

---

## Notes

- Agree asks one more yes/no confirm
- Tools only affect the account from your cookie
- Roblox may rate-limit; the apps retry automatically
- Automating catalog actions can break Roblox TOS — use at your own risk
