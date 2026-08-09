#!/usr/bin/env python3
"""Analyze Roblox Robux spending with category breakdown and fiat estimates.

Window flow:
1. Paste .ROBLOSECURITY cookie
2. Click Analyze spending
3. See total Robux spent, top categories, and estimated EUR / CZK
"""

from __future__ import annotations

import argparse
import os
import threading
import time
import tkinter as tk
from collections import defaultdict
from tkinter import messagebox, ttk
from typing import Any, Callable

import requests
from dotenv import load_dotenv

AUTH_PROBE_URL = "https://auth.roblox.com/v2/logout"
USERS_URL = "https://users.roblox.com/v1/users/authenticated"
TRANSACTIONS_URL = "https://economy.roblox.com/v2/users/{user_id}/transactions"
CURRENCY_URL = "https://economy.roblox.com/v1/user/currency"
FX_URL = "https://open.er-api.com/v6/latest/USD"

# Approximate official USD Robux pack rates (cash paid / Robux received).
ROBUX_PACKS: dict[str, tuple[float, int]] = {
    "400 R$ pack ($4.99)": (4.99, 400),
    "800 R$ pack ($9.99)": (9.99, 800),
    "1700 R$ pack ($19.99)": (19.99, 1700),
    "4500 R$ pack ($49.99)": (49.99, 4500),
    "10000 R$ pack ($99.99)": (99.99, 10000),
}
DEFAULT_PACK = "800 R$ pack ($9.99)"

CATEGORY_LABELS = {
    "Asset": "Avatar / catalog items",
    "UserAsset": "Avatar / catalog items",
    "GamePass": "Game passes",
    "DeveloperProduct": "Developer products (in-game)",
    "PrivateServer": "Private servers",
    "Premium": "Premium",
    "Bundle": "Bundles",
    "Place": "Places / access",
    "Shirt": "Clothing",
    "Pants": "Clothing",
    "TShirt": "Clothing",
    "Hat": "Accessories",
    "HairAccessory": "Accessories",
    "FaceAccessory": "Accessories",
    "NeckAccessory": "Accessories",
    "ShoulderAccessory": "Accessories",
    "FrontAccessory": "Accessories",
    "BackAccessory": "Accessories",
    "WaistAccessory": "Accessories",
}

LogFn = Callable[[str], None]


class RobloxSession:
    def __init__(self, cookie: str, log: LogFn | None = None) -> None:
        self.log = log or (lambda _msg: None)
        self.session = requests.Session()
        self.session.cookies[".ROBLOSECURITY"] = cookie
        self.session.headers.update(
            {
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/127.0.0.0 Safari/537.36"
                ),
                "Accept": "application/json",
            }
        )
        self._ensure_csrf()

    def _ensure_csrf(self) -> None:
        response = self.session.post(AUTH_PROBE_URL, timeout=30)
        token = response.headers.get("x-csrf-token")
        if not token:
            raise RuntimeError(
                "Could not obtain X-CSRF-TOKEN. Check that ROBLOSECURITY is valid."
            )
        self.session.headers["X-CSRF-TOKEN"] = token

    def request(
        self,
        method: str,
        url: str,
        *,
        retries: int = 6,
        **kwargs: Any,
    ) -> requests.Response:
        response = self.session.request(method, url, timeout=30, **kwargs)
        for attempt in range(retries):
            if response.status_code == 403 and "x-csrf-token" in response.headers:
                self.session.headers["X-CSRF-TOKEN"] = response.headers["x-csrf-token"]
                response = self.session.request(method, url, timeout=30, **kwargs)
                continue
            if response.status_code != 429:
                return response
            wait = min(0.5 * (2**attempt), 8.0)
            self.log(f"Rate limited. Waiting {wait:.1f}s...")
            time.sleep(wait)
            response = self.session.request(method, url, timeout=30, **kwargs)
        return response

    def get_authenticated_user(self) -> dict[str, Any]:
        response = self.request("GET", USERS_URL)
        if response.status_code != 200:
            raise RuntimeError(
                f"Failed to resolve authenticated user ({response.status_code}): "
                f"{response.text}"
            )
        return response.json()

    def get_robux_balance(self) -> int | None:
        response = self.request("GET", CURRENCY_URL)
        if response.status_code != 200:
            return None
        return int(response.json().get("robux") or 0)


def categorize_purchase(purchase: dict[str, Any]) -> str:
    details = purchase.get("details") or {}
    raw_type = str(details.get("type") or purchase.get("transactionType") or "Other")
    return CATEGORY_LABELS.get(raw_type, raw_type or "Other")


def purchase_amount(purchase: dict[str, Any]) -> int:
    currency = purchase.get("currency") or {}
    if str(currency.get("type") or "") != "Robux":
        return 0
    try:
        return abs(int(currency.get("amount") or 0))
    except (TypeError, ValueError):
        return 0


def fetch_purchases(
    client: RobloxSession,
    user_id: int,
    *,
    log: LogFn | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> list[dict[str, Any]]:
    log = log or (lambda _msg: None)
    should_cancel = should_cancel or (lambda: False)
    purchases: list[dict[str, Any]] = []
    cursor: str | None = ""
    page = 0

    while True:
        if should_cancel():
            raise RuntimeError("Cancelled.")

        params: dict[str, Any] = {
            "transactionType": "Purchase",
            "limit": 100,
        }
        if cursor:
            params["cursor"] = cursor

        response = client.request(
            "GET",
            TRANSACTIONS_URL.format(user_id=user_id),
            params=params,
        )
        if response.status_code != 200:
            raise RuntimeError(
                f"Failed to fetch purchases ({response.status_code}): {response.text}"
            )

        payload = response.json()
        page_data = payload.get("data") or []
        purchases.extend(page_data)
        page += 1
        log(f"Fetched purchase page {page} · {len(purchases)} transactions so far")

        cursor = payload.get("nextPageCursor")
        if not cursor:
            break

    return purchases


def summarize_spending(purchases: list[dict[str, Any]]) -> dict[str, Any]:
    by_category: dict[str, int] = defaultdict(int)
    total = 0
    counted = 0

    for purchase in purchases:
        amount = purchase_amount(purchase)
        if amount <= 0:
            continue
        total += amount
        counted += 1
        by_category[categorize_purchase(purchase)] += amount

    ranked = sorted(by_category.items(), key=lambda kv: kv[1], reverse=True)
    return {
        "total_robux": total,
        "purchase_count": counted,
        "by_category": ranked,
    }


def usd_per_robux(pack_name: str) -> float:
    usd, robux = ROBUX_PACKS[pack_name]
    return usd / robux


def fetch_fx_rates(log: LogFn | None = None) -> dict[str, float]:
    log = log or (lambda _msg: None)
    try:
        response = requests.get(FX_URL, timeout=20)
        if response.status_code != 200:
            raise RuntimeError(f"FX HTTP {response.status_code}")
        rates = response.json().get("rates") or {}
        eur = float(rates["EUR"])
        czk = float(rates["CZK"])
        return {"EUR": eur, "CZK": czk}
    except Exception as exc:  # noqa: BLE001
        log(f"FX lookup failed ({exc}); using fallback rates.")
        # Reasonable fallbacks if offline.
        return {"EUR": 0.92, "CZK": 23.0}


def estimate_money(
    total_robux: int,
    pack_name: str,
    fx: dict[str, float],
) -> dict[str, float]:
    usd = total_robux * usd_per_robux(pack_name)
    return {
        "USD": usd,
        "EUR": usd * fx["EUR"],
        "CZK": usd * fx["CZK"],
    }


class SpendingAnalyzerApp(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("Roblox Spending Analyzer")
        self.geometry("900x720")
        self.minsize(780, 620)

        self._cancel = threading.Event()
        self._busy = False

        load_dotenv()
        self._build_ui()
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    def _build_ui(self) -> None:
        root = ttk.Frame(self, padding=14)
        root.pack(fill=tk.BOTH, expand=True)

        ttk.Label(
            root,
            text="Robux spending analyzer",
            font=("Segoe UI", 16, "bold"),
        ).pack(anchor=tk.W)
        ttk.Label(
            root,
            text="Totals your purchase history, breaks it down by category, "
            "and estimates EUR / CZK value.",
        ).pack(anchor=tk.W, pady=(2, 12))

        ttk.Label(root, text="Your .ROBLOSECURITY cookie").pack(anchor=tk.W)
        cookie_row = ttk.Frame(root)
        cookie_row.pack(fill=tk.X, pady=(4, 8))
        self.cookie_var = tk.StringVar(value=os.getenv("ROBLOSECURITY", ""))
        self.cookie_entry = ttk.Entry(cookie_row, textvariable=self.cookie_var, show="•")
        self.cookie_entry.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.show_cookie_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            cookie_row,
            text="Show",
            variable=self.show_cookie_var,
            command=self._toggle_cookie_visibility,
        ).pack(side=tk.LEFT, padx=(8, 0))

        pack_row = ttk.Frame(root)
        pack_row.pack(fill=tk.X, pady=(0, 8))
        ttk.Label(pack_row, text="Robux pack rate for money estimate").pack(side=tk.LEFT)
        self.pack_var = tk.StringVar(value=DEFAULT_PACK)
        ttk.Combobox(
            pack_row,
            textvariable=self.pack_var,
            values=list(ROBUX_PACKS.keys()),
            state="readonly",
            width=28,
        ).pack(side=tk.LEFT, padx=(8, 0))

        buttons = ttk.Frame(root)
        buttons.pack(fill=tk.X, pady=(0, 8))
        self.analyze_btn = ttk.Button(
            buttons, text="Analyze spending", command=self._start_analyze
        )
        self.analyze_btn.pack(side=tk.LEFT)
        self.cancel_btn = ttk.Button(
            buttons, text="Cancel", command=self._request_cancel, state=tk.DISABLED
        )
        self.cancel_btn.pack(side=tk.LEFT, padx=(8, 0))

        self.summary_var = tk.StringVar(
            value="Paste your cookie, pick a Robux pack rate, then analyze."
        )
        ttk.Label(root, textvariable=self.summary_var, font=("Segoe UI", 11, "bold")).pack(
            anchor=tk.W, pady=(4, 6)
        )

        self.money_var = tk.StringVar(value="")
        ttk.Label(root, textvariable=self.money_var, font=("Segoe UI", 12)).pack(
            anchor=tk.W, pady=(0, 8)
        )

        self.progress = ttk.Progressbar(root, mode="indeterminate")
        self.progress.pack(fill=tk.X, pady=(0, 8))

        ttk.Label(root, text="Spending by category").pack(anchor=tk.W)
        table_frame = ttk.Frame(root)
        table_frame.pack(fill=tk.BOTH, expand=True, pady=(4, 8))

        columns = ("category", "robux", "share", "eur", "czk")
        self.tree = ttk.Treeview(
            table_frame, columns=columns, show="headings", height=16
        )
        self.tree.heading("category", text="Category")
        self.tree.heading("robux", text="Robux")
        self.tree.heading("share", text="Share")
        self.tree.heading("eur", text="Est. EUR")
        self.tree.heading("czk", text="Est. CZK")
        self.tree.column("category", width=280, anchor=tk.W)
        self.tree.column("robux", width=100, anchor=tk.E)
        self.tree.column("share", width=80, anchor=tk.E)
        self.tree.column("eur", width=100, anchor=tk.E)
        self.tree.column("czk", width=110, anchor=tk.E)

        scroll = ttk.Scrollbar(table_frame, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scroll.pack(side=tk.RIGHT, fill=tk.Y)

        self.status_var = tk.StringVar(
            value="Ready. Money estimates depend on which Robux pack rate you choose."
        )
        ttk.Label(root, textvariable=self.status_var, wraplength=840).pack(
            anchor=tk.W, pady=(4, 0)
        )

        note = ttk.Label(
            root,
            text="Note: Roblox may not return your entire lifetime history. "
            "EUR/CZK are estimates from the selected Robux pack + live FX rates.",
            foreground="#555555",
            wraplength=840,
        )
        note.pack(anchor=tk.W, pady=(8, 0))

    def _toggle_cookie_visibility(self) -> None:
        self.cookie_entry.configure(show="" if self.show_cookie_var.get() else "•")

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self.analyze_btn.configure(state=tk.DISABLED if busy else tk.NORMAL)
        self.cancel_btn.configure(state=tk.NORMAL if busy else tk.DISABLED)
        if busy:
            self.progress.start(12)
        else:
            self.progress.stop()

    def _set_status(self, text: str) -> None:
        self.after(0, lambda: self.status_var.set(text))

    def _request_cancel(self) -> None:
        self._cancel.set()
        self._set_status("Cancel requested...")

    def _on_close(self) -> None:
        if self._busy:
            if not messagebox.askyesno("Quit", "Analysis is still running. Quit anyway?"):
                return
            self._cancel.set()
        self.destroy()

    def _cookie(self) -> str:
        return self.cookie_var.get().strip().strip('"').strip("'")

    def _clear_table(self) -> None:
        for row in self.tree.get_children():
            self.tree.delete(row)

    def _start_analyze(self) -> None:
        if self._busy:
            return
        cookie = self._cookie()
        if not cookie:
            messagebox.showerror("Missing cookie", "Paste your .ROBLOSECURITY cookie.")
            return

        pack_name = self.pack_var.get()
        if pack_name not in ROBUX_PACKS:
            messagebox.showerror("Invalid pack", "Pick a Robux pack rate.")
            return

        self._cancel.clear()
        self._set_busy(True)
        self._clear_table()
        self.summary_var.set("Analyzing purchases...")
        self.money_var.set("")
        self._set_status("Starting...")

        def worker() -> None:
            try:
                client = RobloxSession(cookie, log=self._set_status)
                user = client.get_authenticated_user()
                user_id = int(user["id"])
                username = user.get("name") or str(user_id)
                balance = client.get_robux_balance()
                self._set_status(f"Signed in as {username}. Loading purchases...")

                purchases = fetch_purchases(
                    client,
                    user_id,
                    log=self._set_status,
                    should_cancel=self._cancel.is_set,
                )
                summary = summarize_spending(purchases)
                self._set_status("Fetching EUR/CZK exchange rates...")
                fx = fetch_fx_rates(log=self._set_status)
                money = estimate_money(summary["total_robux"], pack_name, fx)

                self.after(
                    0,
                    lambda: self._show_results(
                        username=username,
                        balance=balance,
                        summary=summary,
                        money=money,
                        pack_name=pack_name,
                        fx=fx,
                    ),
                )
            except Exception as exc:  # noqa: BLE001
                self._set_status(f"Error: {exc}")
                self.after(0, lambda: messagebox.showerror("Analyze failed", str(exc)))
            finally:
                self.after(0, lambda: self._set_busy(False))

        threading.Thread(target=worker, daemon=True).start()

    def _show_results(
        self,
        *,
        username: str,
        balance: int | None,
        summary: dict[str, Any],
        money: dict[str, float],
        pack_name: str,
        fx: dict[str, float],
    ) -> None:
        total = int(summary["total_robux"])
        count = int(summary["purchase_count"])
        balance_text = f"{balance:,} R$ on hand" if balance is not None else "balance unknown"

        self.summary_var.set(
            f"{username}: spent {total:,} Robux across {count:,} purchases "
            f"({balance_text})"
        )
        self.money_var.set(
            f"Estimated cash value using {pack_name}:\n"
            f"€ {money['EUR']:,.2f}   ·   {money['CZK']:,.2f} Kč   ·   $ {money['USD']:,.2f}"
        )

        self._clear_table()
        rate = usd_per_robux(pack_name)
        for category, robux in summary["by_category"]:
            share = (robux / total * 100.0) if total else 0.0
            usd = robux * rate
            eur = usd * fx["EUR"]
            czk = usd * fx["CZK"]
            self.tree.insert(
                "",
                tk.END,
                values=(
                    category,
                    f"{robux:,}",
                    f"{share:.1f}%",
                    f"€ {eur:,.2f}",
                    f"{czk:,.2f} Kč",
                ),
            )

        if not summary["by_category"]:
            self._set_status("No Robux purchases found in returned history.")
        else:
            top = summary["by_category"][0]
            self._set_status(
                f"Top category: {top[0]} ({top[1]:,} R$). "
                f"FX used: 1 USD = {fx['EUR']:.4f} EUR = {fx['CZK']:.2f} CZK."
            )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Analyze Roblox Robux spending.")
    parser.add_argument("--cli", action="store_true", help="Run in terminal mode.")
    parser.add_argument(
        "--pack",
        default=DEFAULT_PACK,
        choices=list(ROBUX_PACKS.keys()),
        help="Robux pack rate for money estimate.",
    )
    return parser.parse_args()


def run_cli(args: argparse.Namespace) -> int:
    load_dotenv()
    cookie = os.getenv("ROBLOSECURITY", "").strip().strip('"').strip("'")
    if not cookie:
        print("Missing ROBLOSECURITY in env/.env")
        return 1

    def log(message: str) -> None:
        print(message)

    client = RobloxSession(cookie, log=log)
    user = client.get_authenticated_user()
    user_id = int(user["id"])
    purchases = fetch_purchases(client, user_id, log=log)
    summary = summarize_spending(purchases)
    fx = fetch_fx_rates(log=log)
    money = estimate_money(summary["total_robux"], args.pack, fx)

    print()
    print(f"User: {user.get('name')} ({user_id})")
    print(f"Total Robux spent: {summary['total_robux']:,}")
    print(f"Purchases counted: {summary['purchase_count']:,}")
    print(f"Est. EUR: € {money['EUR']:,.2f}")
    print(f"Est. CZK: {money['CZK']:,.2f} Kč")
    print(f"Est. USD: $ {money['USD']:,.2f}")
    print("\nBy category:")
    for category, robux in summary["by_category"]:
        print(f"  {category}: {robux:,} R$")
    return 0


def main() -> int:
    args = parse_args()
    if args.cli:
        return run_cli(args)
    app = SpendingAnalyzerApp()
    app.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
