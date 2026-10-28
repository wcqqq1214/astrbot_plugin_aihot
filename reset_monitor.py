"""Opt-in reset notifications with persisted, content-free deduplication."""

from __future__ import annotations

import asyncio
import hashlib
import json
import time

from .client import AihotError
from .formatter import codex_reset_view, format_codex_resets

RESET_STATE_KV = "aihot_reset_watch"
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


class ResetMonitor:
    """Own one session subscription and acknowledge only successful sends.

    Locking: ``_config_lock`` serialises enable/disable, ``_poll_lock``
    serialises checks, and ``_state_lock`` guards each persisted write.  A
    configuration change bumps ``_generation`` so a check that is still
    running cannot write stale state back, and disabling never waits for a
    slow network call or delivery.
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
        self._generation = 0
        self._task: asyncio.Task | None = None
        self._clock = clock
        self._show_links = show_links
        self._last_full_sync: float | None = None

    async def restore(self) -> None:
        state = await self._load_state(RESET_STATE_KV, None)
        if state is None:
            return
        if (
            not isinstance(state, dict)
            or state.get("version") != 1
            or not isinstance(state.get("target"), str)
            or not state["target"].strip()
            or not isinstance(state.get("fingerprints"), dict)
            or any(
                not isinstance(key, str) or not isinstance(value, str)
                for key, value in state["fingerprints"].items()
            )
        ):
            self._logger.warning("AI HOT reset watch state is invalid; not restored.")
            return
        self.state = state
        self._start()

    def _start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._loop(), name="aihot-reset-watch")

    async def enable(self, target: str) -> None:
        if not target.strip():
            raise ValueError("target session is required")
        async with self._config_lock:
            if self.state and self.state["target"] == target:
                self._start()
                return
            # A failed baseline read leaves the previous subscription intact.
            data = await self.client.get_codex_resets()
            state = {
                "version": 1,
                "target": target,
                "fingerprints": {
                    event["id"]: _fingerprint(event) for event in data["events"]
                },
            }
            await self.close()
            async with self._state_lock:
                self._generation += 1
                await self._save_state(RESET_STATE_KV, state)
                self.state = state
            self._last_full_sync = self._clock()
            self._start()

    async def disable(self) -> None:
        async with self._config_lock:
            # Cancelling the loop interrupts any check that is waiting on the
            # network or a delivery, so disabling returns promptly.
            await self.close()
            async with self._state_lock:
                self._generation += 1
                await self._delete_state(RESET_STATE_KV)
                self.state = None

    async def close(self) -> None:
        task, self._task = self._task, None
        if task is not None and task is not asyncio.current_task():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _store(self, generation: int, state: dict) -> bool:
        """Persist ``state`` unless the subscription changed meanwhile."""

        async with self._state_lock:
            if generation != self._generation:
                return False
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
            base = self.state
            if base is None:
                return
            generation = self._generation
            if full is None:
                full = self._full_sync_due()
            if full:
                data = await self.client.get_codex_resets()
                self._last_full_sync = self._clock()
            else:
                data = await self.client.get_recent_codex_resets()
            target = base["target"]
            previous = base["fingerprints"]
            if full:
                # Replace the full snapshot so withdrawn entries do not linger.
                current = {event["id"] for event in data["events"]}
                acknowledged = {k: v for k, v in previous.items() if k in current}
            else:
                # The recent window omits older events; keep their baseline.
                acknowledged = dict(previous)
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
                text = format_codex_resets(
                    {**data, "events": [event]},
                    1,
                    notification=True,
                    show_links=self._show_links(),
                )
                delivered = await self._send(target, text)
                if delivered is False:
                    raise AihotError("No platform accepted the reset notification")
                acknowledged[event["id"]] = fingerprint
                # Persist each success so a later send failure retries only the rest.
                base = {**base, "fingerprints": dict(acknowledged)}
                if not await self._store(generation, base):
                    return
            state = {**base, "fingerprints": acknowledged}
            if state != base:
                await self._store(generation, state)
