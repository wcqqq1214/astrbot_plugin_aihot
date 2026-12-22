"""Opt-in selected-changes radar with content-free delivery checkpoints."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Iterable
from datetime import UTC, datetime
from itertools import batched

from .card_renderer import build_watch_alert_card
from .client import (
    HOURLY_LIMIT_STATUSES,
    VALID_CATEGORIES,
    AihotAPIError,
    AihotDataError,
    AihotError,
)
from .formatter import (
    CATEGORY_LABELS,
    MAX_MESSAGE_CHARS,
    iter_watch_notifications,
)

WATCH_STATE_KV = "aihot_selected_watch"
WATCH_STATE_VERSION = 1
WATCH_POLL_SECONDS = 300
MAX_WATCH_RULES_PER_SESSION = 20
MAX_CHANGES_PAGES_PER_POLL = 5
MIN_KEYWORD_CHARS = 2
MAX_KEYWORD_CHARS = 50


def _error_summary(exc: Exception) -> str:
    """Return fixed, localized error text without leaking internal URLs or details."""

    if isinstance(exc, AihotDataError):
        return "AI HOT 返回的数据格式异常，请稍后再试。"
    if isinstance(exc, AihotAPIError) and exc.status in (429, *HOURLY_LIMIT_STATUSES):
        return "AI HOT 请求过于频繁，将在后续检查中重试。"
    if isinstance(exc, AihotError):
        return "AI HOT 查询或推送失败，稍后会重试，也可检查下平台连接。"
    return "检查或通知发送失败，请查看插件日志。"


def _parse_state(raw: object) -> dict | None:
    """Validate persisted v1 radar state (cursor + rules, never article content)."""

    if not isinstance(raw, dict) or raw.get("version") != WATCH_STATE_VERSION:
        return None
    cursor = raw.get("cursor")
    if cursor is not None and (not isinstance(cursor, str) or not cursor.strip()):
        return None
    subscriptions = raw.get("subscriptions")
    if not isinstance(subscriptions, dict):
        return None
    parsed = {}
    for target, sub in subscriptions.items():
        if not isinstance(target, str) or not target.strip():
            return None
        if not isinstance(sub, dict):
            return None
        keywords = sub.get("keywords", [])
        categories = sub.get("categories", [])
        if not isinstance(keywords, list) or not isinstance(categories, list):
            return None
        clean_kw = [
            k.strip()
            for k in keywords
            if isinstance(k, str)
            and MIN_KEYWORD_CHARS <= len(k.strip()) <= MAX_KEYWORD_CHARS
        ]
        clean_cat = [
            c for c in categories if isinstance(c, str) and c in VALID_CATEGORIES
        ]
        if not clean_kw and not clean_cat:
            continue
        parsed[target] = {
            "cursor": sub.get("cursor", cursor),
            "keywords": list(dict.fromkeys(clean_kw)),
            "categories": list(dict.fromkeys(clean_cat)),
        }
        if sub.get("delivered"):
            parsed[target]["delivered"] = sub["delivered"]
    if not parsed:
        return None
    return {
        "version": WATCH_STATE_VERSION,
        "cursor": cursor,
        "subscriptions": parsed,
    }


def _match_item(item: dict, sub: dict) -> list[str]:
    """Return matched rule labels for one item against one session's rules."""

    reasons: list[str] = []
    category = item.get("category")
    if isinstance(category, str) and category in sub.get("categories", []):
        reasons.append(CATEGORY_LABELS.get(category, category))
    source = item.get("source")
    source_name = (
        source.get("name", "")
        if isinstance(source, dict)
        else (source if isinstance(source, str) else "")
    )
    fields = [
        str(part).lower()
        for part in (
            item.get("title"),
            item.get("originalTitle"),
            item.get("summary"),
            source_name,
        )
        if part
    ]
    for kw in sub.get("keywords", []):
        term = kw.lower()
        if kw not in reasons and any(term in field for field in fields):
            reasons.append(kw)
    return reasons


class SelectedWatchMonitor:
    """Poll ``/api/v1/selected/changes`` and push matched items per session."""

    def __init__(
        self,
        client,
        *,
        load_state,
        save_state,
        delete_state,
        send,
        logger,
        show_links_for_target=None,
        max_chars_for_target=None,
        render_cards=None,
    ) -> None:
        self.client = client
        self._load_state = load_state
        self._save_state = save_state
        self._delete_state = delete_state
        self._send = send
        self._logger = logger
        self._show_links_for_target = show_links_for_target or (lambda _target: True)
        self._max_chars_for_target = max_chars_for_target or (
            lambda _target: MAX_MESSAGE_CHARS
        )
        self._render_cards = render_cards
        self.state: dict | None = None
        self._config_lock = asyncio.Lock()
        self._poll_lock = asyncio.Lock()
        self._state_lock = asyncio.Lock()
        self._task: asyncio.Task | None = None
        self.last_success_at: datetime | None = None
        self.last_error: str | None = None
        self.last_error_at: datetime | None = None

    @property
    def targets(self) -> list[str]:
        return list((self.state or {}).get("subscriptions", {}))

    @property
    def cursor(self) -> str | None:
        return (self.state or {}).get("cursor")

    def rules(self, target: str) -> tuple[list[str], list[str]]:
        sub = (self.state or {}).get("subscriptions", {}).get(target)
        if not isinstance(sub, dict):
            return [], []
        return list(sub.get("keywords", [])), list(sub.get("categories", []))

    async def restore(self) -> None:
        raw = await self._load_state(WATCH_STATE_KV, None)
        if raw is None:
            return
        state = _parse_state(raw)
        if state is None:
            self._logger.warning("AI HOT watch state is invalid; not restored.")
            return
        if state != raw:
            await self._save_state(WATCH_STATE_KV, state)
        self.state = state
        self._start()

    def _start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._loop(), name="aihot-selected-watch")

    async def close(self) -> None:
        task, self._task = self._task, None
        if task is not None and task is not asyncio.current_task():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(WATCH_POLL_SECONDS)
            try:
                await self.poll()
            except Exception as exc:  # noqa: BLE001 - keep radar loop running
                self._logger.error("AI HOT selected watch poll failed: %s", exc)

    async def add_rules(
        self,
        target: str,
        *,
        keywords: Iterable[str] = (),
        categories: Iterable[str] = (),
    ) -> tuple[list[str], list[str]]:
        """Add keyword/category watch rules for ``target`` and bootstrap cursor if needed."""

        if not target.strip():
            raise ValueError("target session is required")
        clean_kw: list[str] = []
        seen_kw_lower: set[str] = set()
        for raw_kw in keywords:
            kw = str(raw_kw or "").strip()
            if not (MIN_KEYWORD_CHARS <= len(kw) <= MAX_KEYWORD_CHARS):
                raise ValueError(
                    f"关键词“{kw}”长度需在 {MIN_KEYWORD_CHARS}–{MAX_KEYWORD_CHARS} 字之间"
                )
            if kw.lower() not in seen_kw_lower:
                seen_kw_lower.add(kw.lower())
                clean_kw.append(kw)
        clean_cat: list[str] = []
        for raw_cat in categories:
            if raw_cat not in VALID_CATEGORIES:
                raise ValueError(f"不支持的分类：{raw_cat}")
            if raw_cat not in clean_cat:
                clean_cat.append(raw_cat)
        if not clean_kw and not clean_cat:
            raise ValueError("请至少提供一个关键词或分类")

        async with self._config_lock:
            existing_kw, existing_cat = self.rules(target)
            existing_kw_lower = {k.lower() for k in existing_kw}
            added_kw = [k for k in clean_kw if k.lower() not in existing_kw_lower]
            added_cat = [c for c in clean_cat if c not in existing_cat]
            total_after = (
                len(existing_kw) + len(added_kw) + len(existing_cat) + len(added_cat)
            )
            if total_after > MAX_WATCH_RULES_PER_SESSION:
                raise ValueError(
                    f"单个会话最多订阅 {MAX_WATCH_RULES_PER_SESSION} 条规则"
                )
            if not added_kw and not added_cat:
                self._start()
                return [], []

            cursor = self.cursor or await self._bootstrap()
            async with self._state_lock:
                subscriptions = dict((self.state or {}).get("subscriptions", {}))
                subscriptions[target] = {
                    **subscriptions.get(target, {"cursor": cursor}),
                    "keywords": existing_kw + added_kw,
                    "categories": existing_cat + added_cat,
                }
                state = {
                    "version": WATCH_STATE_VERSION,
                    "cursor": cursor,
                    "subscriptions": subscriptions,
                }
                await self._save_state(WATCH_STATE_KV, state)
                self.state = state
            self._start()
            return added_kw, added_cat

    async def remove_rules(
        self,
        target: str,
        *,
        keywords: Iterable[str] = (),
        categories: Iterable[str] = (),
    ) -> tuple[list[str], list[str]]:
        """Remove specified keywords/categories from ``target``."""

        rm_kw_lower = {
            str(k or "").strip().lower() for k in keywords if str(k or "").strip()
        }
        rm_cat = {str(c or "").strip() for c in categories if str(c or "").strip()}
        if not rm_kw_lower and not rm_cat:
            raise ValueError("请提供要移除的关键词或分类")

        async with self._config_lock:
            if target not in self.targets:
                return [], []
            existing_kw, existing_cat = self.rules(target)
            removed_kw = [k for k in existing_kw if k.lower() in rm_kw_lower]
            removed_cat = [c for c in existing_cat if c in rm_cat]
            if not removed_kw and not removed_cat:
                return [], []

            remaining_targets = [
                t
                for t in self.targets
                if t != target
                or len(existing_kw) > len(removed_kw)
                or len(existing_cat) > len(removed_cat)
            ]
            if not remaining_targets:
                await self.close()

            async with self._state_lock:
                subscriptions = dict(self.state["subscriptions"])
                cur = dict(subscriptions[target])
                cur["keywords"] = [k for k in cur["keywords"] if k not in removed_kw]
                cur["categories"] = [
                    c for c in cur["categories"] if c not in removed_cat
                ]
                if cur["keywords"] or cur["categories"]:
                    subscriptions[target] = cur
                else:
                    subscriptions.pop(target, None)

                if subscriptions:
                    state = {**self.state, "subscriptions": subscriptions}
                    await self._save_state(WATCH_STATE_KV, state)
                    self.state = state
                else:
                    await self._delete_state(WATCH_STATE_KV)
                    self.state = None
            return removed_kw, removed_cat

    async def disable(self, target: str | None = None) -> bool:
        """Remove all watch rules for ``target`` or clear every session."""

        async with self._config_lock:
            if target is None:
                if not self.targets and self.state is None:
                    return False
                await self.close()
                async with self._state_lock:
                    await self._delete_state(WATCH_STATE_KV)
                    self.state = None
                return True

            if target not in self.targets:
                return False
            if self.targets == [target]:
                await self.close()
            async with self._state_lock:
                subscriptions = dict(self.state["subscriptions"])
                del subscriptions[target]
                if subscriptions:
                    state = {**self.state, "subscriptions": subscriptions}
                    await self._save_state(WATCH_STATE_KV, state)
                    self.state = state
                else:
                    await self._delete_state(WATCH_STATE_KV)
                    self.state = None
            return True

    async def _bootstrap(self) -> str:
        # Keep default fields so subsequent changes include searchable summaries.
        page = await self.client.get_selected_snapshot(fields="default", limit=1000)
        cursor = page["cursor"]
        while page["hasMore"]:
            page = await self.client.get_selected_snapshot(
                fields="default", limit=1000, page=page["nextPage"]
            )
        return cursor

    async def poll(self) -> None:
        """Fetch incremental selected changes and notify matching sessions."""

        async with self._poll_lock:
            try:
                await self._poll()
            except Exception as exc:
                self.last_error = _error_summary(exc)
                self.last_error_at = datetime.now(UTC)
                raise
            self.last_success_at = datetime.now(UTC)

    async def _poll(self) -> None:
        groups = {}
        for target, sub in (self.state or {}).get("subscriptions", {}).items():
            groups.setdefault(sub["cursor"], {})[target] = sub

        failures = []
        for cursor, subscriptions in groups.items():
            try:
                new_cursor, items = await self._changes(cursor)
            except AihotError as exc:
                failures.append(exc)
                continue
            cards = {}
            unmatched = {}
            for target, sub in subscriptions.items():
                delivered = set(sub.get("delivered", []))
                matches = [
                    (version, item, reasons)
                    for version, item in items.items()
                    if version not in delivered and (reasons := _match_item(item, sub))
                ]
                if not matches:
                    if cursor != new_cursor or delivered:
                        unmatched[target] = sub
                    continue
                try:
                    await self._deliver(target, sub, matches, new_cursor, cards)
                except Exception as exc:  # noqa: BLE001 - isolate delivery failures
                    self._logger.warning(
                        "AI HOT watch alert to %s failed: %s", target, exc
                    )
                    failures.append(exc)
            if unmatched:
                await self._ack(unmatched, new_cursor)
        if failures:
            raise failures[0]

    async def _ack(
        self, expected: dict, cursor: str, delivered: set[str] | None = None
    ) -> dict:
        """Save completed pages immediately, combining sessions with no matches."""
        async with self._state_lock:
            current = (self.state or {}).get("subscriptions", {})
            updates = {}
            for target, sub in expected.items():
                if current.get(target) is not sub:
                    continue
                if delivered:
                    updates[target] = {**sub, "delivered": sorted(delivered)}
                else:
                    updates[target] = {**sub, "cursor": cursor}
                    updates[target].pop("delivered", None)
            if updates:
                state = {**self.state, "subscriptions": current | updates}
                # A retry at an older cursor must not rewind new subscriptions.
                previous = next(iter(expected.values()))["cursor"]
                if not delivered and (
                    self.cursor == previous
                    or self.cursor not in {s["cursor"] for s in current.values()}
                ):
                    state["cursor"] = cursor
                await self._save_state(WATCH_STATE_KV, state)
                self.state = state
            return updates

    async def _deliver(
        self, target: str, sub: dict, matches: list, cursor: str, cards: dict
    ) -> None:
        delivered = set(sub.get("delivered", []))
        remaining = len(matches)
        for batch in batched(matches, 12):
            page = [(item, reasons) for _, item, reasons in batch]
            versions = [version for version, _, _ in batch]
            images = []
            if self._render_cards:
                # Unmatched rules do not affect the image.
                key = tuple(
                    (version, tuple((r, r in sub["keywords"]) for r in reasons))
                    for version, _, reasons in batch
                )
                if key not in cards:
                    cards[key] = await self._render_cards(
                        build_watch_alert_card(page, keywords=sub["keywords"])
                    )
                images = cards[key]
            if images:
                parts = ((image, image.count) for image in images)
            else:
                parts = iter_watch_notifications(
                    page,
                    show_links=self._show_links_for_target(target),
                    max_chars=self._max_chars_for_target(target),
                )
            start = 0
            for payload, count in parts:
                if (self.state or {}).get("subscriptions", {}).get(target) is not sub:
                    return
                if await self._send(target, payload) is False:
                    raise AihotError("No platform accepted the selected watch alert")
                if not count:
                    continue
                delivered.update(versions[start : start + count])
                start += count
                remaining -= count
                updates = await self._ack(
                    {target: sub}, cursor, delivered if remaining else None
                )
                if not updates:
                    return
                sub = updates[target]

    async def _changes(self, cursor: str | None) -> tuple[str, dict[str, dict]]:
        if not cursor:
            return await self._bootstrap(), {}
        items = {}
        for _ in range(MAX_CHANGES_PAGES_PER_POLL):
            try:
                page = await self.client.get_selected_changes(cursor, limit=100)
            except AihotAPIError as exc:
                if exc.status != 409:
                    raise
                return await self._bootstrap(), {}
            for change in page["changes"]:
                if change["op"] == "remove":
                    items.pop(change["id"], None)
                elif change["op"] == "upsert":
                    items[change["item"]["id"]] = change
            cursor = page["cursor"]
            if not page["hasMore"]:
                break
        # A new edit to an already delivered ID must still reach the subscriber.
        return cursor, {
            hashlib.sha256(
                json.dumps(change, sort_keys=True).encode()
            ).hexdigest(): change["item"]
            for change in items.values()
        }
