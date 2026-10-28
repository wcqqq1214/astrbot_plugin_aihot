"""Opt-in reset notifications with persisted, content-free deduplication."""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from datetime import UTC, datetime

from .client import AihotAPIError, AihotDataError, AihotError
from .formatter import (
    MAX_RESET_POSTS,
    codex_reset_post_view,
    codex_reset_view,
    iter_reset_notifications,
)

RESET_STATE_KV = "aihot_reset_watch"
STATE_VERSION = 2
# Upstream collects every 10 minutes and allows one read per client per
# 10 minutes on the reset endpoints.
POLL_SECONDS = 600
# Regular checks use the recent window; a periodic full snapshot reconciles
# withdrawn events, which the recent window cannot reveal.
FULL_SYNC_SECONDS = 6 * 60 * 60


FINGERPRINT_PREFIX = "fields-v3:"
# Earlier releases hashed the rendered notification text.  Those hashes cannot
# be recomputed once the wording changes, so they are adopted silently.
_RENDERED_TEXT_PREFIX = "display-v2:"


def _fingerprint(event: dict) -> str:
    # Hash the displayed source values, not the rendered text, so wording
    # changes in the formatter never replay history to subscribers.
    view = codex_reset_view(event)
    encoded = json.dumps(view, ensure_ascii=False, sort_keys=True).encode()
    return FINGERPRINT_PREFIX + hashlib.sha256(encoded).hexdigest()


def _legacy_fingerprint(event: dict) -> str:
    """Recognize unchanged v1 entries without replaying history on upgrade."""

    content = {
        key: value
        for key, value in event.items()
        if key not in ("id", "createdAt", "updatedAt")
    }
    encoded = json.dumps(content, ensure_ascii=False, sort_keys=True).encode()
    return hashlib.sha256(encoded).hexdigest()


def _digest(value) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()


def _source_view(event: dict) -> dict:
    """Keep only hashes and source times, never source text or URLs.

    Per-post hashes let a recent response omit older posts without pretending
    they were deleted. Hidden post edits remain silent, as in the renderer.
    """

    view = codex_reset_view(event)
    posts = []
    for index, post in enumerate(event.get("posts") or []):
        rendered = codex_reset_post_view(post)
        identity = (
            post.get("id")
            or post.get("url")
            or (
                (post.get("publishedAt"), post.get("stage"))
                if post.get("publishedAt")
                else (post.get("stage"), index)
            )
        )
        posts.append(
            {
                "key": _digest(identity),
                "at": str(post.get("publishedAt") or ""),
                "hash": _digest(rendered),
                "visible": index < MAX_RESET_POSTS,
            }
        )
    return {
        "fields": _digest(
            {
                key: value
                for key, value in view.items()
                if key not in ("posts", "postCount")
            }
        ),
        "posts": posts,
    }


def _timestamp(value: str) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value)
        return moment if moment.tzinfo is not None else None
    except ValueError:
        return None


def _merge_source_view(previous: dict, current: dict, history_from: str | None) -> dict:
    cutoff = _timestamp(history_from or "")
    if cutoff is None:
        return current
    present = {post["key"] for post in current["posts"]}
    retained = [
        post
        for post in previous["posts"]
        if post["key"] not in present
        and ((at := _timestamp(post["at"])) is None or at < cutoff)
    ]
    return {**current, "posts": [*current["posts"], *retained]}


def _source_changed(previous: dict, current: dict) -> bool:
    if previous["fields"] != current["fields"] or len(previous["posts"]) != len(
        current["posts"]
    ):
        return True
    before = {post["key"]: post for post in previous["posts"]}
    after = {post["key"]: post for post in current["posts"]}
    visible = {key for key, post in before.items() if post["visible"]} | {
        key for key, post in after.items() if post["visible"]
    }
    return any(
        key not in before
        or key not in after
        or before[key]["hash"] != after[key]["hash"]
        for key in visible
    )


def _valid_fingerprints(value) -> bool:
    return isinstance(value, dict) and all(
        isinstance(key, str) and isinstance(fp, str) for key, fp in value.items()
    )


def _error_summary(exc: Exception) -> str:
    """Only fixed, localized messages may be exposed by the status command."""

    if isinstance(exc, AihotDataError):
        return "AI HOT 返回的数据格式异常，请稍后再试。"
    if isinstance(exc, AihotAPIError) and exc.status == 429:
        return "AI HOT 请求过于频繁，将在后续检查中重试。"
    if isinstance(exc, AihotError):
        return "AI HOT 查询或通知投递失败，请稍后重试或检查平台连接。"
    return "检查或通知发送失败，请查看插件日志。"


def _parse_state(state) -> dict | None:
    """Validate persisted state; version 1 (single target) is upgraded."""

    if not isinstance(state, dict):
        return None
    if state.get("version") == 1:
        target = state.get("target")
        if not isinstance(target, str) or not target.strip():
            return None
        if not _valid_fingerprints(state.get("fingerprints")):
            return None
        return {
            "version": STATE_VERSION,
            "subscriptions": {target: {"fingerprints": state["fingerprints"]}},
        }
    subscriptions = state.get("subscriptions")
    if state.get("version") != STATE_VERSION or not isinstance(subscriptions, dict):
        return None
    for target, subscription in subscriptions.items():
        if not isinstance(target, str) or not target.strip():
            return None
        if not isinstance(subscription, dict) or not _valid_fingerprints(
            subscription.get("fingerprints")
        ):
            return None
        views = subscription.get("source_views", {})
        if not isinstance(views, dict) or any(
            not isinstance(key, str)
            or not isinstance(view, dict)
            or not isinstance(view.get("fields"), str)
            or not isinstance(view.get("posts"), list)
            or any(
                not isinstance(post, dict)
                or any(
                    not isinstance(post.get(field), str)
                    for field in ("key", "at", "hash")
                )
                or not isinstance(post.get("visible"), bool)
                for post in view["posts"]
            )
            for key, view in views.items()
        ):
            return None
    return state if subscriptions else None


class ResetMonitor:
    """Deliver reset changes to subscribed sessions, acknowledging per session.

    Each session keeps its own fingerprint baseline, so a delivery failure in
    one session never hides or repeats changes for another.  Changes found in
    one check are merged into bounded pages per session.

    Locking: ``_config_lock`` serialises enable/disable, ``_poll_lock``
    serialises checks, and ``_state_lock`` guards each persisted write.  A
    check only updates sessions that are still subscribed when it writes, and
    disabling never waits for a slow network call or delivery.
    """

    def __init__(
        self,
        client,
        *,
        load_state,
        save_state,
        delete_state,
        send,
        logger,
        clock=time.monotonic,
        show_links=lambda: True,
    ) -> None:
        self.client = client
        self._load_state = load_state
        self._save_state = save_state
        self._delete_state = delete_state
        self._send = send
        self._logger = logger
        self.state: dict | None = None
        # A renewed subscription must never accept an old poll's delivery or ack.
        self._generations: dict[str, object] = {}
        self._config_lock = asyncio.Lock()
        self._poll_lock = asyncio.Lock()
        self._state_lock = asyncio.Lock()
        self._task: asyncio.Task | None = None
        self._clock = clock
        self._show_links = show_links
        self._last_full_sync: float | None = None
        # Runtime health for status replies; not persisted.
        self.last_success_at: datetime | None = None
        self.last_error: str | None = None
        self.last_error_at: datetime | None = None

    @property
    def targets(self) -> list[str]:
        return list((self.state or {}).get("subscriptions", {}))

    def fingerprints(self, target: str) -> dict[str, str]:
        subscription = (self.state or {}).get("subscriptions", {}).get(target)
        return dict(subscription["fingerprints"]) if subscription else {}

    async def restore(self) -> None:
        raw = await self._load_state(RESET_STATE_KV, None)
        if raw is None:
            return
        state = _parse_state(raw)
        if state is None:
            self._logger.warning("AI HOT reset watch state is invalid; not restored.")
            return
        if state is not raw:
            await self._save_state(RESET_STATE_KV, state)
        self.state = state
        self._generations = {target: object() for target in self.targets}
        self._start()

    def _start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._loop(), name="aihot-reset-watch")

    async def enable(self, target: str) -> bool:
        """Subscribe ``target``; returns False when it was already subscribed."""

        if not target.strip():
            raise ValueError("target session is required")
        async with self._config_lock:
            if target in self.targets:
                self._start()
                return False
            first_subscription = not self.targets
            # A failed baseline read leaves existing subscriptions intact.
            data = await self.client.get_codex_resets()
            baseline = {event["id"]: _fingerprint(event) for event in data["events"]}
            async with self._state_lock:
                subscriptions = dict((self.state or {}).get("subscriptions", {}))
                subscriptions[target] = {
                    "fingerprints": baseline,
                    "source_views": {
                        event["id"]: _source_view(event) for event in data["events"]
                    },
                }
                state = {"version": STATE_VERSION, "subscriptions": subscriptions}
                await self._save_state(RESET_STATE_KV, state)
                self.state = state
                self._generations[target] = object()
            if first_subscription:
                self._last_full_sync = self._clock()
            self._start()
            return True

    async def disable(self, target: str | None = None) -> bool:
        """Unsubscribe ``target`` (or everyone); returns False if not subscribed."""

        async with self._config_lock:
            if target is not None and target not in self.targets:
                return False
            if target is None or self.targets == [target]:
                # Cancelling the loop interrupts any check that is waiting on
                # the network or a delivery, so disabling returns promptly.
                await self.close()
            async with self._state_lock:
                # Read after acquiring the lock so another session's recent ack
                # is not overwritten by a stale pre-lock snapshot.
                remaining = {
                    key: value
                    for key, value in (self.state or {})
                    .get("subscriptions", {})
                    .items()
                    if target is not None and key != target
                }
                if remaining:
                    state = {"version": STATE_VERSION, "subscriptions": remaining}
                    await self._save_state(RESET_STATE_KV, state)
                    self.state = state
                else:
                    await self._delete_state(RESET_STATE_KV)
                    self.state = None
                if target is None:
                    self._generations.clear()
                else:
                    self._generations.pop(target, None)
            return True

    async def close(self) -> None:
        task, self._task = self._task, None
        if task is not None and task is not asyncio.current_task():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _ack(
        self,
        target: str,
        generation: object,
        fingerprints: dict[str, str],
        source_views: dict,
    ) -> bool:
        """Persist one session's baseline if it is still subscribed."""

        async with self._state_lock:
            subscriptions = (self.state or {}).get("subscriptions", {})
            if self._generations.get(target) is not generation:
                return False
            subscription = {
                "fingerprints": dict(fingerprints),
                "source_views": dict(source_views),
            }
            if subscriptions[target] == subscription:
                return True
            state = {
                "version": STATE_VERSION,
                "subscriptions": {
                    **subscriptions,
                    target: subscription,
                },
            }
            await self._save_state(RESET_STATE_KV, state)
            self.state = state
            return True

    async def _loop(self) -> None:
        while True:
            # Delay after each completed check, including backoff and delivery.
            await asyncio.sleep(POLL_SECONDS)
            try:
                await self.poll()
            except Exception as exc:  # noqa: BLE001 - keep monitoring after failures
                self._logger.error("AI HOT reset watch check failed: %s", exc)

    def _full_sync_due(self) -> bool:
        return (
            self._last_full_sync is None
            or self._clock() - self._last_full_sync >= FULL_SYNC_SECONDS
        )

    async def poll(self, *, full: bool | None = None) -> None:
        """Check for changes; ``full`` forces or skips a full snapshot read."""

        async with self._poll_lock:
            try:
                await self._poll(full)
            except Exception as exc:
                self.last_error = _error_summary(exc)
                self.last_error_at = datetime.now(UTC)
                raise
            self.last_success_at = datetime.now(UTC)

    async def _poll(self, full: bool | None) -> None:
        if not self.targets:
            return
        subscriptions = list(self._generations.items())
        if full is None:
            full = self._full_sync_due()
        if full:
            data = await self.client.get_codex_resets()
        else:
            data = await self.client.get_recent_codex_resets()
        failures: list[BaseException] = []
        for target, generation in subscriptions:
            try:
                await self._deliver(target, generation, data, full)
            except Exception as exc:  # noqa: BLE001 - other sessions still get theirs
                self._logger.warning(
                    "AI HOT reset notification to %s failed: %s", target, exc
                )
                failures.append(exc)
        if failures:
            if full:
                # A failed page may contain an old event absent from /recent.
                # Retry the full snapshot next round, preserving per-session acks.
                self._last_full_sync = None
            raise failures[0]
        if full:
            self._last_full_sync = self._clock()

    async def _deliver(
        self, target: str, generation: object, data: dict, full: bool
    ) -> None:
        if self._generations.get(target) is not generation:
            return
        previous = self.fingerprints(target)
        previous_views = (
            (self.state or {})
            .get("subscriptions", {})
            .get(target, {})
            .get("source_views", {})
        )
        if full:
            # Replace the full snapshot so withdrawn entries do not linger.
            current = {event["id"] for event in data["events"]}
            acknowledged = {k: v for k, v in previous.items() if k in current}
        else:
            # The recent window omits older events; keep their baseline.
            acknowledged = dict(previous)
        acknowledged_views = {
            key: view for key, view in previous_views.items() if key in acknowledged
        }
        changed: list[dict] = []
        pending: dict[str, str] = {}
        pending_views: dict[str, dict] = {}
        for event in data["events"]:
            fingerprint = _fingerprint(event)
            old_fingerprint = previous.get(event["id"])
            view = _source_view(event)
            old_view = previous_views.get(event["id"])
            if old_view is not None:
                view = _merge_source_view(
                    old_view, view, None if full else data.get("historyFrom")
                )
                unchanged = not _source_changed(old_view, view)
            else:
                unchanged = old_fingerprint == fingerprint
            if unchanged or (
                old_fingerprint is not None
                and (
                    old_fingerprint.startswith(_RENDERED_TEXT_PREFIX)
                    or old_fingerprint == _legacy_fingerprint(event)
                )
            ):
                acknowledged[event["id"]] = fingerprint
                acknowledged_views[event["id"]] = view
                continue
            changed.append(event)
            pending[event["id"]] = fingerprint
            pending_views[event["id"]] = view
        if changed:
            for text, completed in iter_reset_notifications(
                {**data, "events": changed},
                show_links=self._show_links(),
            ):
                if self._generations.get(target) is not generation:
                    return
                delivered = await self._send(target, text)
                if delivered is False:
                    # Keep silent adoptions; incomplete events retry next check.
                    await self._ack(
                        target, generation, acknowledged, acknowledged_views
                    )
                    raise AihotError("No platform accepted the reset notification")
                acknowledged.update({key: pending[key] for key in completed})
                acknowledged_views.update(
                    {key: pending_views[key] for key in completed}
                )
                if not await self._ack(
                    target, generation, acknowledged, acknowledged_views
                ):
                    return
        await self._ack(target, generation, acknowledged, acknowledged_views)
