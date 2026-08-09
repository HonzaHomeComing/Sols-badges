#!/usr/bin/env python3
"""Claim free Roblox UGC catalog items.

Defaults to 3D UGC (hats/hair/accessories/Limited U) from all creators.
Classic 2D image shirts/pants are skipped unless enabled.

Window flow:
1. Paste your .ROBLOSECURITY cookie
2. Scan for free on-sale UGC items
3. Review the list
4. Press Agree to claim them
"""

from __future__ import annotations

import argparse
import os
import sys
import threading
import time
import tkinter as tk
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from tkinter import messagebox, ttk
from typing import Any, Callable

import requests
from dotenv import load_dotenv

CATALOG_SEARCH = "https://catalog.roblox.com/v2/search/items/details"
AUTH_PROBE_URL = "https://auth.roblox.com/v2/logout"
USERS_URL = "https://users.roblox.com/v1/users/authenticated"
PURCHASE_URL = "https://economy.roblox.com/v1/purchases/products/{product_id}"
COLLECTIBLE_DETAILS = "https://apis.roblox.com/marketplace-items/v1/items/details"
COLLECTIBLE_PURCHASE = (
    "https://apis.roblox.com/marketplace-sales/v1/item/{collectible_item_id}/purchase-item"
)
OWNED_URL = (
    "https://inventory.roblox.com/v1/users/{user_id}/items/{item_type}/{item_id}/is-owned"
)

DEFAULT_CLAIM_WORKERS = 8
DEFAULT_MAX_PAGES = 40  # 40 * 120 = up to ~4800 items per scan pass

# Classic 2D "image" clothing — excluded by default.
CLASSIC_IMAGE_CLOTHING_TYPE_IDS = [
    2,  # Classic T-Shirt
    11,  # Classic Shirt
    12,  # Classic Pants
]

# 3D UGC accessories / layered clothing / gear (no classic image shirts).
UGC_3D_ASSET_TYPE_IDS = [
    8,  # Hat
    19,  # Gear
    41,  # Hair
    42,  # Face accessory
    43,  # Neck
    44,  # Shoulder
    45,  # Front
    46,  # Back
    47,  # Waist
    64,  # TShirtAccessory (3D layered, not classic image)
    65,  # ShirtAccessory
    66,  # PantsAccessory
    67,  # JacketAccessory
    68,  # SweaterAccessory
    69,  # ShortsAccessory
    70,  # LeftShoeAccessory
    71,  # RightShoeAccessory
    72,  # DressSkirtAccessory
]

LogFn = Callable[[str], None]


class RobloxSession:
    def __init__(self, cookie: str, log: LogFn | None = None) -> None:
        self.log = log or (lambda _msg: None)
        self.cookie = cookie
        self._csrf_lock = threading.Lock()
        self._csrf_token = ""
        self._local = threading.local()
        self._base_headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/127.0.0.0 Safari/537.36"
            ),
            "Accept": "application/json, text/plain, */*",
            "Origin": "https://www.roblox.com",
            "Referer": "https://www.roblox.com/",
            "Content-Type": "application/json; charset=utf-8",
        }
        self._ensure_csrf()

    def _new_session(self) -> requests.Session:
        session = requests.Session()
        session.cookies[".ROBLOSECURITY"] = self.cookie
        session.headers.update(self._base_headers)
        if self._csrf_token:
            session.headers["X-CSRF-TOKEN"] = self._csrf_token
        return session

    def _session(self) -> requests.Session:
        session = getattr(self._local, "session", None)
        if session is None:
            session = self._new_session()
            self._local.session = session
        elif self._csrf_token and session.headers.get("X-CSRF-TOKEN") != self._csrf_token:
            session.headers["X-CSRF-TOKEN"] = self._csrf_token
        return session

    def _ensure_csrf(self) -> None:
        response = self._session().post(AUTH_PROBE_URL, timeout=30)
        token = response.headers.get("x-csrf-token")
        if not token:
            raise RuntimeError(
                "Could not obtain X-CSRF-TOKEN. Check that ROBLOSECURITY is valid."
            )
        with self._csrf_lock:
            self._csrf_token = token
        self._session().headers["X-CSRF-TOKEN"] = token

    def get_authenticated_user_id(self) -> int:
        response = self.request("GET", USERS_URL)
        if response.status_code != 200:
            raise RuntimeError(
                f"Failed to resolve authenticated user ({response.status_code}): "
                f"{response.text}"
            )
        return int(response.json()["id"])

    def request(
        self,
        method: str,
        url: str,
        *,
        retries: int = 8,
        **kwargs: Any,
    ) -> requests.Response:
        response = self._session().request(method, url, timeout=30, **kwargs)
        for attempt in range(retries):
            if response.status_code == 403 and "x-csrf-token" in response.headers:
                token = response.headers["x-csrf-token"]
                with self._csrf_lock:
                    self._csrf_token = token
                self._session().headers["X-CSRF-TOKEN"] = token
                response = self._session().request(method, url, timeout=30, **kwargs)
                continue

            if response.status_code != 429:
                return response

            retry_after = response.headers.get("Retry-After")
            try:
                wait = (
                    float(retry_after) if retry_after else min(0.35 * (2**attempt), 5.0)
                )
            except ValueError:
                wait = min(0.35 * (2**attempt), 5.0)

            self.log(f"Rate limited. Waiting {wait:.1f}s...")
            time.sleep(wait)
            response = self._session().request(method, url, timeout=30, **kwargs)

        return response


def is_claimable_free_item(item: dict[str, Any]) -> bool:
    price = item.get("price")
    try:
        if price is None or int(price) != 0:
            return False
    except (TypeError, ValueError):
        return False

    price_status = str(item.get("priceStatus") or "").strip().lower()
    if price_status and price_status not in {"free"}:
        return False

    if not item.get("productId") and not item.get("collectibleItemId"):
        return False

    restrictions = set(item.get("itemRestrictions") or [])
    is_collectible = bool(item.get("collectibleItemId")) or ("Collectible" in restrictions)

    try:
        total_qty = int(item.get("totalQuantity") or 0)
        units = item.get("unitsAvailableForConsumption")
        units_i = int(units) if units is not None else None
    except (TypeError, ValueError):
        total_qty = 0
        units_i = None

    # Sold-out Limited U ("No Resellers" / 0 remaining).
    if total_qty > 0 and units_i is not None and units_i <= 0:
        return False

    sale_location = str(item.get("saleLocationType") or "")
    if sale_location in {"ExperiencesDevApiOnly", "ExperienceByPlaceIdOnly"}:
        # Many free Limited U items are experience-gated. Still list in-stock free
        # collectibles so Agree can try the collectible purchase API.
        if not (is_collectible and units_i is not None and units_i > 0):
            return False

    return True


def asset_type_ids_for_scan(*, include_classic_shirts: bool) -> list[int]:
    types = list(UGC_3D_ASSET_TYPE_IDS)
    if include_classic_shirts:
        types.extend(CLASSIC_IMAGE_CLOTHING_TYPE_IDS)
    return types


def item_label(item: dict[str, Any]) -> str:
    creator = item.get("creatorName") or item.get("creatorTargetId") or "unknown"
    item_type = item.get("itemType") or "Asset"
    return (
        f"{item.get('name')}  |  by {creator}  |  "
        f"{item_type} {item.get('id')}  |  product {item.get('productId')}"
    )


def _scan_catalog_pass(
    client: RobloxSession,
    *,
    asset_types: list[int],
    sales_type_filter: int | None,
    roblox_only: bool,
    include_classic_shirts: bool,
    max_pages: int,
    found: dict[tuple[str, int], dict[str, Any]],
    log: LogFn,
    should_cancel: Callable[[], bool],
    pass_name: str,
) -> None:
    cursor: str | None = ""
    page = 0

    while True:
        if should_cancel():
            raise RuntimeError("Cancelled.")
        if max_pages > 0 and page >= max_pages:
            break

        params: list[tuple[str, str | int]] = [
            ("MaxPrice", 0),
            ("MinPrice", 0),
            ("limit", 120),
            ("SortType", 3),
            ("IncludeNotForSale", "false"),
        ]
        if sales_type_filter is not None:
            params.append(("SalesTypeFilter", sales_type_filter))
        for asset_type in asset_types:
            params.append(("AssetTypeIds", asset_type))
        if roblox_only:
            params.extend([("CreatorType", 1), ("CreatorTargetId", 1)])
        if cursor:
            params.append(("cursor", cursor))

        response = client.request("GET", CATALOG_SEARCH, params=params)
        if response.status_code != 200:
            raise RuntimeError(
                f"Catalog search failed ({response.status_code}): {response.text}"
            )

        payload = response.json()
        page_data = payload.get("data") or []
        page += 1

        for item in page_data:
            if not is_claimable_free_item(item):
                continue
            asset_type = item.get("assetType")
            if (
                not include_classic_shirts
                and asset_type in CLASSIC_IMAGE_CLOTHING_TYPE_IDS
            ):
                continue
            key = (str(item.get("itemType") or "Asset"), int(item["id"]))
            found[key] = item

        log(
            f"[{pass_name}] page {page} · claimable free items so far: {len(found)}"
        )
        cursor = payload.get("nextPageCursor")
        if not cursor:
            break


def scan_free_items(
    client: RobloxSession,
    *,
    roblox_only: bool,
    include_classic_shirts: bool,
    max_pages: int,
    log: LogFn | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> list[dict[str, Any]]:
    log = log or (lambda _msg: None)
    should_cancel = should_cancel or (lambda: False)

    found: dict[tuple[str, int], dict[str, Any]] = {}
    asset_types = asset_type_ids_for_scan(
        include_classic_shirts=include_classic_shirts
    )

    # SalesTypeFilter 2 = Limited / Limited U collectibles (community free UGC).
    # SalesTypeFilter 1 = standard non-limited catalog freebies.
    passes: list[tuple[str, int | None]] = [
        ("limited-ugc", 2),
        ("standard-free", 1),
    ]
    if roblox_only:
        passes = [("roblox-free", 1)]

    for pass_name, sales_type in passes:
        if should_cancel():
            raise RuntimeError("Cancelled.")
        log(f"Scanning {pass_name}...")
        _scan_catalog_pass(
            client,
            asset_types=asset_types,
            sales_type_filter=sales_type,
            roblox_only=roblox_only,
            include_classic_shirts=include_classic_shirts,
            max_pages=max_pages,
            found=found,
            log=log,
            should_cancel=should_cancel,
            pass_name=pass_name,
        )

    return list(found.values())


def is_owned(client: RobloxSession, user_id: int, item: dict[str, Any]) -> bool:
    item_type = str(item.get("itemType") or "Asset")
    item_id = int(item["id"])
    response = client.request(
        "GET",
        OWNED_URL.format(user_id=user_id, item_type=item_type, item_id=item_id),
    )
    if response.status_code != 200:
        return False
    data = response.json()
    if isinstance(data, bool):
        return data
    return bool(data)


def filter_unowned(
    client: RobloxSession,
    user_id: int,
    items: list[dict[str, Any]],
    *,
    workers: int = 12,
    log: LogFn | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> list[dict[str, Any]]:
    log = log or (lambda _msg: None)
    should_cancel = should_cancel or (lambda: False)
    unowned: list[dict[str, Any]] = []
    checked = 0
    lock = threading.Lock()

    def one(item: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        if should_cancel():
            return item, True
        return item, is_owned(client, user_id, item)

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futures = [pool.submit(one, item) for item in items]
        for future in as_completed(futures):
            if should_cancel():
                break
            item, owned = future.result()
            with lock:
                checked += 1
                if not owned:
                    unowned.append(item)
                if checked % 25 == 0 or checked == len(items):
                    log(f"Ownership check {checked}/{len(items)} · unowned {len(unowned)}")

    return unowned


def _collectible_product_id(client: RobloxSession, collectible_item_id: str) -> str | None:
    response = client.request(
        "POST",
        COLLECTIBLE_DETAILS,
        json={"itemIds": [collectible_item_id]},
    )
    if response.status_code != 200:
        return None
    data = response.json()
    if not data:
        return None
    return data[0].get("collectibleProductId")


def claim_item(
    client: RobloxSession,
    user_id: int,
    item: dict[str, Any],
) -> tuple[bool, str]:
    collectible_item_id = item.get("collectibleItemId")
    product_id = item.get("productId")
    seller_id = int(item.get("creatorTargetId") or 1)
    creator_type = str(item.get("creatorType") or "User")
    price = int(item.get("price") or 0)

    # Newer collectible catalog items need the marketplace-sales purchase flow.
    if collectible_item_id:
        collectible_product_id = _collectible_product_id(client, str(collectible_item_id))
        if not collectible_product_id:
            # Fall through to legacy product purchase if possible.
            collectible_product_id = None
        else:
            payload = {
                "collectibleItemId": collectible_item_id,
                "expectedCurrency": 1,
                "expectedPrice": price,
                "expectedPurchaserId": str(user_id),
                "expectedPurchaserType": "User",
                "expectedSellerId": seller_id,
                "expectedSellerType": creator_type if creator_type in {"User", "Group"} else "User",
                "idempotencyKey": str(uuid.uuid4()),
                "collectibleProductId": collectible_product_id,
            }
            response = client.request(
                "POST",
                COLLECTIBLE_PURCHASE.format(collectible_item_id=collectible_item_id),
                json=payload,
            )
            if response.status_code == 200:
                body = response.json()
                if body.get("purchased") is True or body.get("reason") in {
                    "Success",
                    "AlreadyOwned",
                }:
                    reason = body.get("reason") or "Success"
                    return True, str(reason)
                return False, str(body)
            # If collectible purchase fails hard, try legacy below when productId exists.
            if not product_id:
                return False, f"{response.status_code}: {response.text}"

    if not product_id:
        return False, "Missing productId"

    response = client.request(
        "POST",
        PURCHASE_URL.format(product_id=int(product_id)),
        json={
            "expectedCurrency": 1,
            "expectedPrice": price,
            "expectedSellerId": seller_id,
        },
    )
    if response.status_code != 200:
        return False, f"{response.status_code}: {response.text}"

    body = response.json()
    if body.get("purchased") is True or body.get("reason") in {"Success", "AlreadyOwned"}:
        return True, str(body.get("reason") or "Success")
    return False, str(body)


def claim_items_fast(
    client: RobloxSession,
    user_id: int,
    items: list[dict[str, Any]],
    *,
    workers: int = DEFAULT_CLAIM_WORKERS,
    should_cancel: Callable[[], bool] | None = None,
    on_progress: Callable[[int, int, int, str], None] | None = None,
) -> tuple[int, int, list[dict[str, Any]]]:
    should_cancel = should_cancel or (lambda: False)
    on_progress = on_progress or (lambda *_args: None)

    claimed = 0
    failed = 0
    pending: list[dict[str, Any]] = []
    done = 0
    lock = threading.Lock()

    def one(item: dict[str, Any]) -> tuple[dict[str, Any], bool, str]:
        if should_cancel():
            return item, False, "cancelled"
        ok, reason = claim_item(client, user_id, item)
        return item, ok, reason

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futures = [pool.submit(one, item) for item in items]
        for future in as_completed(futures):
            item, ok, reason = future.result()
            with lock:
                if reason == "cancelled" or should_cancel():
                    pending.append(item)
                    continue
                done += 1
                if ok:
                    claimed += 1
                    latest = f"{item.get('name')} ({reason})"
                else:
                    failed += 1
                    pending.append(item)
                    latest = f"FAILED {item.get('name')}: {reason}"
                on_progress(done, claimed, failed, latest)

    return claimed, failed, pending


class FreeItemClaimerApp(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("Roblox Free Item Claimer")
        self.geometry("880x680")
        self.minsize(740, 580)

        self._worker: threading.Thread | None = None
        self._cancel = threading.Event()
        self._items: list[dict[str, Any]] = []
        self._user_id: int | None = None
        self._busy = False

        load_dotenv()
        self._build_ui()
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    def _build_ui(self) -> None:
        root = ttk.Frame(self, padding=14)
        root.pack(fill=tk.BOTH, expand=True)

        ttk.Label(
            root,
            text="1) Paste cookie  →  2) Scan free items  →  3) Press Agree",
            font=("Segoe UI", 12, "bold"),
        ).pack(anchor=tk.W)
        ttk.Label(
            root,
            text="Finds free UGC 3D items (hats, hair, accessories, Limited U, etc). "
            "Skips classic image shirts/pants.",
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

        options = ttk.Frame(root)
        options.pack(fill=tk.X, pady=(0, 8))
        self.skip_owned_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(
            options,
            text="Skip already owned",
            variable=self.skip_owned_var,
        ).pack(side=tk.LEFT)
        self.include_classic_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            options,
            text="Include classic image shirts/pants",
            variable=self.include_classic_var,
        ).pack(side=tk.LEFT, padx=(12, 0))
        self.roblox_only_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            options,
            text="Roblox official only",
            variable=self.roblox_only_var,
        ).pack(side=tk.LEFT, padx=(12, 0))

        pages_row = ttk.Frame(root)
        pages_row.pack(fill=tk.X, pady=(0, 8))
        ttk.Label(pages_row, text="Max scan pages").pack(side=tk.LEFT)
        self.max_pages_var = tk.IntVar(value=DEFAULT_MAX_PAGES)
        self.max_pages_label = ttk.Label(pages_row, text=str(DEFAULT_MAX_PAGES), width=4)
        self.max_pages_scale = ttk.Scale(pages_row, from_=5, to=200, orient=tk.HORIZONTAL)
        self.max_pages_scale.set(DEFAULT_MAX_PAGES)
        self.max_pages_scale.configure(command=self._on_pages_slide)
        self.max_pages_scale.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(8, 8))
        self.max_pages_label.pack(side=tk.LEFT)
        ttk.Label(pages_row, text="(120 items/page)").pack(side=tk.LEFT, padx=(6, 0))

        buttons = ttk.Frame(root)
        buttons.pack(fill=tk.X, pady=(0, 8))
        self.scan_btn = ttk.Button(
            buttons, text="Find free items", command=self._start_scan
        )
        self.scan_btn.pack(side=tk.LEFT)
        self.agree_btn = ttk.Button(
            buttons,
            text="Agree — claim listed items",
            command=self._start_claim,
            state=tk.DISABLED,
        )
        self.agree_btn.pack(side=tk.LEFT, padx=(8, 0))
        self.cancel_btn = ttk.Button(
            buttons, text="Cancel", command=self._request_cancel, state=tk.DISABLED
        )
        self.cancel_btn.pack(side=tk.LEFT, padx=(8, 0))

        speed_row = ttk.Frame(root)
        speed_row.pack(fill=tk.X, pady=(0, 8))
        ttk.Label(speed_row, text="Speed (parallel claims)").pack(side=tk.LEFT)
        self.workers_var = tk.IntVar(value=DEFAULT_CLAIM_WORKERS)
        self.workers_label = ttk.Label(
            speed_row, text=str(DEFAULT_CLAIM_WORKERS), width=3
        )
        self.workers_scale = ttk.Scale(speed_row, from_=1, to=20, orient=tk.HORIZONTAL)
        self.workers_scale.set(DEFAULT_CLAIM_WORKERS)
        self.workers_scale.configure(command=self._on_workers_slide)
        self.workers_scale.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(8, 8))
        self.workers_label.pack(side=tk.LEFT)

        self.summary_var = tk.StringVar(
            value="Paste your cookie, then click Find free items."
        )
        ttk.Label(root, textvariable=self.summary_var).pack(anchor=tk.W, pady=(0, 4))
        self.progress = ttk.Progressbar(root, mode="determinate")
        self.progress.pack(fill=tk.X, pady=(0, 8))

        ttk.Label(root, text="Free items that WILL be claimed").pack(anchor=tk.W)
        list_frame = ttk.Frame(root)
        list_frame.pack(fill=tk.BOTH, expand=True, pady=(4, 8))
        self.item_list = tk.Listbox(list_frame, activestyle="none")
        scrollbar = ttk.Scrollbar(
            list_frame, orient=tk.VERTICAL, command=self.item_list.yview
        )
        self.item_list.configure(yscrollcommand=scrollbar.set)
        self.item_list.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        self.status_var = tk.StringVar(value="Ready.")
        ttk.Label(root, textvariable=self.status_var).pack(anchor=tk.W)

    def _on_pages_slide(self, _value: str) -> None:
        pages = max(5, int(round(float(self.max_pages_scale.get()))))
        self.max_pages_var.set(pages)
        self.max_pages_label.configure(text=str(pages))

    def _on_workers_slide(self, _value: str) -> None:
        workers = max(1, int(round(float(self.workers_scale.get()))))
        self.workers_var.set(workers)
        self.workers_label.configure(text=str(workers))

    def _toggle_cookie_visibility(self) -> None:
        self.cookie_entry.configure(show="" if self.show_cookie_var.get() else "•")

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self.scan_btn.configure(state=tk.DISABLED if busy else tk.NORMAL)
        self.cancel_btn.configure(state=tk.NORMAL if busy else tk.DISABLED)
        if busy:
            self.agree_btn.configure(state=tk.DISABLED)
        else:
            self.agree_btn.configure(state=tk.NORMAL if self._items else tk.DISABLED)

    def _set_status(self, text: str) -> None:
        self.after(0, lambda: self.status_var.set(text))

    def _set_summary(self, text: str) -> None:
        self.after(0, lambda: self.summary_var.set(text))

    def _set_progress(self, value: float, maximum: float | None = None) -> None:
        def update() -> None:
            if maximum is not None:
                self.progress.configure(maximum=max(maximum, 1), value=value)
            else:
                self.progress.configure(value=value)

        self.after(0, update)

    def _fill_list(self, items: list[dict[str, Any]]) -> None:
        def fill() -> None:
            self.item_list.delete(0, tk.END)
            for item in items:
                self.item_list.insert(tk.END, item_label(item))

        self.after(0, fill)

    def _request_cancel(self) -> None:
        self._cancel.set()
        self._set_status("Cancel requested...")

    def _on_close(self) -> None:
        if self._busy:
            if not messagebox.askyesno("Quit", "A task is still running. Quit anyway?"):
                return
            self._cancel.set()
        self.destroy()

    def _cookie(self) -> str:
        return self.cookie_var.get().strip().strip('"').strip("'")

    def _start_scan(self) -> None:
        if self._busy:
            return
        cookie = self._cookie()
        if not cookie:
            messagebox.showerror("Missing cookie", "Paste your .ROBLOSECURITY cookie.")
            return

        self._cancel.clear()
        self._items = []
        self._fill_list([])
        self._set_busy(True)
        self._set_progress(0, 1)
        self._set_status("Scanning catalog for free items...")
        self._set_summary("Loading free items...")

        roblox_only = bool(self.roblox_only_var.get())
        include_classic = bool(self.include_classic_var.get())
        skip_owned = bool(self.skip_owned_var.get())
        max_pages = max(5, int(self.max_pages_var.get()))

        def worker() -> None:
            try:
                client = RobloxSession(cookie, log=self._set_status)
                user_id = client.get_authenticated_user_id()
                self._user_id = user_id
                self._set_status(f"Signed in as user {user_id}. Scanning...")

                items = scan_free_items(
                    client,
                    roblox_only=roblox_only,
                    include_classic_shirts=include_classic,
                    max_pages=max_pages,
                    log=self._set_status,
                    should_cancel=self._cancel.is_set,
                )

                if skip_owned and items:
                    self._set_status("Checking which items you already own...")
                    items = filter_unowned(
                        client,
                        user_id,
                        items,
                        log=self._set_status,
                        should_cancel=self._cancel.is_set,
                    )

                self._items = items
                self._fill_list(items)
                self._set_progress(1, 1)
                if roblox_only:
                    scope = "Roblox official"
                elif include_classic:
                    scope = "UGC + classic"
                else:
                    scope = "UGC 3D"
                self._set_summary(
                    f"Will CLAIM {len(items)} free {scope} items"
                    + (" (unowned only)." if skip_owned else ".")
                )
                if items:
                    self._set_status(
                        f"Review the list, then press Agree to claim {len(items)} items."
                    )
                else:
                    self._set_status("No claimable free items found with current filters.")
            except Exception as exc:  # noqa: BLE001 - show in UI
                self._set_status(f"Error: {exc}")
                self.after(0, lambda: messagebox.showerror("Scan failed", str(exc)))
            finally:
                self.after(0, lambda: self._set_busy(False))

        self._worker = threading.Thread(target=worker, daemon=True)
        self._worker.start()

    def _start_claim(self) -> None:
        if self._busy:
            return
        if not self._items:
            messagebox.showinfo("Nothing to claim", "Find free items first.")
            return

        workers = max(1, int(self.workers_var.get()))
        if not messagebox.askyesno(
            "Agree to claim?",
            f"Claim these {len(self._items)} free UGC items?\n\n"
            f"Speed: {workers} parallel claims.\n"
            "Only free (0 Robux) items will be purchased.\n\n"
            "Note: some Limited U freebies are experience-only and may fail here.",
        ):
            return

        cookie = self._cookie()
        if not cookie:
            messagebox.showerror("Missing cookie", "Paste your .ROBLOSECURITY cookie.")
            return

        to_claim = list(self._items)
        user_id = self._user_id
        self._cancel.clear()
        self._set_busy(True)
        self._set_progress(0, len(to_claim))
        self._set_status(f"Claiming {len(to_claim)} items...")

        def worker() -> None:
            started = time.time()
            last_ui = 0.0
            try:
                client = RobloxSession(cookie, log=self._set_status)
                if user_id is None:
                    resolved_user_id = client.get_authenticated_user_id()
                else:
                    resolved_user_id = user_id

                def on_progress(
                    done: int, claimed: int, failed: int, latest: str
                ) -> None:
                    nonlocal last_ui
                    now = time.time()
                    if done < len(to_claim) and failed == 0 and now - last_ui < 0.05:
                        return
                    last_ui = now
                    self._set_progress(done, len(to_claim))
                    rate = claimed / max(now - started, 0.001)
                    self._set_status(
                        f"Claimed {claimed}/{len(to_claim)} "
                        f"({rate:.1f}/s, failed {failed}) · {latest}"
                    )

                claimed, failed, pending = claim_items_fast(
                    client,
                    resolved_user_id,
                    to_claim,
                    workers=workers,
                    should_cancel=self._cancel.is_set,
                    on_progress=on_progress,
                )
                self._items = pending
                self._fill_list(pending)
                elapsed = time.time() - started
                self._set_summary(
                    f"Done in {elapsed:.1f}s. Claimed {claimed}. Failed {failed}."
                )
                self._set_status("Finished.")
                if failed:
                    self.after(
                        0,
                        lambda: messagebox.showwarning(
                            "Finished with errors",
                            f"Claimed {claimed}, failed {failed}.",
                        ),
                    )
                else:
                    self.after(
                        0,
                        lambda: messagebox.showinfo(
                            "Done",
                            f"Claimed {claimed} free items in {elapsed:.1f}s.",
                        ),
                    )
            except Exception as exc:  # noqa: BLE001 - show in UI
                self._set_status(f"Error: {exc}")
                self.after(0, lambda: messagebox.showerror("Claim failed", str(exc)))
            finally:
                self.after(0, lambda: self._set_busy(False))

        self._worker = threading.Thread(target=worker, daemon=True)
        self._worker.start()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Claim free Roblox catalog items.")
    parser.add_argument("--cli", action="store_true", help="Use terminal mode.")
    parser.add_argument("--claim", action="store_true", help="CLI: actually claim.")
    parser.add_argument("--yes", action="store_true", help="CLI: skip confirm.")
    parser.add_argument(
        "--roblox-only",
        action="store_true",
        help="CLI: only Roblox official items (default is all creators / UGC).",
    )
    parser.add_argument(
        "--include-classic-shirts",
        action="store_true",
        help="CLI: also include classic 2D image shirts/pants/t-shirts.",
    )
    parser.add_argument(
        "--max-pages",
        type=int,
        default=DEFAULT_MAX_PAGES,
        help=f"CLI: max catalog pages (default {DEFAULT_MAX_PAGES}).",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=DEFAULT_CLAIM_WORKERS,
        help=f"CLI: parallel claim workers (default {DEFAULT_CLAIM_WORKERS}).",
    )
    return parser.parse_args()


def run_cli(args: argparse.Namespace) -> int:
    load_dotenv()
    cookie = os.getenv("ROBLOSECURITY", "").strip().strip('"').strip("'")
    if not cookie:
        print("Missing ROBLOSECURITY in env/.env", file=sys.stderr)
        return 1

    def log(message: str) -> None:
        print(message)

    client = RobloxSession(cookie, log=log)
    user_id = client.get_authenticated_user_id()
    log(f"Signed in as {user_id}")
    items = scan_free_items(
        client,
        roblox_only=args.roblox_only,
        include_classic_shirts=args.include_classic_shirts,
        max_pages=args.max_pages,
        log=log,
    )
    items = filter_unowned(client, user_id, items, log=log)
    log(f"Claimable free UGC items: {len(items)}")
    for item in items[:50]:
        log(f"- {item_label(item)}")
    if len(items) > 50:
        log(f"... and {len(items) - 50} more")

    if not items:
        return 0
    if not args.claim:
        log("Dry-run only. Re-run with --claim to purchase.")
        return 0
    if not args.yes:
        answer = input(f"Agree to claim {len(items)} free items? [y/N] ").strip().lower()
        if answer not in {"y", "yes"}:
            log("Aborted.")
            return 0

    claimed, failed, _pending = claim_items_fast(
        client,
        user_id,
        items,
        workers=max(1, args.workers),
        on_progress=lambda done, claimed_count, failed_count, latest: log(
            f"[{done}/{len(items)}] claimed={claimed_count} failed={failed_count} · {latest}"
        ),
    )
    log(f"Done. Claimed {claimed}, failed {failed}.")
    return 0 if failed == 0 else 2


def main() -> int:
    args = parse_args()
    if (
        args.cli
        or args.claim
        or args.yes
        or args.roblox_only
        or args.include_classic_shirts
    ):
        return run_cli(args)
    app = FreeItemClaimerApp()
    app.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
