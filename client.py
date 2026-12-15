"""Small, anonymous AI HOT REST API v1 client.

The client deliberately keeps only bounded in-memory state.  It is designed to
be owned by one plugin instance, and accepts a logger from that owner so the
plugin does not create a second logging configuration.
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import quote, unquote, urlsplit

import httpx

BASE_URL = "https://aihot.news"
# Identify the integration politely; the API needs no key or actor ID.
USER_AGENT = (
    "astrbot_plugin_aihot (+https://github.com/wcqqq1214/astrbot_plugin_aihot) "
    f"python-httpx/{httpx.__version__}"
)

# Server-side shared-cache defaults.  A response Cache-Control s-maxage wins
# over these values for the URL that returned it.
THROTTLE_SECONDS: dict[str, int] = {
    "/api/v1/items": 60,
    "/api/v1/hot-topics": 300,
    "/api/v1/selected/snapshot": 300,
    "/api/v1/selected/changes": 60,
    "/api/v1/codex-resets": 600,
    "/api/v1/claude-resets": 600,
    "/api/v1/antigravity-resets": 600,
    "/api/v1/grok-bot-resets": 600,
}
# Published per-client read limits.  The reset endpoints allow one read per
# client every 10 minutes (the upstream collection cadence), so cached copies
# are never revalidated sooner, whatever s-maxage says.
MIN_FRESHNESS_SECONDS: dict[str, int] = {
    "/api/v1/codex-resets": 600,
    "/api/v1/claude-resets": 600,
    "/api/v1/antigravity-resets": 600,
    "/api/v1/grok-bot-resets": 600,
}
DEFAULT_THROTTLE_SECONDS = 30
DEFAULT_STALE_IF_ERROR_SECONDS = 300

HOURLY_LIMIT_STATUSES = frozenset({566, 567})

MAX_5XX_RETRIES = 3
MAX_429_RETRIES = 3
REQUEST_TIMEOUT = 15.0
# Each entry may hold a full response; keyword searches create one entry per
# query, so keep the bound small.
MAX_CACHE_ENTRIES = 128

RESET_PROVIDER_ORDER = ("codex", "claude", "antigravity", "grok")
RESET_PROVIDERS: dict[str, dict[str, str]] = {
    "codex": {
        "name": "Codex",
        "source": "Tibo / Andrew",
        "path": "/api/v1/codex-resets",
        "recent_path": "/api/v1/codex-resets/recent",
        "calendar_url": "https://aihot.news/codex-reset",
    },
    "claude": {
        "name": "Claude",
        "source": "ClaudeDevs / Lydia",
        "path": "/api/v1/claude-resets",
        "recent_path": "/api/v1/claude-resets/recent",
        "calendar_url": "https://aihot.news/claude-reset",
    },
    "antigravity": {
        "name": "Antigravity",
        "source": "Varun",
        "path": "/api/v1/antigravity-resets",
        "recent_path": "/api/v1/antigravity-resets/recent",
        "calendar_url": "https://aihot.news/antigravity-reset",
    },
    "grok": {
        "name": "Grok Bot",
        "source": "@bot",
        "path": "/api/v1/grok-bot-resets",
        "recent_path": "/api/v1/grok-bot-resets/recent",
        "calendar_url": "https://aihot.news/grok-bot-reset",
    },
}
RESET_PROVIDER_ALIASES: dict[str, str] = {
    "codex": "codex",
    "claude": "claude",
    "antigravity": "antigravity",
    "ag": "antigravity",
    "agy": "antigravity",
    "grok": "grok",
    "grok-bot": "grok",
    "grok_bot": "grok",
    "grokbot": "grok",
}


def normalize_reset_provider(raw: str) -> str:
    """Normalize a user-supplied reset provider name or alias."""

    key = RESET_PROVIDER_ALIASES.get(str(raw or "").strip().lower())
    if key is None:
        raise ValueError("不支持的重置源，可选：codex、claude、antigravity、grok")
    return key


VALID_MODES = ("selected", "all")
VALID_WINDOWS = ("24h", "7d")
VALID_BY = ("timeline", "published")
VALID_CATEGORIES = (
    "ai-models",
    "ai-products",
    "industry",
    "paper",
    "tip",
    "opinion",
)
# OpenAPI declares publicId as a string with maxLength 128.
MAX_PUBLIC_ID_CHARS = 128

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_WEEK_RE = re.compile(r"^\d{4}-W(0[1-9]|[1-4]\d|5[0-3])$")
_MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
_S_MAXAGE_RE = re.compile(r"(?:^|,)\s*s-maxage\s*=\s*\"?(\d+)\"?", re.IGNORECASE)
_STALE_IF_ERROR_RE = re.compile(
    r"(?:^|,)\s*stale-if-error\s*=\s*\"?(\d+)\"?", re.IGNORECASE
)


class _NoopLogger:
    """Logger seam used when the client is exercised outside AstrBot."""

    def debug(self, *args: Any, **kwargs: Any) -> None:
        return None

    info = debug
    warning = debug
    error = debug


class AihotError(Exception):
    """Base error for AI HOT API failures."""


class AihotDataError(AihotError):
    """The API answered with a payload this client cannot use."""


class AihotNotModified(AihotError):
    """The server returned 304 but no cached copy is available."""


class AihotAPIError(AihotError):
    """The API returned a non-success response (Problem JSON)."""

    def __init__(
        self,
        status: int,
        code: str,
        title: str = "",
        detail: str = "",
        request_id: str = "",
    ) -> None:
        self.status = status
        self.code = code
        self.title = title
        self.detail = detail
        self.request_id = request_id
        super().__init__(f"[{status}] {code}: {detail or title}")

    @classmethod
    def from_response(cls, response: httpx.Response) -> AihotAPIError:
        try:
            problem = response.json()
        except (TypeError, ValueError):
            problem = {}
        if not isinstance(problem, dict):
            problem = {}
        return cls(
            status=response.status_code,
            code=str(problem.get("code") or "unknown"),
            title=str(problem.get("title") or ""),
            detail=str(problem.get("detail") or ""),
            request_id=response.headers.get("x-request-id", ""),
        )


def _parse_retry_after(response: httpx.Response, default: float = 5.0) -> float:
    """Parse Retry-After delay-seconds or an HTTP-date.

    RFC 9110 allows an integer delay or an IMF-fixdate.  A malformed value is
    treated as absent.  Delays are not capped: capping would violate the API's
    back-pressure signal and can turn a busy-loop into an outage amplifier.
    """

    raw = response.headers.get("retry-after")
    if not raw:
        return default
    value = raw.strip()
    if value.isdigit():
        return float(int(value))
    try:
        numeric = float(value)
    except ValueError:
        numeric = None
    if numeric is not None and numeric >= 0:
        return numeric
    try:
        retry_at = parsedate_to_datetime(value)
    except (TypeError, ValueError, OverflowError):
        return default
    if retry_at.tzinfo is None:
        retry_at = retry_at.replace(tzinfo=UTC)
    return max(0.0, (retry_at - datetime.now(UTC)).total_seconds())


def _cache_control_seconds(header: str | None, pattern: re.Pattern[str]) -> int | None:
    if not header:
        return None
    match = pattern.search(header)
    if not match:
        return None
    return int(match.group(1))


def story_id_from_link(link: str) -> str:
    """Extract a story publicId from an AI HOT story HTML link.

    The hot-topic API returns ``links.story`` as a page URL; its final path
    segment is the publicId.  The page itself must never be requested.
    """

    path = urlsplit(link.strip()).path.rstrip("/")
    return unquote(path.rsplit("/", 1)[-1])


def _validate_reset_snapshot(data: dict) -> dict:
    """Reject reset snapshots that could corrupt deduplication state."""

    events = data.get("events")
    if (
        data.get("schemaVersion") != 1
        or not isinstance(events, list)
        or any(
            not isinstance(event, dict)
            or not isinstance(event.get("id"), str)
            or not event["id"]
            or event.get("type") not in ("direct_reset", "reset_credit")
            or event.get("status") not in ("announced", "confirmed")
            or not isinstance(event.get("posts"), list)
            or any(not isinstance(post, dict) for post in event["posts"])
            or any(
                event.get(key) is not None and not isinstance(event[key], dict)
                for key in ("schedule", "presentation", "estimate")
            )
            for event in events
        )
        or len({event["id"] for event in events}) != len(events)
    ):
        raise AihotDataError("AI HOT returned an invalid Codex reset snapshot")
    return data


def _validate_selected_snapshot(data: dict) -> dict:
    """Reject malformed selected-snapshot payloads before storing a sync cursor."""

    cursor = data.get("cursor")
    if (
        data.get("schemaVersion") != 1
        or not isinstance(cursor, str)
        or not cursor.strip()
        or not isinstance(data.get("items"), list)
    ):
        raise AihotDataError("AI HOT returned an invalid selected snapshot")
    return data


def _validate_selected_changes(data: dict) -> dict:
    """Reject malformed selected-changes payloads before advancing a sync cursor."""

    cursor = data.get("cursor")
    if (
        data.get("schemaVersion") != 1
        or not isinstance(cursor, str)
        or not cursor.strip()
        or not isinstance(data.get("changes"), list)
    ):
        raise AihotDataError("AI HOT returned an invalid selected changes feed")
    return data


class AihotClient:
    """Thin, spec-compliant client for the AI HOT API v1.

    Values are cached by exact URL.  Requests for the same URL share one
    in-flight task (single-flight), while ETags and Cache-Control permit cheap
    conditional revalidation.  The cache is bounded by ``MAX_CACHE_ENTRIES``.
    """

    def __init__(
        self,
        logger: Any | None = None,
        *,
        http: httpx.AsyncClient | None = None,
        sleep: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        self.logger = logger or _NoopLogger()
        self._logger = self.logger
        self._http = http or httpx.AsyncClient(
            base_url=BASE_URL,
            timeout=REQUEST_TIMEOUT,
            follow_redirects=True,
            headers={
                "User-Agent": USER_AGENT,
                "Accept-Encoding": "gzip",
            },
        )
        # url -> data, completed timestamp, freshness, stale-if-error and ETag
        self._cache: dict[str, dict[str, Any]] = {}
        self._inflight: dict[str, asyncio.Task[dict[str, Any]]] = {}
        self._closed = False
        # Monotonic deadline of the latest server back-pressure signal.
        self._backoff_until = 0.0
        self._backoff_status = 0
        # A test seam that also makes all sleeps easy to audit.
        self._sleep: Callable[[float], Awaitable[None]] = sleep or asyncio.sleep

    @property
    def closed(self) -> bool:
        return self._closed

    async def close(self) -> None:
        """Close the underlying HTTP client and release all in-flight state."""

        if self._closed:
            return
        self._closed = True
        tasks = tuple(self._inflight.values())
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._inflight.clear()
        await self._http.aclose()

    @staticmethod
    def _match_prefix(path: str, table: dict[str, int], default: int) -> int:
        endpoint = urlsplit(path).path
        for prefix, seconds in table.items():
            if endpoint == prefix or endpoint.startswith(prefix + "/"):
                return seconds
        return default

    def backoff_remaining(self) -> float:
        """Seconds until the current rate-limit window ends."""

        return max(0.0, self._backoff_until - time.monotonic())

    def _note_backoff(self, delay: float, status: int) -> float:
        deadline = time.monotonic() + delay
        if deadline > self._backoff_until:
            self._backoff_until = deadline
            self._backoff_status = status
        return deadline

    def _default_freshness(self, path: str) -> int:
        return self._match_prefix(path, THROTTLE_SECONDS, DEFAULT_THROTTLE_SECONDS)

    def _freshness_floor(self, path: str) -> int:
        return self._match_prefix(path, MIN_FRESHNESS_SECONDS, 0)

    def _can_use_cache(self, cached: dict[str, Any], now: float) -> bool:
        return now - cached["at"] < cached["s_maxage"]

    @staticmethod
    def _can_use_stale(cached: dict[str, Any], now: float) -> bool:
        age = now - cached["at"]
        return age <= cached["s_maxage"] + cached["stale_if_error"]

    def _remember(
        self,
        url: str,
        data: dict[str, Any],
        response: httpx.Response,
        completed_at: float,
        *,
        fallback: dict[str, Any] | None = None,
        default_s_maxage: int = DEFAULT_THROTTLE_SECONDS,
        min_s_maxage: int = 0,
    ) -> dict[str, Any]:
        cache_control = response.headers.get("cache-control")
        s_maxage = _cache_control_seconds(cache_control, _S_MAXAGE_RE)
        stale_if_error = _cache_control_seconds(cache_control, _STALE_IF_ERROR_RE)
        previous = fallback or self._cache.get(url)
        entry = {
            "data": data,
            "at": completed_at,
            "s_maxage": max(
                min_s_maxage,
                (
                    s_maxage
                    if s_maxage is not None
                    else (previous or {}).get("s_maxage", default_s_maxage)
                ),
            ),
            "stale_if_error": (
                stale_if_error
                if stale_if_error is not None
                else (previous or {}).get(
                    "stale_if_error", DEFAULT_STALE_IF_ERROR_SECONDS
                )
            ),
            "etag": response.headers.get("etag") or None,
        }
        self._cache[url] = entry
        self._evict_cache()
        return entry

    def _evict_cache(self) -> None:
        # Entries past their stale-if-error window can never be served again.
        now = time.monotonic()
        for url in [
            u for u, e in self._cache.items() if not self._can_use_stale(e, now)
        ]:
            self._cache.pop(url, None)
        # The two reset responses also enforce a minimum read interval. Keep
        # them until that interval ends; ordinary searches cannot evict them
        # and force an early re-read. They count toward the same cache bound.
        evictable = sorted(
            (
                url
                for url, entry in self._cache.items()
                if now - entry["at"] >= self._freshness_floor(url)
            ),
            key=lambda url: self._cache[url]["at"],
        )
        for url in evictable[: max(0, len(self._cache) - MAX_CACHE_ENTRIES)]:
            self._cache.pop(url, None)

    def _stale_result(
        self,
        url: str,
        cached: dict[str, Any] | None,
        now: float,
        reason: str,
    ) -> dict[str, Any] | None:
        if cached and self._can_use_stale(cached, now):
            self._logger.warning(
                "AI HOT using bounded stale cache for %s after %s.",
                url,
                reason,
            )
            return cached["data"]
        return None

    async def _get(self, path: str, *, params: dict[str, Any] | None = None) -> dict:
        """GET ``path`` with throttling, revalidation, retries and single-flight."""

        if self._closed:
            raise AihotError("AI HOT client is closed")
        request = self._http.build_request("GET", path, params=params)
        url = str(request.url)
        now = time.monotonic()
        cached = self._cache.get(url)
        if cached and self._can_use_cache(cached, now):
            return cached["data"]

        running = self._inflight.get(url)
        if running is not None:
            return await asyncio.shield(running)

        task = asyncio.create_task(self._fetch(url, path, cached))
        self._inflight[url] = task

        def _remove_done(done: asyncio.Task[dict[str, Any]]) -> None:
            if self._inflight.get(url) is done:
                self._inflight.pop(url, None)

        task.add_done_callback(_remove_done)
        try:
            return await asyncio.shield(task)
        finally:
            if task.done() and self._inflight.get(url) is task:
                self._inflight.pop(url, None)

    async def _fetch(
        self,
        url: str,
        path: str,
        cached: dict[str, Any] | None,
    ) -> dict[str, Any]:
        retry_429 = 0
        retry_5xx = 0
        headers: dict[str, str] = {}
        # Revalidate only with the entry a 304 would refer to.
        etag = (cached or self._cache.get(url) or {}).get("etag")
        if etag:
            headers["If-None-Match"] = etag

        waited_until = 0.0
        while True:
            if self._backoff_until > waited_until and self.backoff_remaining():
                stale = self._stale_result(
                    url, cached, time.monotonic(), "shared backoff"
                )
                if stale is not None:
                    return stale
                raise AihotAPIError(self._backoff_status, "backoff")
            try:
                response = await self._http.get(url, headers=headers)
            except httpx.HTTPError as exc:
                retry_5xx += 1
                if retry_5xx > MAX_5XX_RETRIES:
                    stale = self._stale_result(
                        url,
                        cached or self._cache.get(url),
                        time.monotonic(),
                        "network error",
                    )
                    if stale is not None:
                        return stale
                    raise AihotError(
                        f"Network error while requesting {url}: {exc}"
                    ) from exc
                delay = min(2**retry_5xx, 30)
                self._logger.warning(
                    "AI HOT network error for %s, retrying in %.1fs: %s",
                    url,
                    delay,
                    exc,
                )
                await self._sleep(delay)
                continue

            if response.status_code == httpx.codes.OK:
                try:
                    data = response.json()
                except (TypeError, ValueError) as exc:
                    raise AihotDataError(
                        f"AI HOT returned invalid JSON for {url}"
                    ) from exc
                if not isinstance(data, dict):
                    raise AihotDataError(
                        f"AI HOT returned a non-object JSON payload for {url}"
                    )
                # Record completion only after the body has been parsed and is
                # known to be usable; request start time must not extend TTL.
                self._remember(
                    url,
                    data,
                    response,
                    time.monotonic(),
                    fallback=cached,
                    default_s_maxage=self._default_freshness(path),
                    min_s_maxage=self._freshness_floor(path),
                )
                return data

            if response.status_code == httpx.codes.NOT_MODIFIED:
                current = cached or self._cache.get(url)
                if current:
                    cache_control = response.headers.get("cache-control")
                    s_maxage = _cache_control_seconds(cache_control, _S_MAXAGE_RE)
                    stale_if_error = _cache_control_seconds(
                        cache_control, _STALE_IF_ERROR_RE
                    )
                    if s_maxage is not None:
                        current["s_maxage"] = max(s_maxage, self._freshness_floor(path))
                    if stale_if_error is not None:
                        current["stale_if_error"] = stale_if_error
                    etag = response.headers.get("etag")
                    if etag:
                        current["etag"] = etag
                    current["at"] = time.monotonic()
                    return current["data"]
                raise AihotNotModified(
                    f"Server returned 304 for {url} but no cached copy is available."
                )

            if response.status_code == httpx.codes.TOO_MANY_REQUESTS:
                delay = _parse_retry_after(response)
                waited_until = self._note_backoff(delay, response.status_code)
                retry_429 += 1
                if retry_429 > MAX_429_RETRIES:
                    stale = self._stale_result(
                        url,
                        cached or self._cache.get(url),
                        time.monotonic(),
                        "429 retries",
                    )
                    if stale is not None:
                        return stale
                    raise AihotAPIError.from_response(response)
                self._logger.warning("AI HOT 429 for %s, retrying in %.1fs", url, delay)
                await self._sleep(delay)
                continue

            if response.status_code in HOURLY_LIMIT_STATUSES:
                self._note_backoff(3600, response.status_code)
                self._logger.warning(
                    "AI HOT %s hourly IP limit hit for %s; skipping retries.",
                    response.status_code,
                    url,
                )
                stale = self._stale_result(
                    url,
                    cached or self._cache.get(url),
                    time.monotonic(),
                    f"{response.status_code} hourly limit",
                )
                if stale is not None:
                    return stale
                raise AihotAPIError.from_response(response)

            if 500 <= response.status_code < 600:
                retry_5xx += 1
                delay = min(2**retry_5xx, 30)
                if response.status_code == httpx.codes.SERVICE_UNAVAILABLE:
                    delay = _parse_retry_after(response, default=delay)
                    waited_until = self._note_backoff(delay, response.status_code)
                if retry_5xx > MAX_5XX_RETRIES:
                    stale = self._stale_result(
                        url,
                        cached or self._cache.get(url),
                        time.monotonic(),
                        f"{response.status_code} retries",
                    )
                    if stale is not None:
                        return stale
                    raise AihotAPIError.from_response(response)
                self._logger.warning(
                    "AI HOT %s for %s, retrying in %.1fs",
                    response.status_code,
                    url,
                    delay,
                )
                await self._sleep(delay)
                continue

            raise AihotAPIError.from_response(response)

    # ------------------------------------------------------------------ items

    async def get_items(
        self,
        *,
        mode: str = "selected",
        window: str = "7d",
        by: str = "timeline",
        category: str | None = None,
        q: str | None = None,
        limit: int = 50,
        cursor: str | None = None,
    ) -> dict:
        """List recent items (selected set or the last-7-day public pool)."""

        if mode not in VALID_MODES:
            raise ValueError(f"mode 仅支持：{', '.join(VALID_MODES)}")
        if window not in VALID_WINDOWS:
            raise ValueError(f"window 仅支持：{', '.join(VALID_WINDOWS)}")
        if by not in VALID_BY:
            raise ValueError(f"by 仅支持：{', '.join(VALID_BY)}")
        if category is not None and category not in VALID_CATEGORIES:
            raise ValueError(f"分类仅支持：{', '.join(VALID_CATEGORIES)}")
        if q is not None and not (2 <= len(q.strip()) <= 200):
            raise ValueError("关键词需为 2–200 个字符")
        if not 1 <= limit <= 100:
            raise ValueError("数量需在 1–100 之间")

        params: dict[str, Any] = {
            "mode": mode,
            "window": window,
            "by": by,
            "limit": limit,
        }
        if category:
            params["category"] = category
        if q:
            params["q"] = q.strip()
        if cursor:
            params["cursor"] = cursor
        return await self._get("/api/v1/items", params=params)

    # ------------------------------------------------------- selected stream

    async def get_selected_snapshot(
        self,
        *,
        fields: str = "default",
        limit: int = 1,
        page: str | None = None,
    ) -> dict:
        """Fetch a page of the current selected-item snapshot and sync cursor."""

        if fields not in ("default", "minimal"):
            raise ValueError("fields 仅支持：default, minimal")
        if not 1 <= limit <= 1000:
            raise ValueError("数量需在 1–1000 之间")
        params: dict[str, Any] = {"fields": fields, "limit": limit}
        if page:
            params["page"] = page
        return _validate_selected_snapshot(
            await self._get("/api/v1/selected/snapshot", params=params)
        )

    async def get_selected_changes(self, cursor: str, *, limit: int = 100) -> dict:
        """Fetch atomic selected-item changes since ``cursor``."""

        cleaned = str(cursor or "").strip()
        if not cleaned:
            raise ValueError("请提供同步游标")
        if not 1 <= limit <= 100:
            raise ValueError("数量需在 1–100 之间")
        return _validate_selected_changes(
            await self._get(
                "/api/v1/selected/changes",
                params={"cursor": cleaned, "limit": limit},
            )
        )

    # ------------------------------------------------------------ hot topics

    async def get_hot_topics(self) -> dict:
        """Current multi-source Top 10 hot-topic board."""

        return await self._get("/api/v1/hot-topics")

    async def get_codex_resets(self) -> dict:
        """Fetch the complete reset calendar snapshot without query parameters.

        Upstream allows one read per client every 10 minutes; the client cache
        enforces that floor.  Use :meth:`get_recent_codex_resets` for polling.
        """

        return _validate_reset_snapshot(await self._get("/api/v1/codex-resets"))

    async def get_recent_codex_resets(self) -> dict:
        """Fetch the polling window: events updated in the last 7 Beijing days.

        Events outside ``historyFrom`` are omitted, so absence from this
        response does not mean an event was withdrawn.
        """

        return _validate_reset_snapshot(await self._get("/api/v1/codex-resets/recent"))

    async def get_resets(self, provider: str = "codex") -> dict:
        """Fetch the complete reset calendar snapshot for a provider."""

        key = normalize_reset_provider(provider)
        if key == "codex":
            return await self.get_codex_resets()
        return _validate_reset_snapshot(await self._get(RESET_PROVIDERS[key]["path"]))

    async def get_recent_resets(self, provider: str = "codex") -> dict:
        """Fetch the polling reset window for a provider."""

        key = normalize_reset_provider(provider)
        if key == "codex":
            return await self.get_recent_codex_resets()
        return _validate_reset_snapshot(
            await self._get(RESET_PROVIDERS[key]["recent_path"])
        )

    # ----------------------------------------------------------------- stories

    async def get_story(self, public_id: str) -> dict:
        """Event detail: reporting timeline + AI summary + related events."""

        public_id = (public_id or "").strip()
        if not public_id:
            raise ValueError("请提供事件 ID")
        if len(public_id) > MAX_PUBLIC_ID_CHARS:
            raise ValueError(f"事件 ID 最多 {MAX_PUBLIC_ID_CHARS} 个字符")
        if public_id in (".", ".."):
            raise ValueError("事件 ID 无效")
        # Encode as one opaque path segment so user input cannot add path
        # segments, dot segments or query parameters to the request.
        return await self._get(f"/api/v1/stories/{quote(public_id, safe='')}")

    # ----------------------------------------------------------------- dailies

    async def get_dailies(self, limit: int = 30) -> dict:
        """Date index of past daily reports, newest first."""

        if not 1 <= limit <= 180:
            raise ValueError("数量需在 1–180 之间")
        return await self._get("/api/v1/dailies", params={"limit": limit})

    async def get_latest_daily(self) -> dict:
        """Most recent daily report."""

        return await self._get("/api/v1/dailies/latest")

    async def get_daily(self, day: str) -> dict:
        """Fetch a daily report by ISO date."""

        if not _DATE_RE.fullmatch(day):
            raise ValueError("日期格式应为 YYYY-MM-DD")
        try:
            datetime.fromisoformat(day).date()
        except ValueError as exc:
            raise ValueError("日期无效，请使用 YYYY-MM-DD") from exc
        return await self._get(f"/api/v1/dailies/{day}")

    # ------------------------------------------------------ weeklies/monthlies

    async def get_weeklies(self, limit: int = 12) -> dict:
        """Index of weekly reports, newest first."""

        if not 1 <= limit <= 60:
            raise ValueError("数量需在 1–60 之间")
        return await self._get("/api/v1/weeklies", params={"limit": limit})

    async def get_latest_weekly(self) -> dict:
        """Most recent weekly report."""

        return await self._get("/api/v1/weeklies/latest")

    async def get_weekly(self, week: str) -> dict:
        """Fetch a weekly report by ISO week, e.g. ``2026-W39``."""

        week = week.strip().upper()
        if not _WEEK_RE.fullmatch(week):
            raise ValueError("周格式应为 YYYY-Www，例如 2026-W39")
        return await self._get(f"/api/v1/weeklies/{week}")

    async def get_monthlies(self, limit: int = 12) -> dict:
        """Index of monthly reports, newest first."""

        if not 1 <= limit <= 60:
            raise ValueError("数量需在 1–60 之间")
        return await self._get("/api/v1/monthlies", params={"limit": limit})

    async def get_latest_monthly(self) -> dict:
        """Most recent monthly report."""

        return await self._get("/api/v1/monthlies/latest")

    async def get_monthly(self, month: str) -> dict:
        """Fetch a monthly report, e.g. ``2026-09``."""

        month = month.strip()
        if not _MONTH_RE.fullmatch(month):
            raise ValueError("月份格式应为 YYYY-MM，例如 2026-09")
        return await self._get(f"/api/v1/monthlies/{month}")
