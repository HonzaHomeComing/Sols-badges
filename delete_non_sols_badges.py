#!/usr/bin/env python3
"""Delete Roblox badges that were not created by Sol's Studio.

Keeps badges whose creator is the Sol's Studio group (ID 8509669).
Requires your .ROBLOSECURITY cookie for authenticated delete calls.

Dry-run is the default. Pass --delete to actually remove badges.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from typing import Any

import requests
from dotenv import load_dotenv

SOLS_STUDIO_GROUP_ID = 8509669
BADGES_BASE = "https://badges.roblox.com"
AUTH_PROBE_URL = "https://auth.roblox.com/v2/logout"
USERS_URL = "https://users.roblox.com/v1/users/authenticated"


class RobloxSession:
    def __init__(self, cookie: str) -> None:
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
        for attempt in range(retries):
            response = self.session.request(method, url, **kwargs)

            if response.status_code == 403 and "x-csrf-token" in response.headers:
                self.session.headers["X-CSRF-TOKEN"] = response.headers["x-csrf-token"]
                continue

            if response.status_code == 429:
                wait = 2 ** attempt
                print(f"Rate limited. Waiting {wait}s...")
                time.sleep(wait)
                continue

            return response

        return response


def is_sols_studio_badge(badge: dict[str, Any]) -> bool:
    creator = badge.get("creator") or {}
    creator_type = str(creator.get("type", "")).lower()
    creator_id = creator.get("id")
    return creator_type == "group" and creator_id == SOLS_STUDIO_GROUP_ID


def fetch_all_badges(client: RobloxSession, user_id: int) -> list[dict[str, Any]]:
    badges: list[dict[str, Any]] = []
    cursor: str | None = ""
    page = 0

    while True:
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
        print(f"Fetched page {page} ({len(page_data)} badges, {len(badges)} total).")

        cursor = payload.get("nextPageCursor")
        if not cursor:
            break

    return badges


def delete_badge(client: RobloxSession, badge_id: int) -> bool:
    response = client.request("DELETE", f"{BADGES_BASE}/v1/user/badges/{badge_id}")
    if response.status_code == 200:
        return True

    print(
        f"  Failed to delete badge {badge_id} "
        f"({response.status_code}): {response.text}"
    )
    return False


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Delete Roblox badges that were not created by the Sol's Studio group."
        )
    )
    parser.add_argument(
        "--delete",
        action="store_true",
        help="Actually delete badges. Without this flag, only a dry-run preview runs.",
    )
    parser.add_argument(
        "--user-id",
        type=int,
        default=None,
        help="Roblox user ID. Defaults to USER_ID env var or the authenticated user.",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="Skip the interactive confirmation prompt when deleting.",
    )
    return parser.parse_args()


def main() -> int:
    load_dotenv()
    args = parse_args()

    cookie = os.getenv("ROBLOSECURITY", "").strip().strip('"').strip("'")
    if not cookie:
        print(
            "Missing ROBLOSECURITY. Set it in a .env file or environment variable.",
            file=sys.stderr,
        )
        return 1

    client = RobloxSession(cookie)
    user_id = args.user_id or (
        int(os.getenv("USER_ID")) if os.getenv("USER_ID") else None
    )
    if user_id is None:
        user_id = client.get_authenticated_user_id()

    print(f"Scanning badges for user {user_id}...")
    print(f"Keeping creator group: Sol's Studio ({SOLS_STUDIO_GROUP_ID})")

    badges = fetch_all_badges(client, user_id)
    keep = [b for b in badges if is_sols_studio_badge(b)]
    remove = [b for b in badges if not is_sols_studio_badge(b)]

    print()
    print(f"Total badges: {len(badges)}")
    print(f"Keep (Sol's Studio): {len(keep)}")
    print(f"Remove (other creators): {len(remove)}")

    if keep:
        print("\nSample kept badges:")
        for badge in keep[:10]:
            creator = badge.get("creator") or {}
            print(
                f"  + {badge['id']}: {badge.get('name')} "
                f"(creator={creator.get('name')})"
            )
        if len(keep) > 10:
            print(f"  ... and {len(keep) - 10} more")

    if remove:
        print("\nSample badges marked for removal:")
        for badge in remove[:15]:
            creator = badge.get("creator") or {}
            creator_label = (
                f"{creator.get('type')}:{creator.get('name') or creator.get('id')}"
            )
            print(f"  - {badge['id']}: {badge.get('name')} ({creator_label})")
        if len(remove) > 15:
            print(f"  ... and {len(remove) - 15} more")
    else:
        print("\nNothing to delete.")
        return 0

    if not args.delete:
        print(
            "\nDry-run only. Re-run with --delete to remove the badges listed above."
        )
        return 0

    if not args.yes:
        answer = input(
            f"\nDelete {len(remove)} badges that are NOT from Sol's Studio? [y/N] "
        ).strip().lower()
        if answer not in {"y", "yes"}:
            print("Aborted.")
            return 0

    deleted = 0
    failed = 0
    for index, badge in enumerate(remove, start=1):
        badge_id = int(badge["id"])
        ok = delete_badge(client, badge_id)
        if ok:
            deleted += 1
            print(
                f"[{index}/{len(remove)}] Deleted {badge_id}: {badge.get('name')}"
            )
        else:
            failed += 1

        # Be polite to Roblox rate limits.
        time.sleep(0.15)

    print(f"\nDone. Deleted {deleted}, failed {failed}, kept {len(keep)}.")
    return 0 if failed == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
