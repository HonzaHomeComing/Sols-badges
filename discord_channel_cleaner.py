#!/usr/bin/env python3
"""
Discord channel cleaner (bot token).

Deletes messages from human users in a channel.
Keeps messages from bots/apps and webhooks.

Requires a Discord BOT token (not a user account token) and the bot must
have Manage Messages in the target channel.

Install:
  pip install discord.py

Usage:
  python discord_channel_cleaner.py
"""

from __future__ import annotations

import asyncio
import threading
import tkinter as tk
from datetime import datetime, timedelta, timezone
from tkinter import messagebox, scrolledtext, ttk
from typing import Callable

import discord

# Discord bulk-delete only works for messages younger than 14 days.
BULK_MAX_AGE = timedelta(days=14)
BULK_CHUNK = 100


def is_human_message(message: discord.Message) -> bool:
    """True if the message should be deleted (real user, not app/webhook)."""
    if message.webhook_id is not None:
        return False
    if message.author is None:
        return False
    if getattr(message.author, "bot", False):
        return False
    return True


def _ui(root: tk.Tk, fn: Callable[[], None]) -> None:
    root.after(0, fn)


async def scan_channel(
    token: str,
    channel_id: int,
    progress: Callable[[str], None],
) -> tuple[discord.abc.Messageable, list[discord.Message]]:
    intents = discord.Intents.default()
    intents.message_content = True
    intents.guilds = True

    client = discord.Client(intents=intents)
    human: list[discord.Message] = []
    channel_ref: list[discord.abc.Messageable] = []
    errors: list[BaseException] = []

    @client.event
    async def on_ready() -> None:
        try:
            channel = client.get_channel(channel_id)
            if channel is None:
                channel = await client.fetch_channel(channel_id)

            if not isinstance(channel, (discord.TextChannel, discord.Thread)):
                raise RuntimeError(
                    "Channel must be a text channel or thread "
                    f"(got {type(channel).__name__})."
                )

            channel_ref.append(channel)
            progress(
                f"Connected as {client.user}. "
                f"Scanning #{getattr(channel, 'name', channel_id)}…"
            )

            count = 0
            async for message in channel.history(limit=None, oldest_first=False):
                count += 1
                if count % 100 == 0:
                    progress(f"Scanned {count} messages… ({len(human)} human so far)")
                if is_human_message(message):
                    human.append(message)

            progress(
                f"Scan complete: {count} total, {len(human)} human messages to delete."
            )
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)
        finally:
            await client.close()

    await client.start(token)
    if errors:
        raise errors[0]
    if not channel_ref:
        raise RuntimeError("Could not open channel. Check the bot token and channel ID.")
    return channel_ref[0], human


async def delete_messages(
    token: str,
    channel_id: int,
    message_ids: list[int],
    progress: Callable[[str], None],
) -> tuple[int, int]:
    """Delete listed message IDs. Returns (deleted, failed)."""
    intents = discord.Intents.default()
    intents.message_content = True
    intents.guilds = True

    client = discord.Client(intents=intents)
    result = {"deleted": 0, "failed": 0}
    errors: list[BaseException] = []

    @client.event
    async def on_ready() -> None:
        try:
            channel = client.get_channel(channel_id)
            if channel is None:
                channel = await client.fetch_channel(channel_id)

            if not isinstance(channel, (discord.TextChannel, discord.Thread)):
                raise RuntimeError("Not a text channel/thread.")

            id_set = set(message_ids)
            to_delete: list[discord.Message] = []
            progress("Collecting messages to delete…")
            async for message in channel.history(limit=None, oldest_first=False):
                if message.id in id_set and is_human_message(message):
                    to_delete.append(message)

            now = datetime.now(timezone.utc)
            bulkable: list[discord.Message] = []
            old: list[discord.Message] = []
            for msg in to_delete:
                if now - msg.created_at < BULK_MAX_AGE:
                    bulkable.append(msg)
                else:
                    old.append(msg)

            progress(
                f"Deleting {len(bulkable)} recent (bulk) + {len(old)} older (one-by-one)…"
            )

            for i in range(0, len(bulkable), BULK_CHUNK):
                chunk = bulkable[i : i + BULK_CHUNK]
                try:
                    if len(chunk) == 1:
                        await chunk[0].delete()
                    else:
                        await channel.delete_messages(chunk)
                    result["deleted"] += len(chunk)
                except discord.HTTPException as exc:
                    progress(f"Bulk failed ({exc}); falling back to single deletes…")
                    for msg in chunk:
                        try:
                            await msg.delete()
                            result["deleted"] += 1
                        except discord.HTTPException:
                            result["failed"] += 1
                        await asyncio.sleep(0.35)
                progress(
                    f"Bulk progress: {min(i + BULK_CHUNK, len(bulkable))}/{len(bulkable)}"
                )
                await asyncio.sleep(0.5)

            for idx, msg in enumerate(old, start=1):
                try:
                    await msg.delete()
                    result["deleted"] += 1
                except discord.HTTPException:
                    result["failed"] += 1
                if idx % 10 == 0 or idx == len(old):
                    progress(f"Old messages: {idx}/{len(old)}")
                await asyncio.sleep(0.5)

            progress(
                f"Done. Deleted {result['deleted']}, failed {result['failed']}."
            )
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)
        finally:
            await client.close()

    await client.start(token)
    if errors:
        raise errors[0]
    return result["deleted"], result["failed"]


def run_async(coro, on_success, on_error) -> None:
    def worker() -> None:
        try:
            value = asyncio.run(coro)
            on_success(value)
        except Exception as exc:  # noqa: BLE001
            on_error(exc)

    threading.Thread(target=worker, daemon=True).start()


class App(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("Discord Channel Cleaner")
        self.geometry("920x640")
        self.minsize(720, 520)

        self._pending_ids: list[int] = []
        self._channel_id: int | None = None
        self._busy = False

        tip = (
            "Deletes human-user messages in a channel. Keeps bots/apps and webhooks.\n"
            "Use a BOT token (Developer Portal → Bot). Invite the bot with Manage Messages "
            "+ Read Message History. Enable MESSAGE CONTENT INTENT for the bot.\n"
            "User account tokens / self-bots violate Discord ToS and are not supported."
        )
        ttk.Label(self, text=tip, wraplength=880, justify="left").pack(
            fill="x", padx=12, pady=(12, 6)
        )

        form = ttk.Frame(self, padding=(12, 4))
        form.pack(fill="x")

        ttk.Label(form, text="Bot token:").grid(row=0, column=0, sticky="w")
        self.token_var = tk.StringVar()
        ttk.Entry(form, textvariable=self.token_var, show="*", width=70).grid(
            row=0, column=1, sticky="ew", padx=(8, 0)
        )

        ttk.Label(form, text="Channel ID:").grid(row=1, column=0, sticky="w", pady=(8, 0))
        self.channel_var = tk.StringVar()
        ttk.Entry(form, textvariable=self.channel_var, width=40).grid(
            row=1, column=1, sticky="w", padx=(8, 0), pady=(8, 0)
        )
        ttk.Label(
            form,
            text="(Discord → Settings → Advanced → Developer Mode → right-click channel → Copy ID)",
            foreground="#555",
        ).grid(row=2, column=1, sticky="w", padx=(8, 0), pady=(2, 0))

        form.columnconfigure(1, weight=1)

        btns = ttk.Frame(self, padding=(12, 8))
        btns.pack(fill="x")
        self.find_btn = ttk.Button(btns, text="Find human messages", command=self.on_find)
        self.find_btn.pack(side="left")
        self.agree_btn = ttk.Button(
            btns, text="Agree — delete listed messages", command=self.on_agree, state="disabled"
        )
        self.agree_btn.pack(side="left", padx=(8, 0))

        self.status_var = tk.StringVar(value="Ready.")
        ttk.Label(self, textvariable=self.status_var).pack(anchor="w", padx=12)

        self.listbox = scrolledtext.ScrolledText(self, height=22, wrap="none", state="disabled")
        self.listbox.pack(fill="both", expand=True, padx=12, pady=(4, 12))

    def set_busy(self, busy: bool) -> None:
        self._busy = busy
        state = "disabled" if busy else "normal"
        self.find_btn.configure(state=state)
        if busy:
            self.agree_btn.configure(state="disabled")
        elif self._pending_ids:
            self.agree_btn.configure(state="normal")

    def set_status(self, text: str) -> None:
        _ui(self, lambda: self.status_var.set(text))

    def set_list(self, lines: list[str]) -> None:
        def update() -> None:
            self.listbox.configure(state="normal")
            self.listbox.delete("1.0", "end")
            self.listbox.insert("end", "\n".join(lines) if lines else "(none)")
            self.listbox.configure(state="disabled")

        _ui(self, update)

    def on_find(self) -> None:
        if self._busy:
            return
        token = self.token_var.get().strip().strip('"').strip("'")
        channel_raw = self.channel_var.get().strip()
        if not token:
            messagebox.showerror("Missing token", "Paste your Discord bot token.")
            return
        if not channel_raw.isdigit():
            messagebox.showerror("Invalid channel", "Channel ID must be a number.")
            return

        channel_id = int(channel_raw)
        self.set_busy(True)
        self._pending_ids = []
        self.set_list([])
        self.set_status("Connecting…")

        def progress(msg: str) -> None:
            self.set_status(msg)

        async def job():
            return await scan_channel(token, channel_id, progress)

        def ok(result) -> None:
            _channel, human = result
            self._channel_id = channel_id
            self._pending_ids = [m.id for m in human]
            lines = []
            for m in human[:500]:
                author = getattr(m.author, "name", "?")
                preview = (m.content or "").replace("\n", " ")[:80]
                stamp = m.created_at.strftime("%Y-%m-%d %H:%M")
                lines.append(f"{stamp}  @{author}: {preview}")
            if len(human) > 500:
                lines.append(f"… and {len(human) - 500} more")
            self.set_list(lines)
            self.set_status(f"Found {len(human)} human messages. Review, then Agree.")
            self.set_busy(False)
            if not human:
                messagebox.showinfo("Nothing to delete", "No human messages found.")

        def err(exc: Exception) -> None:
            self.set_busy(False)
            self.set_status(f"Error: {exc}")
            messagebox.showerror("Scan failed", str(exc))

        run_async(job(), lambda r: _ui(self, lambda: ok(r)), lambda e: _ui(self, lambda: err(e)))

    def on_agree(self) -> None:
        if self._busy or not self._pending_ids or self._channel_id is None:
            return
        n = len(self._pending_ids)
        if not messagebox.askyesno(
            "Confirm delete",
            f"Permanently delete {n} human messages?\n"
            "Bot/app and webhook messages will be kept.",
        ):
            return

        token = self.token_var.get().strip().strip('"').strip("'")
        channel_id = self._channel_id
        ids = list(self._pending_ids)
        self.set_busy(True)

        def progress(msg: str) -> None:
            self.set_status(msg)

        async def job():
            return await delete_messages(token, channel_id, ids, progress)

        def ok(result) -> None:
            deleted, failed = result
            self._pending_ids = []
            self.set_list([])
            self.set_busy(False)
            self.set_status(f"Finished. Deleted {deleted}, failed {failed}.")
            messagebox.showinfo("Done", f"Deleted {deleted} messages.\nFailed: {failed}")

        def err(exc: Exception) -> None:
            self.set_busy(False)
            self.set_status(f"Error: {exc}")
            messagebox.showerror("Delete failed", str(exc))

        run_async(job(), lambda r: _ui(self, lambda: ok(r)), lambda e: _ui(self, lambda: err(e)))


def main() -> None:
    App().mainloop()


if __name__ == "__main__":
    main()
