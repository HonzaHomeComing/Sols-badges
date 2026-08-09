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

Finds free (0 Robux) on-sale catalog items and claims them.

Windows: double-click `run_free_items.bat`

```bash
python claim_free_items.py
```

Flow: paste cookie → **Find free items** → review list → **Agree — claim listed items**

Options in the window:

- **Roblox-created only** (on by default — faster/safer)
- **Skip already owned**
- **Max scan pages** (120 items per page)
- **Speed** parallel claims

Turn off “Roblox-created only” if you also want free UGC items (much larger scan).

CLI example:

```bash
python claim_free_items.py --cli --claim --yes
python claim_free_items.py --cli --all-creators --max-pages 100 --claim
```

---

## Notes

- Agree asks one more yes/no confirm
- Tools only affect the account from your cookie
- Roblox may rate-limit; the apps retry automatically
- Automating catalog actions can break Roblox TOS — use at your own risk
