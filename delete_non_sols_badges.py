#!/usr/bin/env python3
"""Delete Roblox badges that were not created by Sol's Studio.

Keeps badges whose creator is the Sol's Studio group (ID 8509669).
Requires your .ROBLOSECURITY cookie for authenticated delete calls.

Launches a desktop window by default. Use --cli for the terminal interface.
"""

from __future__ import annotations

import argparse
import os
import sys
import threading
import time
import tkinter as tk
from tkinter import messagebox, scrolledtext, ttk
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
        log(f"Fetched page {page} ({len(page_data)} badges, {len(badges)} total).")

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


def format_badge_line(badge: dict[str, Any], prefix: str = "-") -> str:
    creator = badge.get("creator") or {}
    creator_label = f"{creator.get('type')}:{creator.get('name') or creator.get('id')}"
    return f"{prefix} {badge['id']}: {badge.get('name')} ({creator_label})"


class BadgeCleanerApp(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("Sol's Studio Badge Cleaner")
        self.geometry("760x620")
        self.minsize(640, 520)

        self._worker: threading.Thread | None = None
        self._cancel = threading.Event()
        self._keep: list[dict[str, Any]] = []
        self._remove: list[dict[str, Any]] = []
        self._busy = False

        load_dotenv()
        self._build_ui()
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    def _build_ui(self) -> None:
        root = ttk.Frame(self, padding=12)
        root.pack(fill=tk.BOTH, expand=True)

        header = ttk.Label(
            root,
            text="Keep Sol's Studio badges · delete the rest",
            font=("Segoe UI", 12, "bold"),
        )
        header.pack(anchor=tk.W, pady=(0, 8))

        form = ttk.Frame(root)
        form.pack(fill=tk.X)

        ttk.Label(form, text=".ROBLOSECURITY cookie").grid(row=0, column=0, sticky=tk.W)
        self.cookie_var = tk.StringVar(value=os.getenv("ROBLOSECURITY", ""))
        self.cookie_entry = ttk.Entry(form, textvariable=self.cookie_var, show="•")
        self.cookie_entry.grid(row=1, column=0, columnspan=3, sticky=tk.EW, pady=(2, 8))

        ttk.Label(form, text="User ID (optional)").grid(row=2, column=0, sticky=tk.W)
        self.user_id_var = tk.StringVar(value=os.getenv("USER_ID", ""))
        ttk.Entry(form, textvariable=self.user_id_var, width=24).grid(
            row=3, column=0, sticky=tk.W, pady=(2, 8)
        )

        self.show_cookie_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            form,
            text="Show cookie",
            variable=self.show_cookie_var,
            command=self._toggle_cookie_visibility,
        ).grid(row=3, column=1, sticky=tk.W, padx=(12, 0))

        form.columnconfigure(0, weight=1)

        buttons = ttk.Frame(root)
        buttons.pack(fill=tk.X, pady=(4, 8))

        self.scan_btn = ttk.Button(buttons, text="Scan badges", command=self._start_scan)
        self.scan_btn.pack(side=tk.LEFT)

        self.delete_btn = ttk.Button(
            buttons,
            text="Delete non–Sol's Studio",
            command=self._start_delete,
            state=tk.DISABLED,
        )
        self.delete_btn.pack(side=tk.LEFT, padx=(8, 0))

        self.cancel_btn = ttk.Button(
            buttons, text="Cancel", command=self._request_cancel, state=tk.DISABLED
        )
        self.cancel_btn.pack(side=tk.LEFT, padx=(8, 0))

        self.summary_var = tk.StringVar(
            value=f"Keeping creator group: Sol's Studio ({SOLS_STUDIO_GROUP_ID})"
        )
        ttk.Label(root, textvariable=self.summary_var).pack(anchor=tk.W, pady=(0, 4))

        self.progress = ttk.Progressbar(root, mode="determinate")
        self.progress.pack(fill=tk.X, pady=(0, 8))

        ttk.Label(root, text="Log").pack(anchor=tk.W)
        self.log_box = scrolledtext.ScrolledText(root, height=22, wrap=tk.WORD)
        self.log_box.pack(fill=tk.BOTH, expand=True, pady=(2, 0))
        self.log_box.configure(state=tk.DISABLED)

        tip = ttk.Label(
            root,
            text="Tip: Scan first to preview. Delete only runs after a scan.",
            foreground="#555555",
        )
        tip.pack(anchor=tk.W, pady=(8, 0))

    def _toggle_cookie_visibility(self) -> None:
        self.cookie_entry.configure(show="" if self.show_cookie_var.get() else "•")

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self.scan_btn.configure(state=tk.DISABLED if busy else tk.NORMAL)
        self.cancel_btn.configure(state=tk.NORMAL if busy else tk.DISABLED)
        if busy:
            self.delete_btn.configure(state=tk.DISABLED)
        else:
            self.delete_btn.configure(
                state=tk.NORMAL if self._remove else tk.DISABLED
            )

    def log(self, message: str) -> None:
        def append() -> None:
            self.log_box.configure(state=tk.NORMAL)
            self.log_box.insert(tk.END, message + "\n")
            self.log_box.see(tk.END)
            self.log_box.configure(state=tk.DISABLED)

        self.after(0, append)

    def _set_summary(self, text: str) -> None:
        self.after(0, lambda: self.summary_var.set(text))

    def _set_progress(self, value: float, maximum: float | None = None) -> None:
        def update() -> None:
            if maximum is not None:
                self.progress.configure(maximum=max(maximum, 1), value=value)
            else:
                self.progress.configure(value=value)

        self.after(0, update)

    def _request_cancel(self) -> None:
        self._cancel.set()
        self.log("Cancel requested...")

    def _on_close(self) -> None:
        if self._busy:
            if not messagebox.askyesno(
                "Quit",
                "A task is still running. Quit anyway?",
            ):
                return
            self._cancel.set()
        self.destroy()

    def _cookie(self) -> str:
        return self.cookie_var.get().strip().strip('"').strip("'")

    def _optional_user_id(self) -> int | None:
        raw = self.user_id_var.get().strip()
        if not raw:
            return None
        return int(raw)

    def _start_scan(self) -> None:
        if self._busy:
            return

        cookie = self._cookie()
        if not cookie:
            messagebox.showerror("Missing cookie", "Paste your .ROBLOSECURITY cookie.")
            return

        try:
            user_id = self._optional_user_id()
        except ValueError:
            messagebox.showerror("Invalid user ID", "User ID must be a number.")
            return

        self._cancel.clear()
        self._keep = []
        self._remove = []
        self._set_busy(True)
        self._set_progress(0, 1)
        self.log("Starting scan...")

        def worker() -> None:
            try:
                client = RobloxSession(cookie, log=self.log)
                resolved_id = user_id or client.get_authenticated_user_id()
                self.log(f"Scanning badges for user {resolved_id}...")
                badges = fetch_all_badges(
                    client,
                    resolved_id,
                    log=self.log,
                    should_cancel=self._cancel.is_set,
                )
                keep, remove = split_badges(badges)
                self._keep = keep
                self._remove = remove

                self._set_summary(
                    f"Total {len(badges)} · keep {len(keep)} · remove {len(remove)}"
                )
                self._set_progress(1, 1)

                self.log("")
                self.log(f"Total badges: {len(badges)}")
                self.log(f"Keep (Sol's Studio): {len(keep)}")
                self.log(f"Remove (other creators): {len(remove)}")

                if keep:
                    self.log("")
                    self.log("Sample kept badges:")
                    for badge in keep[:10]:
                        self.log(format_badge_line(badge, prefix="+"))
                    if len(keep) > 10:
                        self.log(f"... and {len(keep) - 10} more")

                if remove:
                    self.log("")
                    self.log("Badges marked for removal:")
                    for badge in remove[:40]:
                        self.log(format_badge_line(badge, prefix="-"))
                    if len(remove) > 40:
                        self.log(f"... and {len(remove) - 40} more")
                else:
                    self.log("")
                    self.log("Nothing to delete.")

                self.log("")
                self.log("Scan complete. Review the list, then click Delete if desired.")
            except Exception as exc:  # noqa: BLE001 - show in UI
                self.log(f"Error: {exc}")
                self.after(
                    0,
                    lambda: messagebox.showerror("Scan failed", str(exc)),
                )
            finally:
                self.after(0, lambda: self._set_busy(False))

        self._worker = threading.Thread(target=worker, daemon=True)
        self._worker.start()

    def _start_delete(self) -> None:
        if self._busy:
            return
        if not self._remove:
            messagebox.showinfo("Nothing to delete", "Scan first, or nothing matched.")
            return

        confirmed = messagebox.askyesno(
            "Confirm delete",
            f"Delete {len(self._remove)} badges that are NOT from Sol's Studio?\n\n"
            f"{len(self._keep)} Sol's Studio badges will be kept.",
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
        self.log("")
        self.log(f"Deleting {len(to_remove)} badges...")

        def worker() -> None:
            deleted = 0
            failed = 0
            pending: list[dict[str, Any]] = []
            try:
                client = RobloxSession(cookie, log=self.log)
                for index, badge in enumerate(to_remove, start=1):
                    if self._cancel.is_set():
                        pending.extend(to_remove[index - 1 :])
                        self.log("Cancelled during delete.")
                        break

                    badge_id = int(badge["id"])
                    ok = delete_badge(client, badge_id, log=self.log)
                    if ok:
                        deleted += 1
                        self.log(
                            f"[{index}/{len(to_remove)}] Deleted {badge_id}: "
                            f"{badge.get('name')}"
                        )
                    else:
                        failed += 1
                        pending.append(badge)

                    self._set_progress(index, len(to_remove))
                    time.sleep(0.15)

                self._remove = pending
                self.log("")
                self.log(
                    f"Done. Deleted {deleted}, failed {failed}, kept {keep_count}."
                )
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
                            "Finished",
                            f"Deleted {deleted} badges. Kept {keep_count}.",
                        ),
                    )
            except Exception as exc:  # noqa: BLE001 - show in UI
                self.log(f"Error: {exc}")
                self.after(
                    0,
                    lambda: messagebox.showerror("Delete failed", str(exc)),
                )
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
    log(f"Keeping creator group: Sol's Studio ({SOLS_STUDIO_GROUP_ID})")

    badges = fetch_all_badges(client, user_id, log=log)
    keep, remove = split_badges(badges)

    log("")
    log(f"Total badges: {len(badges)}")
    log(f"Keep (Sol's Studio): {len(keep)}")
    log(f"Remove (other creators): {len(remove)}")

    if keep:
        log("\nSample kept badges:")
        for badge in keep[:10]:
            log(format_badge_line(badge, prefix="+"))
        if len(keep) > 10:
            log(f"... and {len(keep) - 10} more")

    if remove:
        log("\nSample badges marked for removal:")
        for badge in remove[:15]:
            log(format_badge_line(badge, prefix="-"))
        if len(remove) > 15:
            log(f"... and {len(remove) - 15} more")
    else:
        log("\nNothing to delete.")
        return 0

    if not args.delete:
        log("\nDry-run only. Re-run with --delete to remove the badges listed above.")
        return 0

    if not args.yes:
        answer = input(
            f"\nDelete {len(remove)} badges that are NOT from Sol's Studio? [y/N] "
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
        # If CLI-oriented flags are present, stay in terminal mode.
        if not args.cli and (args.delete or args.yes or args.user_id is not None):
            args.cli = True
        return run_cli(args)

    app = BadgeCleanerApp()
    app.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
