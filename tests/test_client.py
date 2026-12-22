from __future__ import annotations

import asyncio
import unittest
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

import httpx

import client


class AihotClientBehaviorTests(unittest.IsolatedAsyncioTestCase):
    async def test_reset_snapshot_uses_no_query_and_revalidates_etag(self) -> None:
        payload = {"schemaVersion": 1, "events": []}

        def handler(request):
            self.calls += 1
            self.assertEqual(request.url.path, "/api/v1/codex-resets")
            self.assertFalse(request.url.query)
            if self.calls == 1:
                return httpx.Response(
                    200,
                    json=payload,
                    headers={"etag": '"reset-v1"', "cache-control": "s-maxage=0"},
                )
            self.assertEqual(request.headers["if-none-match"], '"reset-v1"')
            return httpx.Response(304, headers={"cache-control": "s-maxage=300"})

        api = await self._client(handler)
        try:
            self.assertEqual(await api.get_codex_resets(), payload)
            # s-maxage=0 cannot shorten the published 10-minute read limit.
            self.assertEqual(await api.get_codex_resets(), payload)
            self.assertEqual(self.calls, 1)
            self._age_cache(api, 601)
            self.assertEqual(await api.get_codex_resets(), payload)
            await api.get_codex_resets()
            self.assertEqual(self.calls, 2)
            self.assertEqual(api._default_freshness("/api/v1/codex-resets"), 600)
        finally:
            await api.close()

    async def test_recent_reset_window_is_validated_and_rate_limited(self) -> None:
        payload = {
            "schemaVersion": 1,
            "historyFrom": "2026-10-19T00:00:00+08:00",
            "events": [
                {
                    "id": "one",
                    "type": "direct_reset",
                    "status": "announced",
                    "estimate": None,
                    "posts": [],
                }
            ],
        }

        def handler(request):
            self.calls += 1
            self.assertEqual(request.url.path, "/api/v1/codex-resets/recent")
            return httpx.Response(
                200, json=payload, headers={"cache-control": "s-maxage=60"}
            )

        api = await self._client(handler)
        try:
            self.assertEqual(await api.get_recent_codex_resets(), payload)
            self._age_cache(api, 120)
            await api.get_recent_codex_resets()
            self.assertEqual(self.calls, 1)
            self._age_cache(api, 600)
            await api.get_recent_codex_resets()
            self.assertEqual(self.calls, 2)
        finally:
            await api.close()

    async def test_cache_drops_unservable_entries_and_stays_bounded(self) -> None:
        def handler(request):
            return httpx.Response(
                200,
                json={"items": []},
                headers={"cache-control": "s-maxage=60, stale-if-error=60"},
            )

        api = await self._client(handler)
        try:
            await api.get_items(q="first")
            self._age_cache(api, 121)
            await api.get_items(q="second")
            self.assertEqual(len(api._cache), 1)
            for i in range(client.MAX_CACHE_ENTRIES + 5):
                await api.get_items(q=f"query-{i}")
            self.assertEqual(len(api._cache), client.MAX_CACHE_ENTRIES)
        finally:
            await api.close()

    async def test_shorter_replies_reuse_only_matching_fresh_first_pages(self):
        def handler(request):
            self.calls += 1
            params = request.url.params
            return httpx.Response(
                200,
                json={
                    "items": list(range(int(params["limit"]))),
                    "page": {"nextCursor": params["limit"]},
                },
            )

        api = await self._client(handler)
        self.addAsyncCleanup(api.close)
        await api.get_items(limit=10)
        self.assertEqual(
            await api.get_items(limit=3, items_only=True), {"items": [0, 1, 2]}
        )
        self.assertEqual(self.calls, 1)
        page = await api.get_items(limit=3)
        self.assertEqual(page["page"]["nextCursor"], "3")
        await api.get_items(limit=3, by="published", items_only=True)
        self._age_cache(api, 61)
        await api.get_items(limit=1, items_only=True)
        self.assertEqual(self.calls, 4)

    async def test_search_pressure_cannot_evict_reset_read_limits(self):
        paths = []

        def handler(request):
            paths.append(request.url.path)
            return httpx.Response(
                200, json={"schemaVersion": 1, "events": [], "items": []}
            )

        api = await self._client(handler)
        try:
            await api.get_codex_resets()
            await api.get_recent_codex_resets()
            self._age_cache(api, 128)
            for i in range(client.MAX_CACHE_ENTRIES + 5):
                await api.get_items(q=f"query-{i}")
            await api.get_codex_resets()
            await api.get_recent_codex_resets()
            self.assertEqual(paths.count("/api/v1/codex-resets"), 1)
            self.assertEqual(paths.count("/api/v1/codex-resets/recent"), 1)
            self.assertEqual(len(api._cache), client.MAX_CACHE_ENTRIES)
            self._age_cache(api, 601)
            await api.get_items(q="after-window")
            await api.get_codex_resets()
            self.assertEqual(paths.count("/api/v1/codex-resets"), 2)
            self.assertLessEqual(len(api._cache), client.MAX_CACHE_ENTRIES)
        finally:
            await api.close()

    async def test_weekly_and_monthly_paths_are_validated(self) -> None:
        paths = []

        def handler(request: httpx.Request) -> httpx.Response:
            paths.append(str(request.url).removeprefix(client.BASE_URL))
            return httpx.Response(200, json={"report": {}}, request=request)

        api = await self._client(handler)
        try:
            await api.get_latest_weekly()
            await api.get_weekly("2026-w39")
            await api.get_weeklies(limit=5)
            await api.get_latest_monthly()
            await api.get_monthly("2026-09")
            await api.get_monthlies(limit=60)
            for call in (
                lambda: api.get_weekly("2026-39"),
                lambda: api.get_weekly("2026-W54"),
                lambda: api.get_monthly("2026-13"),
                lambda: api.get_monthly("2026-9"),
                lambda: api.get_weeklies(limit=61),
                lambda: api.get_monthlies(limit=0),
            ):
                with self.assertRaises(ValueError):
                    await call()
        finally:
            await api.close()
        self.assertEqual(
            paths,
            [
                "/api/v1/weeklies/latest",
                "/api/v1/weeklies/2026-W39",
                "/api/v1/weeklies?limit=5",
                "/api/v1/monthlies/latest",
                "/api/v1/monthlies/2026-09",
                "/api/v1/monthlies?limit=60",
            ],
        )

    def test_story_id_is_the_last_segment_of_a_story_link(self) -> None:
        self.assertEqual(
            client.story_id_from_link("https://aihot.news/stories/abc123/"), "abc123"
        )
        self.assertEqual(
            client.story_id_from_link("https://aihot.news/s/a%20b?ref=hot#top"), "a b"
        )

    async def test_default_http_client_identifies_the_plugin(self) -> None:
        api = client.AihotClient()
        try:
            agent = api._http.headers["user-agent"]
            self.assertTrue(agent.startswith("astrbot_plugin_aihot (+https://github"))
            self.assertEqual(api._http.headers.get("accept-encoding"), "gzip")
        finally:
            await api.close()

    @staticmethod
    def _age_cache(api: client.AihotClient, seconds: float) -> None:
        for entry in api._cache.values():
            entry["at"] -= seconds

    async def test_reset_snapshot_rejects_invalid_data_before_deduplication(
        self,
    ) -> None:
        valid_event = {
            "id": "one",
            "type": "direct_reset",
            "status": "announced",
            "posts": [],
        }
        for payload in (
            {},
            {"schemaVersion": 2, "events": []},
            {"schemaVersion": 1, "events": [None]},
            {"schemaVersion": 1, "events": [valid_event, valid_event]},
            {"schemaVersion": 1, "events": [{**valid_event, "schedule": "invalid"}]},
            {"schemaVersion": 1, "events": [{**valid_event, "presentation": []}]},
            {"schemaVersion": 1, "events": [{**valid_event, "estimate": "invalid"}]},
            {"schemaVersion": 1, "events": [{**valid_event, "posts": [None]}]},
        ):
            with self.subTest(payload=payload):
                api = await self._client(
                    lambda request, payload=payload: httpx.Response(200, json=payload)
                )
                try:
                    with self.assertRaises(client.AihotError):
                        await api.get_codex_resets()
                finally:
                    await api.close()

    async def asyncSetUp(self) -> None:
        self.calls = 0
        self.sleeps: list[float] = []

    async def _client(self, handler) -> client.AihotClient:
        async def record_sleep(delay: float) -> None:
            self.sleeps.append(delay)

        api = client.AihotClient(
            http=httpx.AsyncClient(
                base_url=client.BASE_URL,
                transport=httpx.MockTransport(handler),
            ),
            sleep=record_sleep,
        )
        return api

    async def test_cache_control_s_maxage_controls_revalidation(self) -> None:
        async def handler(request: httpx.Request) -> httpx.Response:
            self.calls += 1
            return httpx.Response(
                200,
                json={"items": []},
                headers={"cache-control": "public, s-maxage=3600"},
                request=request,
            )

        api = await self._client(handler)
        try:
            first = await api.get_hot_topics()
            second = await api.get_hot_topics()
        finally:
            await api.close()
        self.assertEqual(first, second)
        self.assertEqual(self.calls, 1)

    async def test_endpoint_default_throttle_is_used_without_cache_control(
        self,
    ) -> None:
        async def handler(request: httpx.Request) -> httpx.Response:
            self.calls += 1
            return httpx.Response(200, json={"items": []}, request=request)

        api = await self._client(handler)
        try:
            await api.get_hot_topics()
            await api.get_hot_topics()
        finally:
            await api.close()
        self.assertEqual(self.calls, 1)

    async def test_single_flight_deduplicates_same_url(self) -> None:
        started = asyncio.Event()
        release = asyncio.Event()

        async def handler(request: httpx.Request) -> httpx.Response:
            self.calls += 1
            started.set()
            await release.wait()
            return httpx.Response(200, json={"items": []}, request=request)

        api = await self._client(handler)
        try:
            first = asyncio.create_task(api.get_hot_topics())
            await started.wait()
            second = asyncio.create_task(api.get_hot_topics())
            await asyncio.sleep(0)
            release.set()
            self.assertEqual(await asyncio.gather(first, second), [{"items": []}] * 2)
        finally:
            await api.close()
        self.assertEqual(self.calls, 1)

    async def test_304_reuses_cached_object_and_conditional_etag(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            self.calls += 1
            if self.calls == 1:
                return httpx.Response(
                    200,
                    json={"items": [{"id": "same"}]},
                    headers={"etag": '"v1"', "cache-control": "s-maxage=0"},
                    request=request,
                )
            self.assertEqual(request.headers.get("if-none-match"), '"v1"')
            return httpx.Response(
                304,
                headers={"etag": '"v1"', "cache-control": "s-maxage=300"},
                request=request,
            )

        api = await self._client(handler)
        try:
            first = await api.get_hot_topics()
            second = await api.get_hot_topics()
        finally:
            await api.close()
        self.assertEqual(first, second)
        self.assertEqual(self.calls, 2)

    async def test_cancelled_first_waiter_keeps_single_flight_for_second(self) -> None:
        started = asyncio.Event()
        release = asyncio.Event()

        async def handler(request: httpx.Request) -> httpx.Response:
            self.calls += 1
            started.set()
            await release.wait()
            return httpx.Response(200, json={"items": []}, request=request)

        api = await self._client(handler)
        try:
            first = asyncio.create_task(api.get_hot_topics())
            await started.wait()
            second = asyncio.create_task(api.get_hot_topics())
            first.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await first
            release.set()
            self.assertEqual(await second, {"items": []})
        finally:
            await api.close()
        self.assertEqual(self.calls, 1)

    async def test_retry_after_integer_is_honored_for_429(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            self.calls += 1
            if self.calls == 1:
                return httpx.Response(
                    429,
                    json={"code": "busy"},
                    headers={"retry-after": "120"},
                    request=request,
                )
            return httpx.Response(200, json={"items": []}, request=request)

        api = await self._client(handler)
        try:
            result = await api.get_hot_topics()
        finally:
            await api.close()
        self.assertEqual(result, {"items": []})
        self.assertEqual(self.sleeps, [120.0])

    async def test_retry_after_is_exposed_as_backoff_remaining(self) -> None:
        def handler(request):
            self.calls += 1
            if self.calls == 1:
                return httpx.Response(429, headers={"retry-after": "120"})
            return httpx.Response(200, json={"items": []})

        api = await self._client(handler)
        try:
            self.assertEqual(api.backoff_remaining(), 0.0)
            await api.get_hot_topics()
            self.assertGreater(api.backoff_remaining(), 100)
        finally:
            await api.close()

    async def test_distinct_rate_limited_requests_do_not_retry_in_parallel(self):
        seen = set()
        retrying = False

        async def handler(request):
            nonlocal retrying
            if request.url not in seen:
                seen.add(request.url)
                await asyncio.sleep(0)
                return httpx.Response(429, headers={"Retry-After": "0"})
            self.assertFalse(retrying)
            retrying = True
            await asyncio.sleep(0)
            retrying = False
            return httpx.Response(200, json={"items": []})

        api = await self._client(handler)
        self.addAsyncCleanup(api.close)
        await asyncio.gather(api.get_hot_topics(), api.get_items())

    async def test_retry_after_http_date_is_honored_for_503(self) -> None:
        retry_at = datetime.now(UTC) + timedelta(seconds=20)

        def handler(request: httpx.Request) -> httpx.Response:
            self.calls += 1
            if self.calls == 1:
                return httpx.Response(
                    503,
                    json={"code": "unavailable"},
                    headers={"retry-after": format_datetime(retry_at, usegmt=True)},
                    request=request,
                )
            return httpx.Response(200, json={"items": []}, request=request)

        api = await self._client(handler)
        try:
            result = await api.get_hot_topics()
        finally:
            await api.close()
        self.assertEqual(result, {"items": []})
        self.assertTrue(0 <= self.sleeps[0] <= 21)

    async def test_stale_if_error_is_bounded_after_retry_exhaustion(self) -> None:
        async def handler(request: httpx.Request) -> httpx.Response:
            self.calls += 1
            if self.calls == 1:
                return httpx.Response(
                    200,
                    json={"items": [{"id": "cached"}]},
                    headers={"cache-control": "s-maxage=0, stale-if-error=30"},
                    request=request,
                )
            raise httpx.ConnectError("offline", request=request)

        api = await self._client(handler)
        try:
            await api.get_hot_topics()
            result = await api.get_hot_topics()
        finally:
            await api.close()
        self.assertEqual(result, {"items": [{"id": "cached"}]})
        self.assertEqual(self.calls, client.MAX_5XX_RETRIES + 2)

    async def test_stale_cache_expiry_raises_after_retry_exhaustion(self) -> None:
        async def handler(request: httpx.Request) -> httpx.Response:
            self.calls += 1
            if self.calls == 1:
                return httpx.Response(
                    200,
                    json={"items": [{"id": "expired"}]},
                    headers={"cache-control": "s-maxage=0, stale-if-error=0"},
                    request=request,
                )
            raise httpx.ConnectError("offline", request=request)

        api = await self._client(handler)
        try:
            await api.get_hot_topics()
            with self.assertRaises(client.AihotError):
                await api.get_hot_topics()
        finally:
            await api.close()

    async def test_cache_ttl_starts_after_response_completion(self) -> None:
        async def handler(request: httpx.Request) -> httpx.Response:
            self.calls += 1
            await asyncio.sleep(1.1)
            return httpx.Response(
                200,
                json={"items": []},
                headers={"cache-control": "s-maxage=1"},
                request=request,
            )

        api = await self._client(handler)
        try:
            await api.get_hot_topics()
            await api.get_hot_topics()
        finally:
            await api.close()
        self.assertEqual(self.calls, 1)

    async def test_success_payload_must_be_a_json_object(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=["not", "an", "object"], request=request)

        api = await self._client(handler)
        try:
            with self.assertRaises(client.AihotError):
                await api.get_hot_topics()
        finally:
            await api.close()

    async def test_story_id_is_one_encoded_path_segment(self) -> None:
        paths = []

        def handler(request: httpx.Request) -> httpx.Response:
            paths.append(request.url.raw_path.decode())
            return httpx.Response(200, json={"story": {}}, request=request)

        api = await self._client(handler)
        try:
            await api.get_story("  abc123  ")
            await api.get_story("../../../agent")
            await api.get_story("x?limit=100")
            for invalid in ("", "   ", ".", "..", "a" * 129):
                with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                    await api.get_story(invalid)
        finally:
            await api.close()
        self.assertEqual(
            paths,
            [
                "/api/v1/stories/abc123",
                "/api/v1/stories/..%2F..%2F..%2Fagent",
                "/api/v1/stories/x%3Flimit%3D100",
            ],
        )

    async def test_hourly_limit_566_567_skips_retries_and_uses_stale_cache(
        self,
    ) -> None:
        for status in (566, 567):
            with self.subTest(status=status):
                self.calls = 0
                self.sleeps.clear()

                def handler(request: httpx.Request, status=status) -> httpx.Response:
                    self.calls += 1
                    if self.calls == 1:
                        return httpx.Response(
                            200,
                            json={"items": [{"id": "cached"}]},
                            headers={"cache-control": "s-maxage=0, stale-if-error=60"},
                            request=request,
                        )
                    return httpx.Response(
                        status, json={"code": "hourly_limit"}, request=request
                    )

                api = await self._client(handler)
                try:
                    await api.get_hot_topics()
                    self._age_cache(api, 1)
                    self.assertEqual(
                        await api.get_hot_topics(), {"items": [{"id": "cached"}]}
                    )
                finally:
                    await api.close()
                self.assertEqual(self.calls, 2)
                self.assertEqual(self.sleeps, [])

        self.calls = 0
        self.sleeps.clear()
        api = await self._client(
            lambda request: (
                setattr(self, "calls", self.calls + 1),
                httpx.Response(566, json={"code": "hourly_limit"}, request=request),
            )[1]
        )
        try:
            with self.assertRaises(client.AihotAPIError) as ctx:
                await api.get_hot_topics()
            self.assertEqual(ctx.exception.status, 566)
            self.assertGreater(api.backoff_remaining(), 3590)
            with self.assertRaises(client.AihotAPIError):
                await api.get_latest_daily()
        finally:
            await api.close()
        self.assertEqual(self.calls, 1)
        self.assertEqual(self.sleeps, [])

    async def test_latest_reset_distinguishes_recent_edits_from_recent_events(self):
        paths = []

        def handler(request):
            path = request.url.path
            paths.append(path)
            date = "2026-12-19"
            if "claude" in path:
                date = "2026-10-01" if path.endswith("/recent") else "2026-12-01"
            event = {
                "id": "reset",
                "type": "direct_reset",
                "status": "confirmed",
                "posts": [],
                "occurredOn": date,
            }
            return httpx.Response(
                200,
                json={
                    "schemaVersion": 1,
                    "historyFrom": "2026-12-15T00:00:00+08:00",
                    "events": [event],
                },
            )

        api = await self._client(handler)
        self.addAsyncCleanup(api.close)
        await api.get_recent_resets("minimax")
        await api.get_latest_resets("minimax")
        result = await api.get_latest_resets("claude")
        self.assertEqual(result["events"][0]["occurredOn"], "2026-12-01")
        self._age_cache(api, 601)
        await api.get_latest_resets("claude")
        self.assertEqual(
            paths,
            [
                "/api/v1/minimax-resets/recent",
                "/api/v1/claude-resets/recent",
                "/api/v1/claude-resets",
                "/api/v1/claude-resets",
            ],
        )

    async def test_multi_provider_resets_route_validate_and_enforce_freshness(
        self,
    ) -> None:
        paths: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            paths.append(request.url.path)
            return httpx.Response(
                200,
                json={"schemaVersion": 1, "events": []},
                headers={"cache-control": "s-maxage=0"},
                request=request,
            )

        api = await self._client(handler)
        try:
            for alias, expected_path, expected_recent in (
                ("codex", "/api/v1/codex-resets", "/api/v1/codex-resets/recent"),
                ("claude", "/api/v1/claude-resets", "/api/v1/claude-resets/recent"),
                (
                    "ag",
                    "/api/v1/antigravity-resets",
                    "/api/v1/antigravity-resets/recent",
                ),
                (
                    "grok-bot",
                    "/api/v1/grok-bot-resets",
                    "/api/v1/grok-bot-resets/recent",
                ),
                ("minimax", "/api/v1/minimax-resets", "/api/v1/minimax-resets/recent"),
            ):
                await api.get_resets(alias)
                await api.get_resets(alias)
                await api.get_recent_resets(alias)
                await api.get_recent_resets(alias)
                self.assertIn(expected_path, paths)
                self.assertIn(expected_recent, paths)
            self.assertEqual(len(paths), 10)
            with self.assertRaises(ValueError):
                await api.get_resets("unknown")
        finally:
            await api.close()

    async def test_selected_snapshot_and_changes_validate_payloads(self) -> None:
        paths: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            paths.append(str(request.url).removeprefix(client.BASE_URL))
            if request.url.path.endswith("/snapshot"):
                return httpx.Response(
                    200,
                    json={"schemaVersion": 1, "cursor": "cur-1", "items": []},
                    request=request,
                )
            return httpx.Response(
                200,
                json={
                    "schemaVersion": 1,
                    "cursor": "cur-2",
                    "hasMore": False,
                    "changes": [],
                },
                request=request,
            )

        api = await self._client(handler)
        try:
            snap = await api.get_selected_snapshot(fields="minimal", limit=10)
            self.assertEqual(snap["cursor"], "cur-1")
            changes = await api.get_selected_changes("cur-1", limit=50)
            self.assertEqual(changes["cursor"], "cur-2")
            for call in (
                lambda: api.get_selected_snapshot(fields="bad"),
                lambda: api.get_selected_snapshot(limit=1001),
                lambda: api.get_selected_changes("  "),
                lambda: api.get_selected_changes("cur", limit=101),
            ):
                with self.assertRaises(ValueError):
                    await call()
        finally:
            await api.close()
        self.assertEqual(
            paths,
            [
                "/api/v1/selected/snapshot?fields=minimal&limit=10",
                "/api/v1/selected/changes?cursor=cur-1&limit=50",
            ],
        )

        bad_api = await self._client(
            lambda request: httpx.Response(
                200, json={"schemaVersion": 1, "items": []}, request=request
            )
        )
        try:
            with self.assertRaises(client.AihotDataError):
                await bad_api.get_selected_snapshot()
            with self.assertRaises(client.AihotDataError):
                await bad_api.get_selected_changes("c1")
        finally:
            await bad_api.close()


if __name__ == "__main__":
    unittest.main()
