#!/usr/bin/env python3
"""Delete Roblox badges that were not created by Sol's Studio.

Window flow:
1. Paste your .ROBLOSECURITY cookie
2. Click Find badges
3. Review the full list of badges that will be deleted
4. Press Agree to delete them

Sol's Studio badges (group 8509669) are kept.
"""

from __future__ import annotations

import argparse
import os
import sys
import threading
import time
import tkinter as tk
from concurrent.futures import ThreadPoolExecutor, as_completed
from tkinter import messagebox, ttk
from typing import Any, Callable

import requests
from dotenv import load_dotenv

SOLS_STUDIO_GROUP_ID = 8509669
BADGES_BASE = "https://badges.roblox.com"
AUTH_PROBE_URL = "https://auth.roblox.com/v2/logout"
USERS_URL = "https://users.roblox.com/v1/users/authenticated"

# Parallel deletes — closer to how the browser fires requests.
DEFAULT_DELETE_WORKERS = 12

LogFn = Callable[[str], None]


class RobloxSession:
    """Cookie-authenticated Roblox client with per-thread sessions for parallel deletes."""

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
        # Go as fast as Roblox allows; only slow down when we actually get 429.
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


def is_sols_studio_badge(badge: dict[str, Any]) -> bool:
    creator = badge.get("creator") or {}
    creator_type = str(creator.get("type", "")).lower()
    creator_id = creator.get("id")
    return creator_type == "group" and creator_id == SOLS_STUDIO_GROUP_ID


def fetch_all_badges(
    client: RobloxSession,
    user_id: int,
    log: LogFn | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> list[dict[str, Any]]:
    log = log or (lambda _msg: None)
    should_cancel = should_cancel or (lambda: False)
    badges: list[dict[str, Any]] = []
    cursor: str | None = ""
    page = 0

    while True:
        if should_cancel():
            raise RuntimeError("Cancelled.")

        params: dict[str, Any] = {"limit": 100, "sortOrder": "Asc"}
        if cursor:
            params["cursor"] = cursor

        response = client.request(
            "GET",
            f"{BADGES_BASE}/v1/users/{user_id}/badges",
            params=params,
        )
        if response.status_code != 200:
            raise RuntimeError(
                f"Failed to fetch badges ({response.status_code}): {response.text}"
            )

        payload = response.json()
        page_data = payload.get("data") or []
        badges.extend(page_data)
        page += 1
        log(f"Fetched page {page} ({len(badges)} badges so far)...")

        cursor = payload.get("nextPageCursor")
        if not cursor:
            break

    return badges


def delete_badge(client: RobloxSession, badge_id: int) -> tuple[bool, str]:
    response = client.request("DELETE", f"{BADGES_BASE}/v1/user/badges/{badge_id}")
    if response.status_code == 200:
        return True, ""
    return False, f"{response.status_code}: {response.text}"


def delete_badges_fast(
    client: RobloxSession,
    badges: list[dict[str, Any]],
    *,
    workers: int = DEFAULT_DELETE_WORKERS,
    should_cancel: Callable[[], bool] | None = None,
    on_progress: Callable[[int, int, int, str], None] | None = None,
) -> tuple[int, int, list[dict[str, Any]]]:
    """Delete badges concurrently. Returns (deleted, failed, still_pending)."""
    should_cancel = should_cancel or (lambda: False)
    on_progress = on_progress or (lambda *_args: None)

    deleted = 0
    failed = 0
    pending: list[dict[str, Any]] = []
    done = 0
    lock = threading.Lock()
    cancel_requested = False

    def one(badge: dict[str, Any]) -> tuple[dict[str, Any], bool, str]:
        if should_cancel():
            return badge, False, "cancelled"
        badge_id = int(badge["id"])
        ok, err = delete_badge(client, badge_id)
        return badge, ok, err

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futures = [pool.submit(one, badge) for badge in badges]

        for future in as_completed(futures):
            badge, ok, err = future.result()
            with lock:
                if err == "cancelled" or should_cancel():
                    cancel_requested = True
                    pending.append(badge)
                    continue

                done += 1
                if ok:
                    deleted += 1
                    latest = str(badge.get("name") or badge["id"])
                else:
                    failed += 1
                    pending.append(badge)
                    latest = f"FAILED {badge.get('name')}: {err}"
                on_progress(done, deleted, failed, latest)

    if cancel_requested:
        # De-dupe pending while preserving order as much as possible.
        seen: set[int] = set()
        unique_pending: list[dict[str, Any]] = []
        for badge in pending:
            badge_id = int(badge["id"])
            if badge_id in seen:
                continue
            seen.add(badge_id)
            unique_pending.append(badge)
        pending = unique_pending

    return deleted, failed, pending


def split_badges(
    badges: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    keep = [b for b in badges if is_sols_studio_badge(b)]
    remove = [b for b in badges if not is_sols_studio_badge(b)]
    return keep, remove


def badge_list_label(badge: dict[str, Any]) -> str:
    creator = badge.get("creator") or {}
    creator_name = creator.get("name") or creator.get("id") or "unknown"
    return f"{badge.get('name')}  |  by {creator_name}  |  id {badge['id']}"


class BadgeCleanerApp(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("Sol's Studio Badge Cleaner")
        self.geometry("820x640")
        self.minsize(700, 560)

        self._worker: threading.Thread | None = None
        self._cancel = threading.Event()
        self._keep: list[dict[str, Any]] = []
        self._remove: list[dict[str, Any]] = []
        self._busy = False

        load_dotenv()
        self._build_ui()
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    def _build_ui(self) -> None:
        root = ttk.Frame(self, padding=14)
        root.pack(fill=tk.BOTH, expand=True)

        ttk.Label(
            root,
            text="1) Paste cookie  →  2) See badges to delete  →  3) Press Agree",
            font=("Segoe UI", 12, "bold"),
        ).pack(anchor=tk.W)

        ttk.Label(
            root,
            text="Keeps badges from Sol's Studio. Deletes every other badge.",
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

        buttons = ttk.Frame(root)
        buttons.pack(fill=tk.X, pady=(0, 8))

        self.find_btn = ttk.Button(
            buttons, text="Find badges to delete", command=self._start_scan
        )
        self.find_btn.pack(side=tk.LEFT)

        self.agree_btn = ttk.Button(
            buttons,
            text="Agree — delete listed badges",
            command=self._start_delete,
            state=tk.DISABLED,
        )
        self.agree_btn.pack(side=tk.LEFT, padx=(8, 0))

        self.cancel_btn = ttk.Button(
            buttons, text="Cancel", command=self._request_cancel, state=tk.DISABLED
        )
        self.cancel_btn.pack(side=tk.LEFT, padx=(8, 0))

        speed_row = ttk.Frame(root)
        speed_row.pack(fill=tk.X, pady=(0, 8))
        ttk.Label(speed_row, text="Speed (parallel deletes)").pack(side=tk.LEFT)
        self.workers_var = tk.IntVar(value=DEFAULT_DELETE_WORKERS)
        self.workers_label = ttk.Label(speed_row, text=str(DEFAULT_DELETE_WORKERS), width=3)
        self.workers_scale = ttk.Scale(
            speed_row,
            from_=1,
            to=24,
            orient=tk.HORIZONTAL,
        )
        self.workers_scale.set(DEFAULT_DELETE_WORKERS)
        self.workers_scale.configure(command=self._on_workers_slide)
        self.workers_scale.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(8, 8))
        self.workers_label.pack(side=tk.LEFT)

        self.summary_var = tk.StringVar(
            value="Paste your cookie, then click Find badges to delete."
        )
        ttk.Label(root, textvariable=self.summary_var).pack(anchor=tk.W, pady=(0, 4))

        self.progress = ttk.Progressbar(root, mode="determinate")
        self.progress.pack(fill=tk.X, pady=(0, 8))

        ttk.Label(root, text="Badges that WILL be deleted").pack(anchor=tk.W)
        list_frame = ttk.Frame(root)
        list_frame.pack(fill=tk.BOTH, expand=True, pady=(4, 8))

        self.badge_list = tk.Listbox(list_frame, activestyle="none")
        scrollbar = ttk.Scrollbar(
            list_frame, orient=tk.VERTICAL, command=self.badge_list.yview
        )
        self.badge_list.configure(yscrollcommand=scrollbar.set)
        self.badge_list.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        self.status_var = tk.StringVar(value="Ready.")
        ttk.Label(root, textvariable=self.status_var).pack(anchor=tk.W)

    def _on_workers_slide(self, _value: str) -> None:
        workers = max(1, int(round(float(self.workers_scale.get()))))
        self.workers_var.set(workers)
        self.workers_label.configure(text=str(workers))

    def _toggle_cookie_visibility(self) -> None:
        self.cookie_entry.configure(show="" if self.show_cookie_var.get() else "•")

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self.find_btn.configure(state=tk.DISABLED if busy else tk.NORMAL)
        self.cancel_btn.configure(state=tk.NORMAL if busy else tk.DISABLED)
        if busy:
            self.agree_btn.configure(state=tk.DISABLED)
        else:
            self.agree_btn.configure(state=tk.NORMAL if self._remove else tk.DISABLED)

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

    def _clear_badge_list(self) -> None:
        def clear() -> None:
            self.badge_list.delete(0, tk.END)

        self.after(0, clear)

    def _fill_badge_list(self, badges: list[dict[str, Any]]) -> None:
        def fill() -> None:
            self.badge_list.delete(0, tk.END)
            for badge in badges:
                self.badge_list.insert(tk.END, badge_list_label(badge))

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
        self._keep = []
        self._remove = []
        self._clear_badge_list()
        self._set_busy(True)
        self._set_progress(0, 1)
        self._set_status("Finding badges...")
        self._set_summary("Loading your badges...")

        def worker() -> None:
            try:
                client = RobloxSession(cookie, log=self._set_status)
                user_id = client.get_authenticated_user_id()
                self._set_status(f"Signed in as user {user_id}. Scanning badges...")
                badges = fetch_all_badges(
                    client,
                    user_id,
                    log=self._set_status,
                    should_cancel=self._cancel.is_set,
                )
                keep, remove = split_badges(badges)
                self._keep = keep
                self._remove = remove

                self._fill_badge_list(remove)
                self._set_progress(1, 1)
                self._set_summary(
                    f"Will DELETE {len(remove)} badges. "
                    f"Will KEEP {len(keep)} Sol's Studio badges. "
                    f"(Total scanned: {len(badges)})"
                )

                if remove:
                    self._set_status(
                        f"Review the list below, then press Agree to delete "
                        f"{len(remove)} badges."
                    )
                else:
                    self._set_status(
                        "Nothing to delete. All badges are from Sol's Studio."
                    )
            except Exception as exc:  # noqa: BLE001 - show in UI
                self._set_status(f"Error: {exc}")
                self.after(0, lambda: messagebox.showerror("Scan failed", str(exc)))
            finally:
                self.after(0, lambda: self._set_busy(False))

        self._worker = threading.Thread(target=worker, daemon=True)
        self._worker.start()

    def _start_delete(self) -> None:
        if self._busy:
            return
        if not self._remove:
            messagebox.showinfo("Nothing to delete", "Find badges first.")
            return

        workers = max(1, int(self.workers_var.get()))
        confirmed = messagebox.askyesno(
            "Agree to delete?",
            f"Delete these {len(self._remove)} badges?\n\n"
            f"{len(self._keep)} Sol's Studio badges will stay.\n"
            f"Speed: {workers} parallel deletes.\n\n"
            "This cannot be undone from this app.",
        )
        if not confirmed:
            return

        cookie = self._cookie()
        if not cookie:
            messagebox.showerror("Missing cookie", "Paste your .ROBLOSECURITY cookie.")
            return

        to_remove = list(self._remove)
        keep_count = len(self._keep)
        self._cancel.clear()
        self._set_busy(True)
        self._set_progress(0, len(to_remove))
        self._set_status(
            f"Deleting {len(to_remove)} badges with {workers} parallel requests..."
        )

        def worker() -> None:
            started = time.time()
            last_ui = 0.0
            try:
                client = RobloxSession(cookie, log=self._set_status)

                def on_progress(
                    done: int, deleted: int, failed: int, latest: str
                ) -> None:
                    nonlocal last_ui
                    now = time.time()
                    # Keep UI responsive without flooding it on huge inventories.
                    if (
                        done < len(to_remove)
                        and failed == 0
                        and now - last_ui < 0.05
                    ):
                        return
                    last_ui = now
                    self._set_progress(done, len(to_remove))
                    elapsed = max(now - started, 0.001)
                    rate = deleted / elapsed
                    self._set_status(
                        f"Deleted {deleted}/{len(to_remove)} "
                        f"({rate:.1f}/s, failed {failed}) · {latest}"
                    )

                deleted, failed, pending = delete_badges_fast(
                    client,
                    to_remove,
                    workers=workers,
                    should_cancel=self._cancel.is_set,
                    on_progress=on_progress,
                )

                if self._cancel.is_set():
                    self._set_status("Cancelled during delete.")

                self._remove = pending
                self._fill_badge_list(pending)
                elapsed = time.time() - started
                self._set_summary(
                    f"Done in {elapsed:.1f}s. Deleted {deleted}. Failed {failed}. "
                    f"Kept {keep_count} Sol's Studio badges."
                )
                self._set_status("Finished.")

                if failed:
                    self.after(
                        0,
                        lambda: messagebox.showwarning(
                            "Finished with errors",
                            f"Deleted {deleted}, failed {failed}.",
                        ),
                    )
                else:
                    self.after(
                        0,
                        lambda: messagebox.showinfo(
                            "Done",
                            f"Deleted {deleted} badges in {elapsed:.1f}s.\n"
                            f"Kept {keep_count} Sol's Studio badges.",
                        ),
                    )
            except Exception as exc:  # noqa: BLE001 - show in UI
                self._set_status(f"Error: {exc}")
                self.after(0, lambda: messagebox.showerror("Delete failed", str(exc)))
            finally:
                self.after(0, lambda: self._set_busy(False))

        self._worker = threading.Thread(target=worker, daemon=True)
        self._worker.start()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Delete Roblox badges that were not created by the Sol's Studio group."
        )
    )
    parser.add_argument(
        "--cli",
        action="store_true",
        help="Use the terminal interface instead of the window.",
    )
    parser.add_argument(
        "--delete",
        action="store_true",
        help="CLI only: actually delete badges (dry-run otherwise).",
    )
    parser.add_argument(
        "--user-id",
        type=int,
        default=None,
        help="CLI only: Roblox user ID override.",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="CLI only: skip confirmation prompt when deleting.",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=DEFAULT_DELETE_WORKERS,
        help=f"CLI only: parallel delete workers (default {DEFAULT_DELETE_WORKERS}).",
    )
    return parser.parse_args()


def run_cli(args: argparse.Namespace) -> int:
    load_dotenv()

    cookie = os.getenv("ROBLOSECURITY", "").strip().strip('"').strip("'")
    if not cookie:
        print(
            "Missing ROBLOSECURITY. Set it in a .env file or environment variable.",
            file=sys.stderr,
        )
        return 1

    def log(message: str) -> None:
        print(message)

    client = RobloxSession(cookie, log=log)
    user_id = args.user_id or (
        int(os.getenv("USER_ID")) if os.getenv("USER_ID") else None
    )
    if user_id is None:
        user_id = client.get_authenticated_user_id()

    log(f"Scanning badges for user {user_id}...")
    badges = fetch_all_badges(client, user_id, log=log)
    keep, remove = split_badges(badges)

    log("")
    log(f"Total badges: {len(badges)}")
    log(f"Keep (Sol's Studio): {len(keep)}")
    log(f"Remove (other creators): {len(remove)}")

    if remove:
        log("\nBadges that will be deleted:")
        for badge in remove:
            log(f"- {badge_list_label(badge)}")
    else:
        log("\nNothing to delete.")
        return 0

    if not args.delete:
        log("\nDry-run only. Re-run with --delete to remove the badges listed above.")
        return 0

    if not args.yes:
        answer = input(
            f"\nAgree to delete {len(remove)} badges that are NOT from Sol's Studio? [y/N] "
        ).strip().lower()
        if answer not in {"y", "yes"}:
            log("Aborted.")
            return 0

    started = time.time()
    deleted, failed, _pending = delete_badges_fast(
        client,
        remove,
        workers=max(1, args.workers),
        on_progress=lambda done, deleted_count, failed_count, latest: log(
            f"[{done}/{len(remove)}] deleted={deleted_count} failed={failed_count} · {latest}"
        ),
    )
    elapsed = time.time() - started
    log(
        f"\nDone in {elapsed:.1f}s. Deleted {deleted}, failed {failed}, kept {len(keep)}."
    )
    return 0 if failed == 0 else 2


def main() -> int:
    args = parse_args()
    if (
        args.cli
        or args.delete
        or args.yes
        or args.user_id is not None
        or args.workers != DEFAULT_DELETE_WORKERS
    ):
        if not args.cli and (
            args.delete
            or args.yes
            or args.user_id is not None
            or args.workers != DEFAULT_DELETE_WORKERS
        ):
            args.cli = True
        return run_cli(args)

    app = BadgeCleanerApp()
    app.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
