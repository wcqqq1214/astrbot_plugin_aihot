"""Opt-in reset notifications with persisted, content-free deduplication."""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from collections.abc import Iterable
from datetime import UTC, datetime

from .card_renderer import RenderedPage, build_reset_card
from .client import (
    HOURLY_LIMIT_STATUSES,
    RESET_PROVIDER_ORDER,
    RESET_PROVIDERS,
    AihotAPIError,
    AihotDataError,
    AihotError,
    normalize_reset_provider,
)
from .formatter import (
    MAX_MESSAGE_CHARS,
    MAX_RESET_POSTS,
    codex_reset_post_view,
    codex_reset_view,
    iter_reset_notifications,
)

RESET_STATE_KV = "aihot_reset_watch"
STATE_VERSION = 4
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
    """Reproduce the v2 whole-event hash only while migrating old state."""

    view = codex_reset_view(event)
    del view["audience"]
    return FINGERPRINT_PREFIX + _digest(view)


def _legacy_matches(event: dict, fingerprint: str) -> bool:
    """Adopt an old baseline once; normal polling uses only source views."""

    if fingerprint.startswith(_RENDERED_TEXT_PREFIX):
        return True
    if fingerprint.startswith(FINGERPRINT_PREFIX):
        return fingerprint == _fingerprint(event)
    return fingerprint == _digest(
        {
            key: value
            for key, value in event.items()
            if key not in ("id", "createdAt", "updatedAt")
        }
    )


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
        source = {
            "key": _digest(identity),
            "at": str(post.get("publishedAt") or ""),
            "hash": _digest(rendered),
            "visible": index < MAX_RESET_POSTS,
        }
        # Full history drops complete texts after 30 Beijing days.
        if post.get("fullText") or post.get("fullOriginalText"):
            excerpt = {**post, "fullText": None, "fullOriginalText": None}
            source["excerpt"] = _digest(codex_reset_post_view(excerpt))
        posts.append(source)
    return {
        "audience": _digest(view["audience"]),
        "fields": _digest(
            {
                key: value
                for key, value in view.items()
                if key not in ("posts", "postCount", "audience")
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
    # Adopt localized audiences silently on the first poll after upgrading.
    if "audience" in previous and previous["audience"] != current["audience"]:
        return True
    before = {post["key"]: post for post in previous["posts"]}
    after = {post["key"]: post for post in current["posts"]}
    visible = {key for key, post in before.items() if post["visible"]} | {
        key for key, post in after.items() if post["visible"]
    }
    return any(
        key not in before
        or key not in after
        or (
            before[key]["hash"] != after[key]["hash"]
            and (
                "excerpt" in after[key]
                or before[key].get("excerpt") != after[key]["hash"]
            )
        )
        for key in visible
    )


def _valid_view(view) -> bool:
    return (
        isinstance(view, dict)
        and isinstance(view.get("fields"), str)
        and isinstance(view.get("posts"), list)
        and all(
            isinstance(post, dict)
            and all(isinstance(post.get(field), str) for field in ("key", "at", "hash"))
            and isinstance(post.get("visible"), bool)
            for post in view["posts"]
        )
    )


def _valid_events(value) -> bool:
    return isinstance(value, dict) and all(
        isinstance(key, str) and (isinstance(view, str) or _valid_view(view))
        for key, view in value.items()
    )


def _error_summary(exc: Exception) -> str:
    """Only fixed, localized messages may be exposed by the status command."""

    if isinstance(exc, AihotDataError):
        return "AI HOT 返回的数据格式异常，请稍后再试。"
    if isinstance(exc, AihotAPIError) and exc.status in (429, *HOURLY_LIMIT_STATUSES):
        return "AI HOT 请求过于频繁，将在后续检查中重试。"
    if isinstance(exc, AihotError):
        return "AI HOT 查询或推送失败，稍后会重试，也可检查下平台连接。"
    return "检查或通知发送失败，请查看插件日志。"


def _normalize_providers(providers: Iterable[str]) -> list[str]:
    selected = {normalize_reset_provider(provider) for provider in providers}
    return [provider for provider in RESET_PROVIDER_ORDER if provider in selected]


def _parse_state(state) -> dict | None:
    """Migrate v1/v2/v3 into v4 per-provider baselines, retaining legacy hashes."""

    if not isinstance(state, dict):
        return None
    if state.get("version") == 1:
        target = state.get("target")
        if not isinstance(target, str) or not target.strip():
            return None
        state = {
            "version": 2,
            "subscriptions": {target: {"fingerprints": state.get("fingerprints")}},
        }
    subscriptions = state.get("subscriptions")
    version = state.get("version")
    if version not in (2, 3, STATE_VERSION) or not isinstance(subscriptions, dict):
        return None
    migrated = {}
    for target, subscription in subscriptions.items():
        if not isinstance(target, str) or not target.strip():
            return None
        if not isinstance(subscription, dict):
            return None
        if version == 2:
            fingerprints = subscription.get("fingerprints")
            views = subscription.get("source_views", {})
            if not isinstance(fingerprints, dict) or not all(
                isinstance(v, str) for v in fingerprints.values()
            ):
                return None
            if not isinstance(views, dict) or not all(
                isinstance(key, str) and _valid_view(view)
                for key, view in views.items()
            ):
                return None
            events = {
                key: views.get(key, fingerprint)
                for key, fingerprint in fingerprints.items()
            }
            if not _valid_events(events):
                return None
            migrated[target] = {"providers": {"codex": {"events": dict(events)}}}
        elif version == 3:
            events = subscription.get("events")
            if not _valid_events(events):
                return None
            migrated[target] = {"providers": {"codex": {"events": dict(events)}}}
        else:
            providers = subscription.get("providers")
            if not isinstance(providers, dict) or not providers:
                return None
            parsed_providers: dict[str, dict] = {}
            for provider, pdata in providers.items():
                if provider not in RESET_PROVIDERS or not isinstance(pdata, dict):
                    return None
                events = pdata.get("events")
                if not _valid_events(events):
                    return None
                parsed_providers[provider] = {"events": dict(events)}
            migrated[target] = {"providers": parsed_providers}
    return {"version": STATE_VERSION, "subscriptions": migrated} if migrated else None


class ResetMonitor:
    """Deliver reset changes to subscribed sessions, acknowledging per session & provider.

    Each session keeps its own fingerprint baseline per provider, so a delivery
    failure in one session or provider never hides or repeats changes for another.
    Only providers with at least one subscriber are polled.

    Locking: ``_config_lock`` serialises enable/disable, ``_poll_lock``
    serialises checks, and ``_state_lock`` guards each persisted write.  A
    check only updates subscriptions that are still active when it writes, and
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
        self.state: dict | None = None
        # A renewed subscription must never accept an old poll's delivery or ack.
        self._generations: dict[tuple[str, str], object] = {}
        self._config_lock = asyncio.Lock()
        self._poll_lock = asyncio.Lock()
        self._state_lock = asyncio.Lock()
        self._task: asyncio.Task | None = None
        self._clock = clock
        self._show_links = show_links
        self._show_links_for_target = show_links_for_target
        self._max_chars_for_target = max_chars_for_target
        self._render_cards = render_cards
        self._last_full_sync: dict[str, float | None] = {}
        # Runtime health for status replies; not persisted.
        self.last_success_at: datetime | None = None
        self.last_error: str | None = None
        self.last_error_at: datetime | None = None

    @property
    def targets(self) -> list[str]:
        return list((self.state or {}).get("subscriptions", {}))

    def subscribed_providers(self, target: str) -> list[str]:
        subscription = (self.state or {}).get("subscriptions", {}).get(target)
        if not isinstance(subscription, dict):
            return []
        providers = subscription.get("providers")
        if isinstance(providers, dict):
            return [p for p in RESET_PROVIDER_ORDER if p in providers]
        if "events" in subscription:
            return ["codex"]
        return []

    def active_providers(self) -> list[str]:
        active = {
            provider
            for target in self.targets
            for provider in self.subscribed_providers(target)
        }
        return [p for p in RESET_PROVIDER_ORDER if p in active]

    def event_states(self, target: str, provider: str = "codex") -> dict:
        subscription = (self.state or {}).get("subscriptions", {}).get(target)
        if not isinstance(subscription, dict):
            return {}
        providers = subscription.get("providers")
        if isinstance(providers, dict):
            pdata = providers.get(provider)
            return dict(pdata["events"]) if isinstance(pdata, dict) else {}
        if provider == "codex" and "events" in subscription:
            return dict(subscription["events"])
        return {}

    def _target_show_links(self, target: str) -> bool:
        if self._show_links_for_target is not None:
            return bool(self._show_links_for_target(target))
        return bool(self._show_links())

    def _target_max_chars(self, target: str) -> int:
        if self._max_chars_for_target is not None:
            return int(self._max_chars_for_target(target))
        return MAX_MESSAGE_CHARS

    async def _fetch_resets(self, provider: str, *, recent: bool) -> dict:
        if provider == "codex":
            return await (
                self.client.get_recent_codex_resets()
                if recent
                else self.client.get_codex_resets()
            )
        return await (
            self.client.get_recent_resets(provider)
            if recent
            else self.client.get_resets(provider)
        )

    async def restore(self) -> None:
        raw = await self._load_state(RESET_STATE_KV, None)
        if raw is None:
            return
        state = _parse_state(raw)
        if state is None:
            self._logger.warning("AI HOT reset watch state is invalid; not restored.")
            return
        if state != raw:
            await self._save_state(RESET_STATE_KV, state)
        self.state = state
        self._generations = {
            (target, provider): object()
            for target in self.targets
            for provider in self.subscribed_providers(target)
        }
        self._last_full_sync = {}
        self._start()

    def _start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._loop(), name="aihot-reset-watch")

    async def enable(
        self, target: str, providers: Iterable[str] = ("codex",)
    ) -> list[str]:
        """Subscribe ``target`` to ``providers``; returns newly added providers."""

        if not target.strip():
            raise ValueError("target session is required")
        requested = _normalize_providers(providers)
        if not requested:
            raise ValueError("请至少选择一个重置源")
        async with self._config_lock:
            existing = set(self.subscribed_providers(target))
            to_add = [provider for provider in requested if provider not in existing]
            if not to_add:
                self._start()
                return []
            currently_active = set(self.active_providers())
            first_for_provider = {
                provider: provider not in currently_active for provider in to_add
            }
            # A failed baseline read leaves existing subscriptions intact.
            baselines: dict[str, dict] = {}
            for provider in to_add:
                data = await self._fetch_resets(provider, recent=False)
                baselines[provider] = {
                    event["id"]: _source_view(event) for event in data["events"]
                }
            async with self._state_lock:
                subscriptions = {
                    t: {
                        "providers": {
                            p: {"events": dict(pdata["events"])}
                            for p, pdata in (
                                sub.get("providers")
                                or {"codex": {"events": sub.get("events", {})}}
                            ).items()
                        }
                    }
                    for t, sub in (self.state or {}).get("subscriptions", {}).items()
                }
                target_providers = dict(
                    subscriptions.get(target, {}).get("providers", {})
                )
                for provider in to_add:
                    target_providers[provider] = {"events": baselines[provider]}
                subscriptions[target] = {"providers": target_providers}
                state = {"version": STATE_VERSION, "subscriptions": subscriptions}
                await self._save_state(RESET_STATE_KV, state)
                self.state = state
                for provider in to_add:
                    self._generations[(target, provider)] = object()
            for provider, is_first in first_for_provider.items():
                if is_first:
                    self._last_full_sync[provider] = self._clock()
            self._start()
            return to_add

    async def disable(
        self, target: str | None = None, providers: Iterable[str] | None = None
    ) -> list[str]:
        """Unsubscribe ``target`` (all or selected providers); returns removed list."""

        requested = _normalize_providers(providers) if providers is not None else None
        async with self._config_lock:
            if target is None:
                previous = self.active_providers()
                if not previous and not self.targets:
                    return []
                await self.close()
                async with self._state_lock:
                    await self._delete_state(RESET_STATE_KV)
                    self.state = None
                    self._generations.clear()
                    self._last_full_sync.clear()
                return previous or ["codex"]

            if target not in self.targets:
                return []
            subscribed = self.subscribed_providers(target)
            removed = (
                subscribed
                if requested is None
                else [p for p in subscribed if p in requested]
            )
            if not removed:
                return []
            remaining_global = any(
                other != target
                or any(p not in removed for p in self.subscribed_providers(other))
                for other in self.targets
            )
            if not remaining_global:
                # Cancelling the loop interrupts any check that is waiting on
                # the network or a delivery, so disabling returns promptly.
                await self.close()
            async with self._state_lock:
                # Read after acquiring the lock so another session's recent ack
                # is not overwritten by a stale pre-lock snapshot.
                subscriptions = {}
                for t, sub in (self.state or {}).get("subscriptions", {}).items():
                    p_map = dict(
                        sub.get("providers")
                        or {"codex": {"events": sub.get("events", {})}}
                    )
                    if t == target:
                        for provider in removed:
                            p_map.pop(provider, None)
                    if p_map:
                        subscriptions[t] = {
                            "providers": {
                                p: {"events": dict(pdata["events"])}
                                for p, pdata in p_map.items()
                            }
                        }
                if subscriptions:
                    state = {"version": STATE_VERSION, "subscriptions": subscriptions}
                    await self._save_state(RESET_STATE_KV, state)
                    self.state = state
                else:
                    await self._delete_state(RESET_STATE_KV)
                    self.state = None
                for provider in removed:
                    self._generations.pop((target, provider), None)
                active = set(self.active_providers())
                for provider in list(self._last_full_sync):
                    if provider not in active:
                        self._last_full_sync.pop(provider, None)
            return removed

    async def close(self) -> None:
        task, self._task = self._task, None
        if task is not None and task is not asyncio.current_task():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _ack(
        self,
        target: str,
        provider: str,
        generation: object,
        events: dict,
    ) -> bool:
        """Persist one session's provider baseline if still subscribed."""

        async with self._state_lock:
            subscriptions = (self.state or {}).get("subscriptions", {})
            if self._generations.get((target, provider)) is not generation:
                return False
            target_sub = subscriptions.get(target, {})
            providers_map = dict(target_sub.get("providers", {}))
            provider_entry = {"events": dict(events)}
            if providers_map.get(provider) == provider_entry:
                return True
            providers_map[provider] = provider_entry
            state = {
                "version": STATE_VERSION,
                "subscriptions": {
                    **subscriptions,
                    target: {"providers": providers_map},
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

    def _full_sync_due(self, provider: str) -> bool:
        last = self._last_full_sync.get(provider)
        return last is None or self._clock() - last >= FULL_SYNC_SECONDS

    async def poll(self, *, full: bool | None = None) -> None:
        """Check for changes across active providers; ``full`` forces/skips full snapshots."""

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
        by_provider: dict[str, list[tuple[str, object]]] = {}
        for (target, provider), generation in list(self._generations.items()):
            by_provider.setdefault(provider, []).append((target, generation))
        failures: list[BaseException] = []
        for provider in RESET_PROVIDER_ORDER:
            subscribers = by_provider.get(provider)
            if not subscribers:
                continue
            use_full = self._full_sync_due(provider) if full is None else full
            try:
                data = await self._fetch_resets(provider, recent=not use_full)
            except Exception as exc:  # noqa: BLE001 - other providers still poll
                self._logger.warning("AI HOT %s reset poll failed: %s", provider, exc)
                failures.append(exc)
                continue
            # The snapshot is shared. Only the set of unacknowledged IDs differs.
            views = {event["id"]: _source_view(event) for event in data["events"]}
            cards: dict[tuple[str, ...], list[RenderedPage]] = {}
            provider_failed = False
            for target, generation in subscribers:
                try:
                    await self._deliver(
                        target, provider, generation, data, use_full, views, cards
                    )
                except Exception as exc:  # noqa: BLE001 - other sessions still get theirs
                    self._logger.warning(
                        "AI HOT %s reset notification to %s failed: %s",
                        provider,
                        target,
                        exc,
                    )
                    failures.append(exc)
                    provider_failed = True
            if provider_failed:
                if use_full:
                    # A failed page may contain an old event absent from /recent.
                    # Retry the full snapshot next round, preserving per-session acks.
                    self._last_full_sync[provider] = None
            elif use_full:
                self._last_full_sync[provider] = self._clock()
        if failures:
            raise failures[0]

    async def _deliver(
        self,
        target: str,
        provider: str,
        generation: object,
        data: dict,
        full: bool,
        views: dict[str, dict],
        cards: dict[tuple[str, ...], list[RenderedPage]],
    ) -> None:
        if self._generations.get((target, provider)) is not generation:
            return
        previous = self.event_states(target, provider)
        if full:
            # Replace the full snapshot so withdrawn entries do not linger.
            acknowledged = {k: v for k, v in previous.items() if k in views}
        else:
            # The recent window omits older events; keep their baseline.
            acknowledged = dict(previous)
        changed: list[dict] = []
        pending: dict[str, dict] = {}
        for event in data["events"]:
            view = views[event["id"]]
            old_view = previous.get(event["id"])
            if isinstance(old_view, dict):
                view = _merge_source_view(
                    old_view, view, None if full else data.get("historyFrom")
                )
                unchanged = not _source_changed(old_view, view)
            else:
                unchanged = isinstance(old_view, str) and _legacy_matches(
                    event, old_view
                )
            if unchanged:
                acknowledged[event["id"]] = view
                continue
            changed.append(event)
            pending[event["id"]] = view
        if not changed:
            await self._ack(target, provider, generation, acknowledged)
            return

        snapshot = {**data, "events": changed}
        ids = tuple(pending)
        if self._render_cards and ids not in cards:
            cards[ids] = await self._render_cards(
                build_reset_card(snapshot, provider=provider, notification=True)
            )
        if images := cards.get(ids):
            start = 0
            for image in images:
                if self._generations.get((target, provider)) is not generation:
                    return
                if await self._send(target, image) is False:
                    raise AihotError("No platform accepted the reset notification")
                for key in ids[start : start + image.count]:
                    acknowledged[key] = pending[key]
                start += image.count
                if not await self._ack(target, provider, generation, acknowledged):
                    return
            return

        for text, completed in iter_reset_notifications(
            snapshot,
            provider=provider,
            show_links=self._target_show_links(target),
            max_chars=self._target_max_chars(target),
        ):
            if self._generations.get((target, provider)) is not generation:
                return
            if await self._send(target, text) is False:
                await self._ack(target, provider, generation, acknowledged)
                raise AihotError("No platform accepted the reset notification")
            acknowledged.update({key: pending[key] for key in completed})
            if not await self._ack(target, provider, generation, acknowledged):
                return
