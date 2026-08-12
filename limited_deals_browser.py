#!/usr/bin/env python3
"""Browse cheap Roblox limiteds with in-app previews.

- Scans marketplace limited / Limited U items
- Skips free (0 R$) items
- Max price is user-chosen (not capped at 50)
- Loads 100 limiteds per page, then continues from the saved cursor
- Persists cursor token + progress so reopen resumes where you left off
- Shows large thumbnails in the window
- Click an item to open it in Google Chrome
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import threading
import time
import tkinter as tk
import webbrowser
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Any, Callable

import requests
from PIL import Image, ImageTk

CATALOG_SEARCH = "https://catalog.roblox.com/v2/search/items/details"
THUMBNAILS_URL = "https://thumbnails.roblox.com/v1/assets"
CATALOG_PAGE = "https://www.roblox.com/catalog/{asset_id}/"

DEFAULT_MAX_PRICE = 50
SPIN_MAX_PRICE = 10_000_000
PAGE_SIZE = 100
# Soft safety cap so a stuck API cursor cannot loop forever.
MAX_API_PAGES_PER_BATCH = 80
THUMB_SIZE = 200
CARD_PAD = 10
GRID_COLS = 4

STATE_PATH = Path(__file__).with_name("limited_deals_browser_state.json")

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

# Fields kept when persisting items to disk.
ITEM_SAVE_KEYS = (
    "id",
    "name",
    "creatorName",
    "price",
    "lowestPrice",
    "lowestResalePrice",
    "priceStatus",
    "itemType",
    "assetType",
    "itemRestrictions",
    "_effectivePrice",
)

LogFn = Callable[[str], None]


@dataclass
class ScanBatchResult:
    items: list[dict[str, Any]]
    next_cursor: str | None
    exhausted: bool
    api_pages_scanned: int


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
    """Best current buy price. Free-listed items are 0 (and get skipped)."""
    status = str(item.get("priceStatus") or "").strip().lower()
    # User asked to skip free items entirely.
    if status == "free":
        return 0

    price = _int_or_none(item.get("price"))
    lowest = _int_or_none(item.get("lowestPrice"))
    resale = _int_or_none(item.get("lowestResalePrice"))

    if price == 0 and (resale is None or resale <= 0):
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


def serialize_item(item: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key in ITEM_SAVE_KEYS:
        if key in item:
            out[key] = item[key]
    if "_effectivePrice" not in out:
        out["_effectivePrice"] = effective_price(item)
    return out


def load_state(path: Path = STATE_PATH) -> dict[str, Any] | None:
    try:
        if not path.is_file():
            return None
        with path.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
        if not isinstance(data, dict):
            return None
        return data
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        return None


def save_state(state: dict[str, Any], path: Path = STATE_PATH) -> None:
    tmp_path = path.with_suffix(".tmp")
    with tmp_path.open("w", encoding="utf-8") as handle:
        json.dump(state, handle, ensure_ascii=False, indent=2)
    tmp_path.replace(path)


def scan_limited_batch(
    *,
    max_price: int,
    start_cursor: str | None = None,
    already_seen: set[int] | None = None,
    target_count: int = PAGE_SIZE,
    log: LogFn | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> ScanBatchResult:
    """Scan until `target_count` new paid limiteds are found, or the catalog ends."""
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

    found: list[dict[str, Any]] = []
    seen = set(already_seen or ())
    cursor: str | None = start_cursor or ""
    api_pages = 0
    exhausted = False

    while len(found) < target_count:
        if should_cancel():
            raise RuntimeError("Cancelled.")
        if api_pages >= MAX_API_PAGES_PER_BATCH:
            log(
                f"Stopped after {MAX_API_PAGES_PER_BATCH} API pages "
                f"with {len(found)}/{target_count} new limiteds."
            )
            break

        params: list[tuple[str, str | int]] = [
            # Keep MinPrice=0 in the API (MinPrice=1 returns empty from Roblox),
            # then skip free items in is_cheap_limited().
            ("MaxPrice", max_price),
            ("MinPrice", 0),
            ("limit", 120),
            # Relevance returns far more paid limiteds than "Updated" before the
            # catalog cursor ends, so paging to 100-item batches actually works.
            ("SortType", 0),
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
        api_pages += 1

        for item in page_data:
            if not is_cheap_limited(item, max_price):
                continue
            asset_id = int(item["id"])
            if asset_id in seen:
                continue
            item["_effectivePrice"] = effective_price(item)
            seen.add(asset_id)
            found.append(item)
            if len(found) >= target_count:
                break

        log(
            f"API page {api_pages} · batch {len(found)}/{target_count} "
            f"· total known {len(seen)}"
        )
        cursor = payload.get("nextPageCursor")
        if not cursor:
            exhausted = True
            break

    found.sort(
        key=lambda i: (
            i.get("_effectivePrice") is None,
            i.get("_effectivePrice"),
            i.get("name") or "",
        )
    )
    next_cursor = None if exhausted else (cursor or None)
    return ScanBatchResult(
        items=found,
        next_cursor=next_cursor,
        exhausted=exhausted or not next_cursor,
        api_pages_scanned=api_pages,
    )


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


def download_images(
    thumb_urls: dict[int, str],
    *,
    log: LogFn | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> dict[int, Image.Image]:
    log = log or (lambda _msg: None)
    should_cancel = should_cancel or (lambda: False)
    images: dict[int, Image.Image] = {}
    if not thumb_urls:
        return images

    def one(asset_id: int, url: str) -> tuple[int, Image.Image | None]:
        return asset_id, download_image(url)

    with ThreadPoolExecutor(max_workers=12) as pool:
        futures = [
            pool.submit(one, asset_id, url) for asset_id, url in thumb_urls.items()
        ]
        done = 0
        for future in as_completed(futures):
            if should_cancel():
                break
            asset_id, image = future.result()
            done += 1
            if image is not None:
                images[asset_id] = image
            if done % 10 == 0 or done == len(futures):
                log(f"Downloaded previews {done}/{len(futures)}")
    return images


class LimitedDealsApp(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("Roblox Limited Deals Browser")
        self.geometry("1280x860")
        self.minsize(1100, 720)

        self._cancel = threading.Event()
        self._busy = False
        self._items: list[dict[str, Any]] = []
        self._seen_ids: set[int] = set()
        self._cursor_token: str | None = None
        self._exhausted = False
        self._scan_max_price: int | None = None
        self._page_count = 0
        self._photo_refs: list[ImageTk.PhotoImage] = []
        self._card_widgets: list[tk.Widget] = []
        self._load_more_btn: ttk.Button | None = None
        self._restoring = False

        self._build_ui()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(100, self._restore_saved_state)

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
            text=(
                "Loads 100 paid limiteds at a time (skips free) · scroll down for "
                "the next page · progress & cursor token are saved automatically"
            ),
        ).pack(anchor=tk.W, pady=(2, 12))

        controls = ttk.Frame(root)
        controls.pack(fill=tk.X, pady=(0, 8))

        ttk.Label(controls, text="Max price (R$)").pack(side=tk.LEFT)
        self.max_price_var = tk.IntVar(value=DEFAULT_MAX_PRICE)
        ttk.Spinbox(
            controls,
            from_=1,
            to=SPIN_MAX_PRICE,
            width=10,
            textvariable=self.max_price_var,
        ).pack(side=tk.LEFT, padx=(6, 16))

        self.scan_btn = ttk.Button(
            controls, text="Scan marketplace", command=self._start_fresh_scan
        )
        self.scan_btn.pack(side=tk.LEFT)

        self.cancel_btn = ttk.Button(
            controls, text="Cancel", command=self._request_cancel, state=tk.DISABLED
        )
        self.cancel_btn.pack(side=tk.LEFT, padx=(8, 0))

        self.clear_btn = ttk.Button(
            controls, text="Clear saved", command=self._clear_saved
        )
        self.clear_btn.pack(side=tk.LEFT, padx=(8, 0))

        self.summary_var = tk.StringVar(
            value="Click Scan marketplace to load the first 100 limiteds."
        )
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
        self.clear_btn.configure(state=tk.DISABLED if busy else tk.NORMAL)
        if self._load_more_btn is not None:
            can_load = (not busy) and (not self._exhausted) and bool(self._cursor_token)
            self._load_more_btn.configure(state=tk.NORMAL if can_load else tk.DISABLED)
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
        self._persist_state()
        self.destroy()

    def _clear_cards(self) -> None:
        for widget in self._card_widgets:
            widget.destroy()
        self._card_widgets.clear()
        self._photo_refs.clear()
        self._load_more_btn = None

    def _persist_state(self) -> None:
        if self._restoring:
            return
        try:
            max_price = int(self.max_price_var.get())
        except (TypeError, ValueError, tk.TclError):
            max_price = self._scan_max_price or DEFAULT_MAX_PRICE

        state = {
            "version": 1,
            "max_price": max_price,
            "scan_max_price": self._scan_max_price,
            "cursor_token": self._cursor_token,
            "exhausted": self._exhausted,
            "page_count": self._page_count,
            "seen_ids": sorted(self._seen_ids),
            "items": [serialize_item(item) for item in self._items],
        }
        try:
            save_state(state)
        except OSError as exc:
            self._set_status(f"Could not save progress: {exc}")

    def _clear_saved(self) -> None:
        if self._busy:
            return
        if not messagebox.askyesno(
            "Clear saved",
            "Clear the saved cursor token, progress, and item list?",
        ):
            return
        self._items = []
        self._seen_ids = set()
        self._cursor_token = None
        self._exhausted = False
        self._scan_max_price = None
        self._page_count = 0
        self._clear_cards()
        try:
            if STATE_PATH.is_file():
                STATE_PATH.unlink()
        except OSError as exc:
            messagebox.showerror("Clear failed", str(exc))
            return
        self._set_summary("Saved progress cleared. Click Scan marketplace to start again.")
        self._set_status("Ready.")

    def _restore_saved_state(self) -> None:
        state = load_state()
        if not state:
            return

        items_raw = state.get("items") or []
        if not isinstance(items_raw, list) or not items_raw:
            # Still restore max price / token if present.
            max_price = _int_or_none(state.get("max_price"))
            if max_price is not None:
                self.max_price_var.set(max(1, min(SPIN_MAX_PRICE, max_price)))
            self._cursor_token = state.get("cursor_token") or None
            self._exhausted = bool(state.get("exhausted"))
            return

        self._restoring = True
        try:
            max_price = _int_or_none(state.get("max_price")) or DEFAULT_MAX_PRICE
            max_price = max(1, min(SPIN_MAX_PRICE, max_price))
            self.max_price_var.set(max_price)
            self._scan_max_price = _int_or_none(state.get("scan_max_price")) or max_price
            self._cursor_token = state.get("cursor_token") or None
            self._exhausted = bool(state.get("exhausted"))
            self._page_count = max(0, _int_or_none(state.get("page_count")) or 0)

            items: list[dict[str, Any]] = []
            for raw in items_raw:
                if not isinstance(raw, dict) or raw.get("id") is None:
                    continue
                item = dict(raw)
                item["_effectivePrice"] = item.get("_effectivePrice") or effective_price(
                    item
                )
                items.append(item)

            seen_raw = state.get("seen_ids") or []
            self._seen_ids = {
                int(x) for x in seen_raw if _int_or_none(x) is not None
            } | {int(i["id"]) for i in items}
            self._items = items
        finally:
            self._restoring = False

        if not self._items:
            return

        self._set_summary(
            f"Restored {len(self._items)} limiteds from last session. "
            "Loading previews..."
        )
        self._set_status("Restoring saved progress...")
        self._set_busy(True)

        def worker() -> None:
            try:
                thumb_urls = fetch_thumbnails(
                    [int(i["id"]) for i in self._items],
                    log=self._set_status,
                )
                images = download_images(
                    thumb_urls,
                    log=self._set_status,
                    should_cancel=self._cancel.is_set,
                )
                self.after(
                    0,
                    lambda: self._render_grid(
                        self._items,
                        images,
                        replace=True,
                        max_price=self._scan_max_price or max_price,
                    ),
                )
            except Exception as exc:  # noqa: BLE001
                self._set_status(f"Restore error: {exc}")
                self.after(
                    0,
                    lambda: messagebox.showerror("Restore failed", str(exc)),
                )
            finally:
                self.after(0, lambda: self._set_busy(False))

        threading.Thread(target=worker, daemon=True).start()

    def _read_max_price(self) -> int | None:
        try:
            max_price = int(self.max_price_var.get())
        except (TypeError, ValueError, tk.TclError):
            messagebox.showerror("Invalid input", "Max price must be a number.")
            return None
        max_price = max(1, min(SPIN_MAX_PRICE, max_price))
        self.max_price_var.set(max_price)
        return max_price

    def _start_fresh_scan(self) -> None:
        if self._busy:
            return
        max_price = self._read_max_price()
        if max_price is None:
            return

        self._cancel.clear()
        self._items = []
        self._seen_ids = set()
        self._cursor_token = None
        self._exhausted = False
        self._scan_max_price = max_price
        self._page_count = 0
        self._clear_cards()
        self._set_summary("Scanning marketplace for the first 100 limiteds...")
        self._run_batch_scan(append=False, max_price=max_price)

    def _load_next_page(self) -> None:
        if self._busy:
            return
        if self._exhausted or not self._cursor_token:
            messagebox.showinfo(
                "No more pages",
                "There are no more limiteds to load for this scan.",
            )
            return

        max_price = self._read_max_price()
        if max_price is None:
            return

        if self._scan_max_price is not None and max_price != self._scan_max_price:
            if not messagebox.askyesno(
                "Max price changed",
                "Max price changed since this scan started.\n\n"
                "Continue from the saved cursor with the new max price?\n"
                "(Choose No, then click Scan marketplace for a fresh scan.)",
            ):
                return
            self._scan_max_price = max_price

        self._cancel.clear()
        self._set_summary(
            f"Loading page {self._page_count + 1} (next {PAGE_SIZE} limiteds)..."
        )
        self._run_batch_scan(append=True, max_price=max_price)

    def _run_batch_scan(self, *, append: bool, max_price: int) -> None:
        self._set_busy(True)
        self._set_status(
            "Continuing from saved cursor..."
            if append and self._cursor_token
            else "Searching limiteds..."
        )

        start_cursor = self._cursor_token if append else None
        already_seen = set(self._seen_ids)

        def worker() -> None:
            try:
                batch = scan_limited_batch(
                    max_price=max_price,
                    start_cursor=start_cursor,
                    already_seen=already_seen,
                    target_count=PAGE_SIZE,
                    log=self._set_status,
                    should_cancel=self._cancel.is_set,
                )

                if not batch.items and not append:
                    self._cursor_token = batch.next_cursor
                    self._exhausted = batch.exhausted
                    self._persist_state()
                    self._set_summary("No limiteds found in that price range.")
                    self._set_status("Done.")
                    return

                if not batch.items and append:
                    self._cursor_token = batch.next_cursor
                    self._exhausted = True
                    self._persist_state()
                    self._set_summary(
                        f"Showing {len(self._items)} limiteds — marketplace has no more."
                    )
                    self._set_status("No more limiteds.")
                    self.after(0, self._refresh_load_more_button)
                    return

                self._set_status(f"Fetching thumbnails for {len(batch.items)} items...")
                thumb_urls = fetch_thumbnails(
                    [int(i["id"]) for i in batch.items],
                    log=self._set_status,
                )
                self._set_status("Downloading preview images...")
                images = download_images(
                    thumb_urls,
                    log=self._set_status,
                    should_cancel=self._cancel.is_set,
                )

                def apply() -> None:
                    self._cursor_token = batch.next_cursor
                    self._exhausted = batch.exhausted
                    self._page_count += 1
                    if append:
                        self._items.extend(batch.items)
                    else:
                        self._items = list(batch.items)
                    self._seen_ids.update(int(i["id"]) for i in batch.items)
                    self._render_grid(
                        batch.items if append else self._items,
                        images,
                        replace=not append,
                        max_price=max_price,
                    )
                    self._persist_state()

                self.after(0, apply)
            except Exception as exc:  # noqa: BLE001
                self._set_status(f"Error: {exc}")
                self.after(0, lambda: messagebox.showerror("Scan failed", str(exc)))
            finally:
                self.after(0, lambda: self._set_busy(False))

        threading.Thread(target=worker, daemon=True).start()

    def _refresh_load_more_button(self) -> None:
        if self._load_more_btn is None:
            return
        if self._exhausted or not self._cursor_token:
            self._load_more_btn.configure(
                text="No more pages",
                state=tk.DISABLED,
            )
        else:
            self._load_more_btn.configure(
                text=f"Load page {self._page_count + 1} (next {PAGE_SIZE})",
                state=tk.DISABLED if self._busy else tk.NORMAL,
            )

    def _place_load_more_button(self, next_row: int) -> None:
        if self._load_more_btn is not None:
            self._load_more_btn.destroy()

        label = (
            "No more pages"
            if self._exhausted or not self._cursor_token
            else f"Load page {self._page_count + 1} (next {PAGE_SIZE})"
        )
        btn = ttk.Button(
            self.cards_frame,
            text=label,
            command=self._load_next_page,
        )
        btn.grid(
            row=next_row,
            column=0,
            columnspan=GRID_COLS,
            sticky="ew",
            padx=CARD_PAD,
            pady=(CARD_PAD, CARD_PAD * 2),
        )
        if self._exhausted or not self._cursor_token or self._busy:
            btn.configure(state=tk.DISABLED)
        self._load_more_btn = btn
        self._card_widgets.append(btn)

    def _render_grid(
        self,
        items: list[dict[str, Any]],
        images: dict[int, Image.Image],
        *,
        replace: bool,
        max_price: int,
    ) -> None:
        if replace:
            self._clear_cards()
        else:
            # Remove old load-more button before appending cards.
            if self._load_more_btn is not None:
                self._load_more_btn.destroy()
                if self._load_more_btn in self._card_widgets:
                    self._card_widgets.remove(self._load_more_btn)
                self._load_more_btn = None

        existing_cards = sum(
            1 for w in self._card_widgets if isinstance(w, tk.Frame)
        )

        for offset, item in enumerate(items):
            index = existing_cards + offset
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

        for col in range(GRID_COLS):
            self.cards_frame.columnconfigure(col, weight=1)

        card_count = sum(
            1 for w in self._card_widgets if not isinstance(w, ttk.Button)
        )
        next_row = (card_count + GRID_COLS - 1) // GRID_COLS if card_count else 0
        self._place_load_more_button(next_row)

        more_hint = (
            "Scroll down and load the next page to continue."
            if not self._exhausted and self._cursor_token
            else "Marketplace scan is complete for this search."
        )
        self._set_summary(
            f"Showing {len(self._items)} limiteds "
            f"(page {max(self._page_count, 1)}) at 1–{max_price} R$ (free skipped). "
            f"{more_hint}"
        )
        self._set_status("Done." if not self._restoring else "Restored saved progress.")

    def _open_item(self, url: str, name: str) -> None:
        self._set_status(f"Opening in Chrome: {name}")
        open_in_chrome(url)


def main() -> int:
    # Optional CLI dry scan
    if len(sys.argv) > 1 and sys.argv[1] == "--cli-scan":
        batch = scan_limited_batch(
            max_price=DEFAULT_MAX_PRICE,
            target_count=PAGE_SIZE,
            log=print,
        )
        print(
            f"Found {len(batch.items)} · cursor={'yes' if batch.next_cursor else 'no'} "
            f"· exhausted={batch.exhausted}"
        )
        for item in batch.items[:20]:
            print(item.get("_effectivePrice"), item.get("name"), item.get("id"))
        return 0

    app = LimitedDealsApp()
    app.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
