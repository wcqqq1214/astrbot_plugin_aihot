"""Opt-in selected-changes radar with persisted cursor-only state."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from datetime import UTC, datetime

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
    format_watch_alert,
    split_message,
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
        return "AI HOT 查询或通知投递失败，请稍后重试或检查平台连接。"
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
    parsed: dict[str, dict[str, list[str]]] = {}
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
            "keywords": list(dict.fromkeys(clean_kw)),
            "categories": list(dict.fromkeys(clean_cat)),
        }
    if not parsed:
        return None
    return {
        "version": WATCH_STATE_VERSION,
        "cursor": cursor.strip() if isinstance(cursor, str) else None,
        "subscriptions": parsed,
    }


def _match_item(item: dict, sub: dict[str, list[str]]) -> list[str]:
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
    haystack = " ".join(
        str(part)
        for part in (
            item.get("title"),
            item.get("originalTitle"),
            item.get("summary"),
            source_name,
        )
        if part
    ).lower()
    for kw in sub.get("keywords", []):
        if kw.lower() in haystack and kw not in reasons:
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
        send_card=None,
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
        self._send_card = send_card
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

            cursor = self.cursor
            if not cursor:
                snapshot = await self.client.get_selected_snapshot(
                    fields="default", limit=1
                )
                cursor = str(snapshot["cursor"]).strip()

            async with self._state_lock:
                subscriptions = {
                    t: {
                        "keywords": list(sub.get("keywords", [])),
                        "categories": list(sub.get("categories", [])),
                    }
                    for t, sub in (self.state or {}).get("subscriptions", {}).items()
                }
                current = subscriptions.get(target, {"keywords": [], "categories": []})
                current["keywords"].extend(added_kw)
                current["categories"].extend(added_cat)
                subscriptions[target] = current
                state = {
                    "version": WATCH_STATE_VERSION,
                    "cursor": (self.state or {}).get("cursor") or cursor,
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
                subscriptions = {
                    t: {
                        "keywords": list(sub.get("keywords", [])),
                        "categories": list(sub.get("categories", [])),
                    }
                    for t, sub in (self.state or {}).get("subscriptions", {}).items()
                }
                cur = subscriptions.get(target, {"keywords": [], "categories": []})
                cur["keywords"] = [k for k in cur["keywords"] if k not in removed_kw]
                cur["categories"] = [
                    c for c in cur["categories"] if c not in removed_cat
                ]
                if cur["keywords"] or cur["categories"]:
                    subscriptions[target] = cur
                else:
                    subscriptions.pop(target, None)

                if subscriptions:
                    state = {
                        "version": WATCH_STATE_VERSION,
                        "cursor": (self.state or {}).get("cursor"),
                        "subscriptions": subscriptions,
                    }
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
                subscriptions = {
                    t: {
                        "keywords": list(sub.get("keywords", [])),
                        "categories": list(sub.get("categories", [])),
                    }
                    for t, sub in (self.state or {}).get("subscriptions", {}).items()
                    if t != target
                }
                if subscriptions:
                    state = {
                        "version": WATCH_STATE_VERSION,
                        "cursor": (self.state or {}).get("cursor"),
                        "subscriptions": subscriptions,
                    }
                    await self._save_state(WATCH_STATE_KV, state)
                    self.state = state
                else:
                    await self._delete_state(WATCH_STATE_KV)
                    self.state = None
            return True

    async def _update_cursor(self, cursor: str) -> None:
        async with self._state_lock:
            if not self.state or not self.state.get("subscriptions"):
                return
            if self.state.get("cursor") == cursor:
                return
            state = {
                "version": WATCH_STATE_VERSION,
                "cursor": cursor,
                "subscriptions": self.state["subscriptions"],
            }
            await self._save_state(WATCH_STATE_KV, state)
            self.state = state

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
        if not self.targets:
            return
        cursor = self.cursor
        if not cursor:
            snapshot = await self.client.get_selected_snapshot(
                fields="default", limit=1
            )
            await self._update_cursor(str(snapshot["cursor"]).strip())
            return

        upserts_by_id: dict[str, dict] = {}
        new_cursor = cursor
        for _ in range(MAX_CHANGES_PAGES_PER_POLL):
            try:
                page = await self.client.get_selected_changes(new_cursor, limit=100)
            except AihotAPIError as exc:
                if exc.status == 409:
                    self._logger.warning(
                        "AI HOT watch cursor expired (409); re-bootstrapping snapshot."
                    )
                    snapshot = await self.client.get_selected_snapshot(
                        fields="default", limit=1
                    )
                    await self._update_cursor(str(snapshot["cursor"]).strip())
                    return
                raise
            for change in page.get("changes", []):
                if not isinstance(change, dict) or change.get("op") != "upsert":
                    continue
                item = change.get("item")
                if not isinstance(item, dict):
                    continue
                item_id = str(item.get("id") or "")
                if item_id:
                    upserts_by_id[item_id] = item
                else:
                    upserts_by_id[f"_anon_{len(upserts_by_id)}"] = item
            next_cursor = str(page.get("cursor") or "").strip()
            if not next_cursor or next_cursor == new_cursor:
                if next_cursor:
                    new_cursor = next_cursor
                break
            new_cursor = next_cursor
            if not page.get("hasMore"):
                break

        items = list(upserts_by_id.values())
        subscriptions = dict((self.state or {}).get("subscriptions", {}))
        failures: list[BaseException] = []

        if items:
            for target, sub in subscriptions.items():
                if target not in self.targets:
                    continue
                matches: list[tuple[dict, list[str]]] = []
                for item in items:
                    reasons = _match_item(item, sub)
                    if reasons:
                        matches.append((item, reasons))
                if not matches:
                    continue
                try:
                    if self._send_card is not None and await self._send_card(
                        target, matches
                    ):
                        continue
                    text = format_watch_alert(
                        matches, show_links=self._show_links_for_target(target)
                    )
                    for chunk in split_message(
                        text, self._max_chars_for_target(target)
                    ):
                        delivered = await self._send(target, chunk)
                        if delivered is False:
                            raise AihotError(
                                "No platform accepted the selected watch alert"
                            )
                except Exception as exc:  # noqa: BLE001 - continue delivering other targets
                    self._logger.warning(
                        "AI HOT watch alert to %s failed: %s", target, exc
                    )
                    failures.append(exc)

        await self._update_cursor(new_cursor)
        if failures:
            raise failures[0]
