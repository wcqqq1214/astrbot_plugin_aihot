"""Opt-in reset notifications with persisted, content-free deduplication."""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from datetime import UTC, datetime

from .client import AihotError
from .formatter import codex_reset_view, iter_reset_notifications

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


def _valid_fingerprints(value) -> bool:
    return isinstance(value, dict) and all(
        isinstance(key, str) and isinstance(fp, str) for key, fp in value.items()
    )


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
            # A failed baseline read leaves existing subscriptions intact.
            data = await self.client.get_codex_resets()
            baseline = {event["id"]: _fingerprint(event) for event in data["events"]}
            async with self._state_lock:
                subscriptions = dict((self.state or {}).get("subscriptions", {}))
                subscriptions[target] = {"fingerprints": baseline}
                state = {"version": STATE_VERSION, "subscriptions": subscriptions}
                await self._save_state(RESET_STATE_KV, state)
                self.state = state
            if self._last_full_sync is None:
                self._last_full_sync = self._clock()
            self._start()
            return True

    async def disable(self, target: str | None = None) -> bool:
        """Unsubscribe ``target`` (or everyone); returns False if not subscribed."""

        async with self._config_lock:
            if target is not None and target not in self.targets:
                return False
            remaining = {
                key: value
                for key, value in (self.state or {}).get("subscriptions", {}).items()
                if target is not None and key != target
            }
            if not remaining:
                # Cancelling the loop interrupts any check that is waiting on
                # the network or a delivery, so disabling returns promptly.
                await self.close()
            async with self._state_lock:
                if remaining:
                    state = {"version": STATE_VERSION, "subscriptions": remaining}
                    await self._save_state(RESET_STATE_KV, state)
                    self.state = state
                else:
                    await self._delete_state(RESET_STATE_KV)
                    self.state = None
            return True

    async def close(self) -> None:
        task, self._task = self._task, None
        if task is not None and task is not asyncio.current_task():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _ack(self, target: str, fingerprints: dict[str, str]) -> bool:
        """Persist one session's baseline if it is still subscribed."""

        async with self._state_lock:
            subscriptions = (self.state or {}).get("subscriptions", {})
            if target not in subscriptions:
                return False
            if subscriptions[target]["fingerprints"] == fingerprints:
                return True
            state = {
                "version": STATE_VERSION,
                "subscriptions": {
                    **subscriptions,
                    target: {"fingerprints": dict(fingerprints)},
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
                self.last_error = str(exc)[:200] or type(exc).__name__
                self.last_error_at = datetime.now(UTC)
                raise
            self.last_success_at = datetime.now(UTC)

    async def _poll(self, full: bool | None) -> None:
        if not self.targets:
            return
        if full is None:
            full = self._full_sync_due()
        if full:
            data = await self.client.get_codex_resets()
            self._last_full_sync = self._clock()
        else:
            data = await self.client.get_recent_codex_resets()
        failures: list[BaseException] = []
        for target in self.targets:
            try:
                await self._deliver(target, data, full)
            except Exception as exc:  # noqa: BLE001 - other sessions still get theirs
                self._logger.warning(
                    "AI HOT reset notification to %s failed: %s", target, exc
                )
                failures.append(exc)
        if failures:
            raise failures[0]

    async def _deliver(self, target: str, data: dict, full: bool) -> None:
        previous = self.fingerprints(target)
        if full:
            # Replace the full snapshot so withdrawn entries do not linger.
            current = {event["id"] for event in data["events"]}
            acknowledged = {k: v for k, v in previous.items() if k in current}
        else:
            # The recent window omits older events; keep their baseline.
            acknowledged = dict(previous)
        changed: list[dict] = []
        pending: dict[str, str] = {}
        for event in data["events"]:
            fingerprint = _fingerprint(event)
            old_fingerprint = previous.get(event["id"])
            if old_fingerprint == fingerprint:
                continue
            if old_fingerprint is not None and (
                old_fingerprint.startswith(_RENDERED_TEXT_PREFIX)
                or old_fingerprint == _legacy_fingerprint(event)
            ):
                acknowledged[event["id"]] = fingerprint
                continue
            changed.append(event)
            pending[event["id"]] = fingerprint
        if changed:
            for text, completed in iter_reset_notifications(
                {**data, "events": changed},
                show_links=self._show_links(),
            ):
                delivered = await self._send(target, text)
                if delivered is False:
                    # Keep silent adoptions; incomplete events retry next check.
                    await self._ack(target, acknowledged)
                    raise AihotError("No platform accepted the reset notification")
                acknowledged.update({key: pending[key] for key in completed})
                await self._ack(target, acknowledged)
        await self._ack(target, acknowledged)
