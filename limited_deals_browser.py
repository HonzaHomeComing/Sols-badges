#!/usr/bin/env python3
"""Browse cheap Roblox limiteds (1–50 Robux) with in-app previews.

- Scans marketplace limited / Limited U items
- Skips free (0 R$) items
- Shows large thumbnails in the window
- Click an item to open it in Google Chrome
"""

from __future__ import annotations

import io
import os
import subprocess
import sys
import threading
import time
import tkinter as tk
import webbrowser
from concurrent.futures import ThreadPoolExecutor, as_completed
from tkinter import messagebox, ttk
from typing import Any, Callable

import requests
from PIL import Image, ImageTk

CATALOG_SEARCH = "https://catalog.roblox.com/v2/search/items/details"
THUMBNAILS_URL = "https://thumbnails.roblox.com/v1/assets"
CATALOG_PAGE = "https://www.roblox.com/catalog/{asset_id}/"

DEFAULT_MAX_PRICE = 50
DEFAULT_MAX_PAGES = 25
THUMB_SIZE = 200
CARD_PAD = 10
GRID_COLS = 4

# Avatar item types where cheap limiteds commonly appear.
ASSET_TYPE_IDS = [
    8,  # Hat
    19,  # Gear
    41,  # Hair
    42,  # Face accessory
    43,  # Neck
    44,  # Shoulder
    45,  # Front
    46,  # Back
    47,  # Waist
    64,  # TShirtAccessory
    65,  # ShirtAccessory
    66,  # PantsAccessory
    67,  # JacketAccessory
    68,  # SweaterAccessory
    69,  # ShortsAccessory
    70,  # LeftShoe
    71,  # RightShoe
    72,  # DressSkirt
]

LogFn = Callable[[str], None]


def open_in_chrome(url: str) -> None:
    candidates = [
        os.environ.get("CHROME_PATH", ""),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        "/usr/bin/google-chrome",
        "/usr/bin/google-chrome-stable",
        "/usr/bin/chromium-browser",
        "/usr/bin/chromium",
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    ]
    for path in candidates:
        if path and os.path.exists(path):
            subprocess.Popen([path, url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return
    # Fallback if Chrome isn't found in common paths.
    webbrowser.open(url)


def _int_or_none(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def effective_price(item: dict[str, Any]) -> int | None:
    """Best current buy price. Free claimable items are 0 (and get skipped)."""
    status = str(item.get("priceStatus") or "").strip().lower()
    price = _int_or_none(item.get("price"))
    lowest = _int_or_none(item.get("lowestPrice"))
    resale = _int_or_none(item.get("lowestResalePrice"))
    units = _int_or_none(item.get("unitsAvailableForConsumption"))
    total_qty = _int_or_none(item.get("totalQuantity")) or 0

    # Still freely claimable / listed as Free with stock left.
    if status == "free" or price == 0:
        still_free = status == "free" and (
            units is None or units > 0 or total_qty == 0
        )
        if still_free or (price == 0 and status == "free"):
            return 0
        # Sold-out free limited: use resale if available.
        if resale is not None and resale > 0:
            return resale
        return 0

    for value in (price, lowest, resale):
        if value is not None and value > 0:
            return value
    return None


def is_cheap_limited(item: dict[str, Any], max_price: int) -> bool:
    price = effective_price(item)
    # Skip freebies; only show paid limiteds in the 1..max_price range.
    if price is None or price < 1 or price > max_price:
        return False
    return True


def scan_limited_deals(
    *,
    max_price: int,
    max_pages: int,
    log: LogFn | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> list[dict[str, Any]]:
    log = log or (lambda _msg: None)
    should_cancel = should_cancel or (lambda: False)
    session = requests.Session()
    session.headers.update(
        {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/127.0.0.0 Safari/537.36"
            ),
            "Accept": "application/json",
        }
    )

    found: dict[int, dict[str, Any]] = {}
    cursor: str | None = ""
    page = 0

    while True:
        if should_cancel():
            raise RuntimeError("Cancelled.")
        if max_pages > 0 and page >= max_pages:
            break

        params: list[tuple[str, str | int]] = [
            # Keep MinPrice=0 in the API (MinPrice=1 returns empty from Roblox),
            # then skip free items in is_cheap_limited().
            ("MaxPrice", max_price),
            ("MinPrice", 0),
            ("limit", 120),
            ("SortType", 3),
            ("SalesTypeFilter", 2),  # Limited / Limited U / collectibles
            ("IncludeNotForSale", "false"),
        ]
        for asset_type in ASSET_TYPE_IDS:
            params.append(("AssetTypeIds", asset_type))
        if cursor:
            params.append(("cursor", cursor))

        response = session.get(CATALOG_SEARCH, params=params, timeout=30)
        if response.status_code == 429:
            log("Rate limited. Waiting 2s...")
            time.sleep(2)
            continue
        if response.status_code != 200:
            raise RuntimeError(
                f"Catalog search failed ({response.status_code}): {response.text}"
            )

        payload = response.json()
        page_data = payload.get("data") or []
        page += 1

        for item in page_data:
            if not is_cheap_limited(item, max_price):
                continue
            asset_id = int(item["id"])
            item["_effectivePrice"] = effective_price(item)
            found[asset_id] = item

        log(f"Scanned page {page} · deals found: {len(found)}")
        cursor = payload.get("nextPageCursor")
        if not cursor:
            break

    items = list(found.values())
    items.sort(key=lambda i: (i.get("_effectivePrice") is None, i.get("_effectivePrice"), i.get("name") or ""))
    return items


def fetch_thumbnails(asset_ids: list[int], log: LogFn | None = None) -> dict[int, str]:
    log = log or (lambda _msg: None)
    session = requests.Session()
    urls: dict[int, str] = {}

    for i in range(0, len(asset_ids), 20):
        chunk = asset_ids[i : i + 20]
        response = session.get(
            THUMBNAILS_URL,
            params={
                "assetIds": ",".join(str(x) for x in chunk),
                "size": "420x420",
                "format": "Png",
                "isCircular": "false",
            },
            timeout=30,
        )
        if response.status_code == 429:
            log("Thumbnail rate limit. Waiting 2s...")
            time.sleep(2)
            response = session.get(
                THUMBNAILS_URL,
                params={
                    "assetIds": ",".join(str(x) for x in chunk),
                    "size": "420x420",
                    "format": "Png",
                    "isCircular": "false",
                },
                timeout=30,
            )
        if response.status_code != 200:
            log(f"Thumbnail fetch failed ({response.status_code})")
            continue
        for entry in response.json().get("data") or []:
            if entry.get("state") == "Completed" and entry.get("imageUrl"):
                urls[int(entry["targetId"])] = entry["imageUrl"]
        log(f"Loaded thumbnail URLs {min(i + 20, len(asset_ids))}/{len(asset_ids)}")

    return urls


def download_image(url: str) -> Image.Image | None:
    try:
        response = requests.get(url, timeout=30)
        if response.status_code != 200:
            return None
        image = Image.open(io.BytesIO(response.content)).convert("RGBA")
        return image.resize((THUMB_SIZE, THUMB_SIZE), Image.Resampling.LANCZOS)
    except Exception:  # noqa: BLE001
        return None


class LimitedDealsApp(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("Roblox Limited Deals Browser (1–50 R$)")
        self.geometry("1280x860")
        self.minsize(1100, 720)

        self._cancel = threading.Event()
        self._busy = False
        self._items: list[dict[str, Any]] = []
        self._photo_refs: list[ImageTk.PhotoImage] = []
        self._card_widgets: list[tk.Widget] = []

        self._build_ui()
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    def _build_ui(self) -> None:
        root = ttk.Frame(self, padding=14)
        root.pack(fill=tk.BOTH, expand=True)

        ttk.Label(
            root,
            text="Limited deals browser",
            font=("Segoe UI", 16, "bold"),
        ).pack(anchor=tk.W)
        ttk.Label(
            root,
            text="Scans marketplace limiteds priced 1–50 Robux (skips free) · click any item to open it in Chrome",
        ).pack(anchor=tk.W, pady=(2, 12))

        controls = ttk.Frame(root)
        controls.pack(fill=tk.X, pady=(0, 8))

        ttk.Label(controls, text="Max price (R$)").pack(side=tk.LEFT)
        self.max_price_var = tk.IntVar(value=DEFAULT_MAX_PRICE)
        ttk.Spinbox(
            controls,
            from_=1,
            to=50,
            width=6,
            textvariable=self.max_price_var,
        ).pack(side=tk.LEFT, padx=(6, 16))

        ttk.Label(controls, text="Max pages").pack(side=tk.LEFT)
        self.max_pages_var = tk.IntVar(value=DEFAULT_MAX_PAGES)
        ttk.Spinbox(
            controls,
            from_=1,
            to=200,
            width=6,
            textvariable=self.max_pages_var,
        ).pack(side=tk.LEFT, padx=(6, 16))

        self.scan_btn = ttk.Button(controls, text="Scan marketplace", command=self._start_scan)
        self.scan_btn.pack(side=tk.LEFT)

        self.cancel_btn = ttk.Button(
            controls, text="Cancel", command=self._request_cancel, state=tk.DISABLED
        )
        self.cancel_btn.pack(side=tk.LEFT, padx=(8, 0))

        self.summary_var = tk.StringVar(value="Click Scan marketplace to load cheap limiteds.")
        ttk.Label(root, textvariable=self.summary_var).pack(anchor=tk.W, pady=(0, 6))

        self.progress = ttk.Progressbar(root, mode="indeterminate")
        self.progress.pack(fill=tk.X, pady=(0, 8))

        # Scrollable thumbnail grid
        grid_wrap = ttk.Frame(root)
        grid_wrap.pack(fill=tk.BOTH, expand=True)

        self.canvas = tk.Canvas(grid_wrap, highlightthickness=0, background="#1e1e1e")
        scrollbar = ttk.Scrollbar(grid_wrap, orient=tk.VERTICAL, command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        self.canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        self.cards_frame = ttk.Frame(self.canvas)
        self._canvas_window = self.canvas.create_window(
            (0, 0), window=self.cards_frame, anchor="nw"
        )
        self.cards_frame.bind(
            "<Configure>",
            lambda _e: self.canvas.configure(scrollregion=self.canvas.bbox("all")),
        )
        self.canvas.bind(
            "<Configure>",
            lambda e: self.canvas.itemconfigure(self._canvas_window, width=e.width),
        )
        self.canvas.bind_all("<MouseWheel>", self._on_mousewheel)
        self.canvas.bind_all("<Button-4>", self._on_mousewheel_linux)
        self.canvas.bind_all("<Button-5>", self._on_mousewheel_linux)

        self.status_var = tk.StringVar(value="Ready.")
        ttk.Label(root, textvariable=self.status_var).pack(anchor=tk.W, pady=(8, 0))

    def _on_mousewheel(self, event: tk.Event) -> None:
        self.canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")

    def _on_mousewheel_linux(self, event: tk.Event) -> None:
        self.canvas.yview_scroll(-1 if event.num == 4 else 1, "units")

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self.scan_btn.configure(state=tk.DISABLED if busy else tk.NORMAL)
        self.cancel_btn.configure(state=tk.NORMAL if busy else tk.DISABLED)
        if busy:
            self.progress.start(12)
        else:
            self.progress.stop()

    def _set_status(self, text: str) -> None:
        self.after(0, lambda: self.status_var.set(text))

    def _set_summary(self, text: str) -> None:
        self.after(0, lambda: self.summary_var.set(text))

    def _request_cancel(self) -> None:
        self._cancel.set()
        self._set_status("Cancel requested...")

    def _on_close(self) -> None:
        if self._busy:
            if not messagebox.askyesno("Quit", "A scan is still running. Quit anyway?"):
                return
            self._cancel.set()
        self.destroy()

    def _clear_cards(self) -> None:
        for widget in self._card_widgets:
            widget.destroy()
        self._card_widgets.clear()
        self._photo_refs.clear()

    def _start_scan(self) -> None:
        if self._busy:
            return
        try:
            max_price = int(self.max_price_var.get())
            max_pages = int(self.max_pages_var.get())
        except (TypeError, ValueError, tk.TclError):
            messagebox.showerror("Invalid input", "Max price and pages must be numbers.")
            return

        max_price = max(1, min(50, max_price))
        max_pages = max(1, max_pages)
        self.max_price_var.set(max_price)

        self._cancel.clear()
        self._set_busy(True)
        self._clear_cards()
        self._set_summary("Scanning marketplace...")
        self._set_status("Searching limiteds...")

        def worker() -> None:
            try:
                items = scan_limited_deals(
                    max_price=max_price,
                    max_pages=max_pages,
                    log=self._set_status,
                    should_cancel=self._cancel.is_set,
                )
                self._items = items
                if not items:
                    self._set_summary("No limiteds found in that price range.")
                    self._set_status("Done.")
                    return

                self._set_status(f"Fetching thumbnails for {len(items)} items...")
                thumb_urls = fetch_thumbnails(
                    [int(i["id"]) for i in items],
                    log=self._set_status,
                )

                self._set_status("Downloading preview images...")
                images: dict[int, Image.Image] = {}

                def one(asset_id: int, url: str) -> tuple[int, Image.Image | None]:
                    return asset_id, download_image(url)

                with ThreadPoolExecutor(max_workers=12) as pool:
                    futures = [
                        pool.submit(one, asset_id, url)
                        for asset_id, url in thumb_urls.items()
                    ]
                    done = 0
                    for future in as_completed(futures):
                        if self._cancel.is_set():
                            break
                        asset_id, image = future.result()
                        done += 1
                        if image is not None:
                            images[asset_id] = image
                        if done % 10 == 0 or done == len(futures):
                            self._set_status(
                                f"Downloaded previews {done}/{len(futures)}"
                            )

                self.after(0, lambda: self._render_grid(items, images, max_price))
            except Exception as exc:  # noqa: BLE001
                self._set_status(f"Error: {exc}")
                self.after(0, lambda: messagebox.showerror("Scan failed", str(exc)))
            finally:
                self.after(0, lambda: self._set_busy(False))

        threading.Thread(target=worker, daemon=True).start()

    def _render_grid(
        self,
        items: list[dict[str, Any]],
        images: dict[int, Image.Image],
        max_price: int,
    ) -> None:
        self._clear_cards()
        shown = 0

        for index, item in enumerate(items):
            asset_id = int(item["id"])
            price = item.get("_effectivePrice")
            creator = item.get("creatorName") or "unknown"
            name = item.get("name") or f"Item {asset_id}"
            url = CATALOG_PAGE.format(asset_id=asset_id)

            card = tk.Frame(
                self.cards_frame,
                bg="#2b2b2b",
                highlightbackground="#3c3c3c",
                highlightthickness=1,
                padx=8,
                pady=8,
                cursor="hand2",
            )
            row, col = divmod(index, GRID_COLS)
            card.grid(row=row, column=col, padx=CARD_PAD, pady=CARD_PAD, sticky="nsew")

            if asset_id in images:
                photo = ImageTk.PhotoImage(images[asset_id])
                self._photo_refs.append(photo)
                image_label = tk.Label(card, image=photo, bg="#2b2b2b", cursor="hand2")
            else:
                image_label = tk.Label(
                    card,
                    text="No preview",
                    width=24,
                    height=12,
                    bg="#2b2b2b",
                    fg="#aaaaaa",
                    cursor="hand2",
                )
            image_label.pack()

            price_text = f"{price} R$"
            title = tk.Label(
                card,
                text=name[:42] + ("…" if len(name) > 42 else ""),
                bg="#2b2b2b",
                fg="#ffffff",
                font=("Segoe UI", 10, "bold"),
                wraplength=THUMB_SIZE + 20,
                cursor="hand2",
            )
            title.pack(pady=(8, 2))

            meta = tk.Label(
                card,
                text=f"{price_text}  ·  {creator}",
                bg="#2b2b2b",
                fg="#cfcfcf",
                font=("Segoe UI", 9),
                wraplength=THUMB_SIZE + 20,
                cursor="hand2",
            )
            meta.pack()

            tip = tk.Label(
                card,
                text="Click to open in Chrome",
                bg="#2b2b2b",
                fg="#8ab4f8",
                font=("Segoe UI", 8),
                cursor="hand2",
            )
            tip.pack(pady=(4, 0))

            def bind_open(widget: tk.Widget, target: str = url, label: str = name) -> None:
                widget.bind("<Button-1>", lambda _e, u=target, n=label: self._open_item(u, n))

            for widget in (card, image_label, title, meta, tip):
                bind_open(widget)

            self._card_widgets.append(card)
            shown += 1

        for col in range(GRID_COLS):
            self.cards_frame.columnconfigure(col, weight=1)

        self._set_summary(
            f"Showing {shown} limiteds at 1–{max_price} R$ (free skipped). "
            "Click any card to open in Chrome."
        )
        self._set_status("Done.")

    def _open_item(self, url: str, name: str) -> None:
        self._set_status(f"Opening in Chrome: {name}")
        open_in_chrome(url)


def main() -> int:
    # Optional CLI dry scan
    if len(sys.argv) > 1 and sys.argv[1] == "--cli-scan":
        items = scan_limited_deals(max_price=DEFAULT_MAX_PRICE, max_pages=2, log=print)
        print(f"Found {len(items)}")
        for item in items[:20]:
            print(item.get("_effectivePrice"), item.get("name"), item.get("id"))
        return 0

    app = LimitedDealsApp()
    app.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
