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
from tkinter import messagebox, ttk
from typing import Any, Callable

import requests
from dotenv import load_dotenv

SOLS_STUDIO_GROUP_ID = 8509669
BADGES_BASE = "https://badges.roblox.com"
AUTH_PROBE_URL = "https://auth.roblox.com/v2/logout"
USERS_URL = "https://users.roblox.com/v1/users/authenticated"

LogFn = Callable[[str], None]


class RobloxSession:
    def __init__(self, cookie: str, log: LogFn | None = None) -> None:
        self.log = log or (lambda _msg: None)
        self.session = requests.Session()
        self.session.cookies[".ROBLOSECURITY"] = cookie
        self.session.headers.update(
            {
                "User-Agent": "SolsBadgesCleanup/1.0",
                "Accept": "application/json",
            }
        )
        self._ensure_csrf()

    def _ensure_csrf(self) -> None:
        response = self.session.post(AUTH_PROBE_URL)
        token = response.headers.get("x-csrf-token")
        if not token:
            raise RuntimeError(
                "Could not obtain X-CSRF-TOKEN. Check that ROBLOSECURITY is valid."
            )
        self.session.headers["X-CSRF-TOKEN"] = token

    def get_authenticated_user_id(self) -> int:
        response = self.session.get(USERS_URL)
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
        retries: int = 3,
        **kwargs: Any,
    ) -> requests.Response:
        response = self.session.request(method, url, **kwargs)
        for attempt in range(retries):
            if response.status_code == 403 and "x-csrf-token" in response.headers:
                self.session.headers["X-CSRF-TOKEN"] = response.headers["x-csrf-token"]
                response = self.session.request(method, url, **kwargs)
                continue

            if response.status_code == 429:
                wait = 2 ** attempt
                self.log(f"Rate limited. Waiting {wait}s...")
                time.sleep(wait)
                response = self.session.request(method, url, **kwargs)
                continue

            return response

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


def delete_badge(client: RobloxSession, badge_id: int, log: LogFn | None = None) -> bool:
    log = log or (lambda _msg: None)
    response = client.request("DELETE", f"{BADGES_BASE}/v1/user/badges/{badge_id}")
    if response.status_code == 200:
        return True

    log(
        f"Failed to delete badge {badge_id} "
        f"({response.status_code}): {response.text}"
    )
    return False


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
                    self._set_status("Nothing to delete. All badges are from Sol's Studio.")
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

        confirmed = messagebox.askyesno(
            "Agree to delete?",
            f"Delete these {len(self._remove)} badges?\n\n"
            f"{len(self._keep)} Sol's Studio badges will stay.\n\n"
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
        self._set_status(f"Deleting {len(to_remove)} badges...")

        def worker() -> None:
            deleted = 0
            failed = 0
            pending: list[dict[str, Any]] = []
            try:
                client = RobloxSession(cookie, log=self._set_status)
                for index, badge in enumerate(to_remove, start=1):
                    if self._cancel.is_set():
                        pending.extend(to_remove[index - 1 :])
                        self._set_status("Cancelled during delete.")
                        break

                    badge_id = int(badge["id"])
                    ok = delete_badge(client, badge_id, log=self._set_status)
                    if ok:
                        deleted += 1
                        self._set_status(
                            f"Deleted {deleted}/{len(to_remove)}: {badge.get('name')}"
                        )
                    else:
                        failed += 1
                        pending.append(badge)

                    self._set_progress(index, len(to_remove))
                    time.sleep(0.15)

                self._remove = pending
                self._fill_badge_list(pending)
                self._set_summary(
                    f"Done. Deleted {deleted}. Failed {failed}. "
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
                            f"Deleted {deleted} badges.\n"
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

    deleted = 0
    failed = 0
    for index, badge in enumerate(remove, start=1):
        badge_id = int(badge["id"])
        ok = delete_badge(client, badge_id, log=log)
        if ok:
            deleted += 1
            log(f"[{index}/{len(remove)}] Deleted {badge_id}: {badge.get('name')}")
        else:
            failed += 1
        time.sleep(0.15)

    log(f"\nDone. Deleted {deleted}, failed {failed}, kept {len(keep)}.")
    return 0 if failed == 0 else 2


def main() -> int:
    args = parse_args()
    if args.cli or args.delete or args.yes or args.user_id is not None:
        if not args.cli and (args.delete or args.yes or args.user_id is not None):
            args.cli = True
        return run_cli(args)

    app = BadgeCleanerApp()
    app.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
