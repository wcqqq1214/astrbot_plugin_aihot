from __future__ import annotations

import importlib.util
import unittest

ASTRBOT_AVAILABLE = importlib.util.find_spec("astrbot") is not None


@unittest.skipUnless(ASTRBOT_AVAILABLE, "AstrBot is supplied by the host process")
class PluginPushBehaviorTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        from astrbot_plugin_aihot.main import AihotPlugin

        self.AihotPlugin = AihotPlugin

    async def test_webui_enable_without_target_rolls_back(self) -> None:
        class Config(dict):
            saves = 0

            async def save_config_async(self):
                self.saves += 1

        class Context:
            cron_manager = None

        plugin = self.AihotPlugin(Context(), Config(push_enable=True))
        plugin.get_kv_data = lambda key, default=None: _return_none()
        await plugin.initialize()
        self.assertFalse(plugin.config["push_enable"])
        self.assertEqual(plugin.config.saves, 1)

    def _push_plugin(self, cron=None, config=None):
        from types import SimpleNamespace

        plugin = self.AihotPlugin(SimpleNamespace(cron_manager=cron), config or {})
        plugin.kv = {}

        async def put(key, value):
            plugin.kv[key] = value

        async def get(key, default=None):
            return plugin.kv.get(key, default)

        async def delete(key):
            plugin.kv.pop(key, None)

        plugin.put_kv_data, plugin.get_kv_data, plugin.delete_kv_data = put, get, delete
        return plugin

    async def test_push_targets_share_one_job_and_off_is_per_session(self) -> None:
        from astrbot_plugin_aihot.main import PUSH_TARGETS_KV

        cron = _FakeCron()
        plugin = self._push_plugin(cron)
        try:
            self.assertIn("已为本会话开启", await plugin._aihot_push(_Event("a"), "on"))
            self.assertIn("共 2 个", await plugin._aihot_push(_Event("b"), "on"))
            await plugin._aihot_push(_Event("a"), "on")
            self.assertEqual(len(cron.added), 1)
            self.assertEqual(cron.added[0]["timezone"], "Asia/Shanghai")
            self.assertEqual(plugin.kv[PUSH_TARGETS_KV], ["a", "b"])
            self.assertTrue(plugin.config["push_enable"])

            text = await plugin._aihot_push(_Event("a"), "off")
            self.assertIn("仍有 1 个", text)
            self.assertEqual(cron.deleted, [])
            status = await plugin._aihot_push(_Event("b"), "status")
            self.assertIn("共 1 个会话，本会话已订阅", status)
            self.assertIn("未开启", await plugin._aihot_push(_Event("a"), "off"))

            self.assertIn("已关闭", await plugin._aihot_push(_Event("b"), "off"))
            self.assertEqual(cron.deleted, ["job-1"])
            self.assertNotIn(PUSH_TARGETS_KV, plugin.kv)
            self.assertFalse(plugin.config["push_enable"])
            self.assertIn("未开启", await plugin._aihot_push(_Event("b"), "status"))
        finally:
            await plugin._client.close()

    async def test_push_on_without_scheduler_saves_nothing(self) -> None:
        plugin = self._push_plugin(cron=None)
        try:
            self.assertIn("失败", await plugin._aihot_push(_Event("a"), "on"))
            self.assertEqual(plugin.kv, {})
            self.assertEqual(plugin._push_targets, [])
        finally:
            await plugin._client.close()

    async def test_simultaneous_push_subscriptions_create_only_one_job(self):
        import asyncio

        entered, release = asyncio.Event(), asyncio.Event()

        class SlowCron(_FakeCron):
            async def add_basic_job(self, **kwargs):
                job = await super().add_basic_job(**kwargs)
                entered.set()
                await release.wait()
                return job

        cron = SlowCron()
        plugin = self._push_plugin(cron)
        first = asyncio.create_task(plugin._aihot_push(_Event("a"), "on"))
        try:
            await asyncio.wait_for(entered.wait(), 1)
            second = asyncio.create_task(plugin._aihot_push(_Event("b"), "on"))
            await asyncio.sleep(0)
            self.assertFalse(second.done())
            release.set()
            await asyncio.gather(first, second)
            self.assertEqual(len(cron.added), 1)
            self.assertEqual(plugin._push_targets, ["a", "b"])
            await plugin.initialize()
            self.assertEqual(len(cron.added), 1)
            self.assertIn("clear all", await plugin._aihot_push(_Event("a"), "clear"))
            self.assertEqual(plugin._push_targets, ["a", "b"])
            await plugin._aihot_push(_Event("a"), "clear all")
            self.assertEqual(cron.deleted, ["job-1"])
        finally:
            release.set()
            await plugin._client.close()

    async def test_push_on_waits_for_last_unsubscribe_to_finish(self):
        import asyncio

        entered, release = asyncio.Event(), asyncio.Event()

        class SlowCron(_FakeCron):
            async def delete_job(self, job_id):
                entered.set()
                await release.wait()
                await super().delete_job(job_id)

        cron = SlowCron()
        plugin = self._push_plugin(cron)
        try:
            await plugin._aihot_push(_Event("a"), "on")
            off = asyncio.create_task(plugin._aihot_push(_Event("a"), "off"))
            await asyncio.wait_for(entered.wait(), 1)
            on = asyncio.create_task(plugin._aihot_push(_Event("b"), "on"))
            await asyncio.sleep(0)
            self.assertFalse(on.done())
            release.set()
            _, reply = await asyncio.gather(off, on)
            self.assertIn("开启", reply)
            self.assertEqual(plugin._push_targets, ["b"])
            self.assertTrue(plugin.config["push_enable"])
            self.assertEqual(plugin._push_job_id, "job-2")
            self.assertEqual(cron.deleted, ["job-1"])
        finally:
            release.set()
            await plugin.terminate()

    async def test_push_clear_keeps_state_when_job_delete_fails(self) -> None:
        cron = _FakeCron(fail_delete=True)
        plugin = self._push_plugin(cron)
        try:
            await plugin._aihot_push(_Event("a"), "on")
            self.assertIn("失败", await plugin._aihot_push(_Event("a"), "clear all"))
            self.assertTrue(plugin.config.get("push_enable"))
            self.assertEqual(plugin._push_targets, ["a"])
        finally:
            await plugin._client.close()

    async def test_legacy_single_target_is_migrated_and_restored(self) -> None:
        from astrbot_plugin_aihot.main import LEGACY_PUSH_TARGET_KV, PUSH_TARGETS_KV

        class Config(dict):
            async def save_config_async(self):
                return None

        cron = _FakeCron()
        plugin = self._push_plugin(cron, Config(push_enable=True))
        plugin.kv[LEGACY_PUSH_TARGET_KV] = "legacy"
        try:
            await plugin.initialize()
            self.assertEqual(plugin._push_targets, ["legacy"])
            self.assertEqual(plugin.kv, {PUSH_TARGETS_KV: ["legacy"]})
            self.assertEqual(len(cron.added), 1)
            self.assertTrue(plugin.config["push_enable"])
        finally:
            await plugin.terminate()

    async def test_slow_upstream_reply_is_bounded_with_backoff_hint(self) -> None:
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import patch

        from astrbot_plugin_aihot import main

        plugin = self.AihotPlugin(SimpleNamespace(), {})
        event = SimpleNamespace(plain_result=lambda text: text)
        try:
            with patch.object(main, "INTERACTIVE_TIMEOUT_SECONDS", 0.01):
                text = await plugin._run(event, lambda: asyncio.sleep(10), str)
                self.assertIn("响应超时", text)
                plugin._client._note_backoff(42, 429)
                text = await plugin._run(event, lambda: asyncio.sleep(10), str)
            self.assertIn("请约 42 秒后再试", text)
        finally:
            await plugin._client.close()

    async def test_errors_are_reported_in_chinese_without_internal_details(self):
        from types import SimpleNamespace

        from astrbot_plugin_aihot.client import (
            AihotAPIError,
            AihotDataError,
            AihotError,
        )

        plugin = self.AihotPlugin(SimpleNamespace(), {})
        event = SimpleNamespace(plain_result=lambda text: text)

        async def fail(exc):
            raise exc

        try:
            cases = [
                (AihotAPIError(404, "not_found", request_id="r1"), "未找到"),
                (AihotAPIError(429, "rate_limited"), "请求过于频繁"),
                (AihotAPIError(566, "hourly_limit"), "每小时访问频次限制"),
                (AihotAPIError(567, "hourly_limit"), "每小时访问频次限制"),
                (AihotAPIError(503, "unavailable"), "暂时不可用"),
                (AihotAPIError(400, "invalid_query"), "invalid_query"),
                (AihotDataError("bad JSON for https://x"), "数据格式异常"),
                (AihotError("Network error while requesting https://x"), "无法访问"),
            ]
            for exc, expected in cases:
                with self.subTest(exc=exc):
                    text = await plugin._run(event, lambda exc=exc: fail(exc), str)
                    self.assertIn(expected, text)
                    self.assertNotIn("https://", text)
            self.assertIn(
                "requestId：r1",
                await plugin._run(event, lambda: fail(cases[0][0]), str),
            )
            text = await plugin._aihot_items(event, 0)
            self.assertIn("数量需在 1–100 之间", text)

            async def payload():
                return {"items": "oops"}

            def broken(data):
                raise KeyError("boom")

            self.assertIn("数据格式异常", await plugin._run(event, payload, broken))
            self.assertIn(
                "无法访问", await plugin._run(event, lambda: fail(RuntimeError()), str)
            )
        finally:
            await plugin._client.close()

    async def test_push_waits_for_todays_daily_and_checks_delivery(self) -> None:
        from datetime import datetime
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        from zoneinfo import ZoneInfo

        today = datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
        sent = []

        class Context:
            async def send_message(self, target, chain):
                sent.append((target, chain.get_plain_text()))
                return False

        plugin = self.AihotPlugin(Context(), {"push_include_hot": False})
        sleeps = []

        async def sleep(seconds):
            sleeps.append(seconds)

        plugin._sleep = sleep
        index_dates = iter(["2000-01-01", "2000-01-01", today])
        plugin._client = SimpleNamespace(
            get_dailies=AsyncMock(
                side_effect=lambda limit: {"items": [{"date": next(index_dates)}]}
            ),
            get_daily=AsyncMock(return_value={"report": {"date": today}}),
            get_latest_daily=AsyncMock(),
        )
        warnings = []
        plugin.logger = SimpleNamespace(
            warning=lambda *args: warnings.append(args),
            error=lambda *args: None,
        )
        plugin._push_targets = ["target"]
        await plugin._run_push()
        self.assertEqual(len(sleeps), 2)
        plugin._client.get_daily.assert_awaited_once_with(today)
        plugin._client.get_latest_daily.assert_not_awaited()
        self.assertIn(today, sent[0][1])
        self.assertNotIn("暂未发布", sent[0][1])
        self.assertTrue(any("no running platform" in w[0] for w in warnings))

    async def test_push_falls_back_to_newest_daily_with_a_note(self) -> None:
        from types import SimpleNamespace
        from unittest.mock import AsyncMock

        plugin = self.AihotPlugin(SimpleNamespace(), {"push_include_hot": False})

        async def sleep(seconds):
            return None

        plugin._sleep = sleep
        plugin._client = SimpleNamespace(
            get_dailies=AsyncMock(return_value={"items": [{"date": "2000-01-01"}]}),
            get_daily=AsyncMock(),
            get_latest_daily=AsyncMock(return_value={"report": {"date": "2000-01-01"}}),
        )
        chain = await plugin._build_push_message()
        text = chain.get_plain_text()
        self.assertIn("今日日报暂未发布", text)
        self.assertIn("2000-01-01", text)
        plugin._client.get_daily.assert_not_awaited()

    async def test_show_links_config_and_qq_official_note(self) -> None:
        from types import SimpleNamespace
        from unittest.mock import AsyncMock

        plugin = self.AihotPlugin(SimpleNamespace(), {"show_links": False})
        plugin._client.get_hot_topics = AsyncMock(
            return_value={"items": [{"title": "t", "links": {"story": "https://s/1"}}]}
        )
        event = SimpleNamespace(
            plain_result=lambda text: text, get_platform_name=lambda: "qq_official"
        )
        try:
            self.assertNotIn("https://", await plugin._aihot_hot(event))
            plugin.config["show_links"] = True
            self.assertNotIn("https://", await plugin._llm_hot_topics(event))
        finally:
            await plugin._client.close()
        self.assertIn("频道", plugin._proactive_note(event))
        event.get_platform_name = lambda: "aiocqhttp"
        self.assertEqual(plugin._proactive_note(event), "")

    async def test_items_and_search_fetch_only_what_one_reply_shows(self) -> None:
        from types import SimpleNamespace
        from unittest.mock import AsyncMock

        plugin = self.AihotPlugin(SimpleNamespace(), {"items_show_limit": 8})
        plugin._client.get_items = AsyncMock(
            return_value={"items": [{"title": "t"}] * 8}
        )
        event = SimpleNamespace(plain_result=lambda text: text)
        try:
            text = await plugin._aihot_items(event, 50)
            self.assertEqual(plugin._client.get_items.call_args.kwargs["limit"], 8)
            self.assertIn("单条回复最多显示 8 条", text)
            await plugin._aihot_items(event, 3)
            self.assertEqual(plugin._client.get_items.call_args.kwargs["limit"], 3)
            text = await plugin._aihot_search(event, "agent")
            self.assertEqual(plugin._client.get_items.call_args.kwargs["limit"], 8)
            self.assertTrue(text.startswith("搜索“agent”"))
        finally:
            await plugin._client.close()

    async def test_items_custom_window_filters_without_narrowing_cached_results(self):
        from datetime import UTC, datetime, timedelta
        from unittest.mock import AsyncMock

        plugin = self._push_plugin()
        self.addAsyncCleanup(plugin._client.close)
        now = datetime.now(UTC)
        recent = (now - timedelta(hours=2)).isoformat()
        older = (now - timedelta(hours=6)).isoformat()
        plugin._client.get_items = AsyncMock(
            return_value={
                "items": [
                    {"title": "Recent", "publishedAt": None, "discoveredAt": recent},
                    {"title": "Older", "publishedAt": older, "discoveredAt": recent},
                ]
            }
        )
        event = _Event("chat")
        text = await plugin._aihot_items(event, "论文 5h 3")
        self.assertIn("论文｜5h", text)
        self.assertIn("Recent", text)
        self.assertIn("收录于", text)
        self.assertNotIn("Older", text)
        plugin._client.get_items.assert_awaited_once_with(
            limit=3, category="paper", window="24h", by="published", items_only=True
        )
        self.assertIn("Older", await plugin._aihot_items(event, "8h 3 论文"))
        text = await plugin._aihot_search(event, "5h Claude Code")
        self.assertIn("Claude Code", text)
        self.assertIn("5h", text)
        self.assertIn("Recent", text)
        self.assertNotIn("Older", text)
        plugin._client.get_items.assert_awaited_with(
            limit=10,
            mode="all",
            q="Claude Code",
            window="24h",
            by="published",
            items_only=True,
        )

    async def test_invalid_windows_are_rejected_before_fetching(self):
        from unittest.mock import AsyncMock

        plugin = self._push_plugin()
        self.addAsyncCleanup(plugin._client.close)
        plugin._client.get_items = AsyncMock(return_value={"items": []})
        event = _Event("chat")
        for window in ("1s", "1w", "1M", "1.5h"):
            self.assertIn("参数有误", await plugin._aihot_items(event, window))
            self.assertIn(
                "参数有误", await plugin._aihot_search(event, f"{window} Claude")
            )
        plugin._client.get_items.assert_not_awaited()

    async def test_story_accepts_hot_rank_link_or_public_id(self) -> None:
        from types import SimpleNamespace
        from unittest.mock import AsyncMock

        plugin = self.AihotPlugin(SimpleNamespace(), {})
        plugin._client.get_hot_topics = AsyncMock(
            return_value={
                "items": [
                    {
                        "rank": 1,
                        "storyPublicId": "s-1",
                        "links": {"story": "https://aihot.news/story/s-1"},
                    },
                    {"rank": 2, "links": {"story": "https://aihot.news/story/s-2"}},
                ]
            }
        )
        plugin._client.get_story = AsyncMock(return_value={"story": {"title": "S"}})
        event = SimpleNamespace(plain_result=lambda text: text)
        try:
            await plugin._aihot_story(event, "1")
            plugin._client.get_story.assert_awaited_with("s-1")
            await plugin._aihot_story(event, "https://aihot.news/story/s-9")
            plugin._client.get_story.assert_awaited_with("s-9")
            await plugin._aihot_story(event, "abcdef")
            plugin._client.get_story.assert_awaited_with("abcdef")
            self.assertIn("暂无事件详情", await plugin._aihot_story(event, "2"))
            self.assertIn("没有第 3 名", await plugin._aihot_story(event, "3"))
        finally:
            await plugin._client.close()

    async def test_link_stays_clickable_and_respects_platform_visibility(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock

        from astrbot.api.event import MessageEventResult

        plugin = self._push_plugin(config={"image_render": True, "card_render": True})
        link = "https://aihot.news/daily/2026-12-15"
        plugin._client.get_daily = AsyncMock(
            return_value={"report": {"links": {"aihot": link}}}
        )
        event = SimpleNamespace(
            plain_result=lambda text: MessageEventResult().message(text),
            get_platform_name=lambda: "qq_official",
        )
        try:
            result = await plugin._aihot_link(event, "daily", "2026-12-15")
            self.assertNotIn(link, result.chain[0].text)
            plugin._client.get_daily.assert_not_awaited()
            event.get_platform_name = lambda: "telegram"
            result = await plugin._aihot_link(event, "daily", "2026-12-15")
            plugin._client.get_daily.assert_awaited_once_with("2026-12-15")
            self.assertIn(link, result.chain[0].text)
            self.assertIs(result.use_t2i_, False)
        finally:
            await plugin._client.close()

    async def test_ranks_follow_the_readers_recent_hot_board(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock

        from astrbot.api.event import MessageEventResult

        plugin = self._push_plugin()
        plugin._clock = lambda: 100.0
        self.addAsyncCleanup(plugin._client.close)
        event = SimpleNamespace(
            unified_msg_origin="tg:Group:1",
            get_sender_id=lambda: "reader",
            plain_result=lambda text: MessageEventResult().message(text),
        )
        first = {
            "rank": 1,
            "storyPublicId": "first",
            "links": {"story": "https://news/first"},
        }
        plugin._client.get_hot_topics = AsyncMock(return_value={"items": [first]})
        plugin._client.get_story = AsyncMock(return_value={"story": {"title": "S"}})
        await plugin._aihot_hot(event)
        plugin._client.get_hot_topics.return_value = {
            "items": [{"rank": 1, "storyPublicId": "next"}]
        }
        link = await plugin._aihot_link(event, "1")
        self.assertIn("https://news/first", link.get_plain_text())
        plugin._clock = lambda: 106.0
        await plugin._aihot_story(event, "1")
        plugin._client.get_story.assert_awaited_with("first")
        link = await plugin._aihot_link(event, "1")
        self.assertIn("https://news/first", link.get_plain_text())
        plugin._client.get_hot_topics.assert_awaited_once()
        event.get_sender_id = lambda: "other"
        await plugin._aihot_story(event, "1")
        plugin._client.get_story.assert_awaited_with("next")

        # The same push reaches one chat but fails in another.
        plugin._push_targets = [event.unified_msg_origin, "tg:Group:2"]
        plugin._send_notification = AsyncMock(side_effect=[True, False])
        plugin._fetch_push_data = AsyncMock(
            return_value=(None, False, {"items": [first]})
        )
        await plugin._run_push()
        self.assertEqual(await plugin._resolve_story_id(event, "1"), "first")
        event.unified_msg_origin = "tg:Group:2"
        self.assertEqual(await plugin._resolve_story_id(event, "1"), "next")

    async def test_feed_links_follow_the_readers_card_across_pages(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock

        from astrbot.api.event import MessageEventResult

        plugin = self._push_plugin(config={"card_render": True})
        self.addAsyncCleanup(plugin._client.close)
        event = SimpleNamespace(
            unified_msg_origin="tg:Group:1",
            get_sender_id=lambda: "reader",
            plain_result=lambda text: MessageEventResult().message(text),
            image_result=str,
            send=AsyncMock(),
        )
        items = [
            {
                "title": "OpenAI",
                "summary": "文" * 220,
                "links": {"original": f"https://news/{i}"},
            }
            for i in range(1, 11)
        ]
        plugin._client.get_items = AsyncMock(return_value={"items": items})
        plugin.html_render = AsyncMock(return_value="https://example.org/card.jpg")
        await plugin._aihot_search(event, "OpenAI")
        pages = [call.args[1] for call in plugin.html_render.await_args_list]
        self.assertGreater(len(pages), 1)
        first = await plugin._aihot_link(event, "search")
        self.assertIn("https://news/1", first.chain[0].text.split())
        last = pages[-1]["sections"][0]["items"][-1]["number"]
        reply = await plugin._aihot_link(event, "search", str(last))
        self.assertIn("https://news/10", reply.chain[0].text)
        self.assertIs(reply.use_t2i_, False)
        event.get_sender_id = lambda: "other"
        other = await plugin._aihot_link(event, "search", str(last))
        self.assertNotIn("https://", other.chain[0].text)
        plugin._client.get_items.assert_awaited_once()

    async def test_report_link_hint_is_per_platform_and_shared_pages_render_once(self):
        from astrbot_plugin_aihot.card_renderer import build_daily_card

        plugin = self._push_plugin(config={"card_render": True})
        self.addAsyncCleanup(plugin._client.close)
        plugin._push_targets = ["qq_official:Group:1", "telegram:Group:2"]
        items = [{"title": f"Item {i}", "summary": "文" * 180} for i in range(10)]
        report = {
            "date": "2026-12-15",
            "links": {"aihot": "https://aihot.news/daily/2026-12-15"},
            "sections": [{"label": "模型", "items": items}],
        }
        card = build_daily_card({"report": report})
        rendered = []
        received = {}

        async def render(html, page, **kwargs):
            url = f"https://example.org/{page['page']}/{'link' if page.get('link_hint') else 'plain'}"
            rendered.append(url)
            return url

        async def send(target, page):
            received.setdefault(target, []).append(page.image)

        plugin.html_render = render
        plugin._send_notification = send
        await plugin._send_report("daily", [card], lambda links: "fallback")
        qq, tg = (received[target] for target in plugin._push_targets)
        self.assertTrue(qq[-1].endswith("/plain"))
        self.assertTrue(tg[-1].endswith("/link"))
        self.assertEqual(qq[:-1], tg[:-1])
        self.assertEqual(len(rendered), len(tg) + 1)

    async def test_llm_tools_are_registered_and_return_text(self) -> None:
        from types import SimpleNamespace
        from unittest.mock import AsyncMock

        from astrbot.core.provider.register import llm_tools

        for name in ("aihot_search_news", "aihot_latest_daily", "aihot_hot_topics"):
            tool = llm_tools.get_func(name)
            self.assertIsNotNone(tool, name)
            self.assertTrue(tool.description)
        search = llm_tools.get_func("aihot_search_news")
        self.assertEqual(list(search.parameters["properties"]), ["query"])

        plugin = self.AihotPlugin(SimpleNamespace(), {})
        plugin._client.get_items = AsyncMock(
            return_value={"items": [{"title": "Model launch"}]}
        )
        plugin._client.get_hot_topics = AsyncMock(side_effect=_raise_api_error)
        try:
            text = await plugin._llm_search_news(None, "OpenAI")
            self.assertTrue(text.startswith("搜索“OpenAI”"))
            self.assertIn("Model launch", text)
            self.assertIn("暂时不可用", await plugin._llm_hot_topics(None))
        finally:
            await plugin._client.close()

    async def test_image_render_marks_command_results_for_t2i(self) -> None:
        from types import SimpleNamespace

        from astrbot.api.event import MessageEventResult

        async def payload():
            return {}

        event = SimpleNamespace(
            plain_result=lambda text: MessageEventResult().message(text)
        )
        for enabled, expected in ((True, True), (False, None)):
            plugin = self.AihotPlugin(SimpleNamespace(), {"image_render": enabled})
            try:
                result = await plugin._run(event, payload, lambda data: "text")
                self.assertEqual(result.use_t2i_, expected)
            finally:
                await plugin._client.close()

    async def test_query_commands_have_a_per_user_cooldown(self) -> None:
        from types import SimpleNamespace

        plugin = self.AihotPlugin(SimpleNamespace(), {"user_cooldown_seconds": 10})
        now = [100.0]
        plugin._clock = lambda: now[0]

        async def payload():
            return {}

        def event(sender, admin=False):
            return SimpleNamespace(
                unified_msg_origin="group",
                get_sender_id=lambda: sender,
                is_admin=lambda: admin,
                plain_result=lambda text: text,
            )

        try:
            self.assertIn("参数有误", await plugin._aihot_items(event("u1"), "1w"))
            self.assertIn("参数有误", await plugin._aihot_daily(event("u1"), "bad"))
            self.assertEqual(await plugin._run(event("u1"), payload, str), "{}")
            self.assertIn(
                "请 10 秒后再试", await plugin._run(event("u1"), payload, str)
            )
            self.assertEqual(await plugin._run(event("u2"), payload, str), "{}")
            self.assertEqual(
                await plugin._run(event("u1", admin=True), payload, str), "{}"
            )
            now[0] += 10
            self.assertEqual(await plugin._run(event("u1"), payload, str), "{}")
            plugin.config["user_cooldown_seconds"] = 0
            self.assertEqual(await plugin._run(event("u1"), payload, str), "{}")
        finally:
            await plugin._client.close()

    async def test_initialize_reuses_client_and_recovers_after_terminate(self):
        plugin = self._push_plugin(cron=None)
        client = plugin._client
        await plugin.initialize()
        self.assertIs(plugin._client, client)
        await plugin.terminate()
        self.assertTrue(client.closed)
        await plugin.initialize()
        try:
            self.assertIsNot(plugin._client, client)
            self.assertFalse(plugin._client.closed)
            self.assertIs(plugin._reset_monitor.client, plugin._client)
        finally:
            await plugin.terminate()

    async def test_handlers_are_registered_on_plugin_module(self) -> None:
        from astrbot.core.star.star_handler import star_handlers_registry

        module_name = self.AihotPlugin.__module__
        names = {
            handler.handler_name
            for handler in star_handlers_registry.get_handlers_by_module_name(
                module_name
            )
        }
        self.assertTrue({"_aihot_group", "_aihot_bare", "_aihot_push"} <= names)
        self.assertTrue(
            {
                "_aihot_weekly",
                "_aihot_weeklies",
                "_aihot_monthly",
                "_aihot_monthlies",
            }
            <= names
        )


class _FakeJob:
    def __init__(self, job_id):
        self.job_id = job_id


class _FakeCron:
    def __init__(self, fail_delete=False):
        self.added = []
        self.deleted = []
        self.fail_delete = fail_delete

    async def add_basic_job(self, **kwargs):
        self.added.append(kwargs)
        return _FakeJob(f"job-{len(self.added)}")

    async def delete_job(self, job_id):
        if self.fail_delete:
            raise RuntimeError("cannot delete")
        self.deleted.append(job_id)


class _Event:
    def __init__(self, target, platform="aiocqhttp"):
        self.unified_msg_origin = target
        self._platform = platform

    def get_platform_name(self):
        return self._platform

    def plain_result(self, text):
        return text


async def _raise_api_error():
    from astrbot_plugin_aihot.client import AihotAPIError

    raise AihotAPIError(503, "unavailable")


async def _return_none():
    return None


async def _record(collection, value):
    collection.append(value)


@unittest.skipUnless(ASTRBOT_AVAILABLE, "AstrBot is supplied by the host process")
class ResetMonitorBehaviorTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import copy
        import logging
        from types import SimpleNamespace
        from unittest.mock import AsyncMock

        from astrbot_plugin_aihot.reset_monitor import ResetMonitor

        self.ResetMonitor = ResetMonitor
        self.copy = copy.deepcopy
        self.payload = {
            "schemaVersion": 1,
            "checkedAt": None,
            "events": [self.event("old")],
        }
        self.stored = {}
        self.client = SimpleNamespace(
            get_codex_resets=AsyncMock(side_effect=lambda: self.copy(self.payload)),
            get_recent_codex_resets=AsyncMock(
                side_effect=lambda: self.copy(self.payload)
            ),
        )
        self.send = AsyncMock(return_value=True)
        self.logger = logging.getLogger("test.reset_monitor")
        self.monitors = []
        self.monitor = self.make_monitor()

    @staticmethod
    def event(event_id, **kwargs):
        return {
            "id": event_id,
            "type": "direct_reset",
            "status": "announced",
            "posts": [],
            **kwargs,
        }

    def make_monitor(self):
        async def load(key, default):
            return self.copy(self.stored.get(key, default))

        async def save(key, value):
            self.stored[key] = self.copy(value)

        async def delete(key):
            self.stored.pop(key, None)

        monitor = self.ResetMonitor(
            self.client,
            load_state=load,
            save_state=save,
            delete_state=delete,
            send=self.send,
            logger=self.logger,
        )
        self.monitors.append(monitor)
        return monitor

    async def asyncTearDown(self):
        for monitor in self.monitors:
            await monitor.close()

    def stored_subscriptions(self):
        from astrbot_plugin_aihot.reset_monitor import RESET_STATE_KV

        return self.stored[RESET_STATE_KV]["subscriptions"]

    def stored_events(self, target="session", provider="codex"):
        return self.stored_subscriptions()[target]["providers"][provider]["events"]

    async def test_baseline_scan_timestamp_and_bookkeeping_edits_are_silent(self):
        await self.monitor.enable("session")
        await self.monitor.poll()
        self.payload["checkedAt"] = "2026-09-14T00:00:00+08:00"
        self.payload["events"][0]["updatedAt"] = "2026-09-14T00:00:00+08:00"
        await self.monitor.poll()
        self.send.assert_not_awaited()
        self.assertNotIn("fullText", str(self.stored))

    async def test_new_event_confirmation_and_source_correction_notify_once(self):
        await self.monitor.enable("session")
        self.payload["events"].append(self.event("new"))
        await self.monitor.poll()
        self.payload["events"][1]["status"] = "confirmed"
        await self.monitor.poll()
        self.payload["events"][1]["posts"] = [{"text": "Corrected source"}]
        await self.monitor.poll()
        await self.monitor.poll()
        self.assertEqual(self.send.await_count, 3)
        self.assertEqual(self.send.call_args.args[0], "session")

    async def test_display_changes_notify_but_hidden_metadata_is_silent(self):
        await self.monitor.enable("session")
        event = self.payload["events"][0]
        event["presentation"] = {"status": "in_progress"}
        await self.monitor.poll()
        self.assertIn("进行中", self.send.call_args.args[1])
        event["estimate"] = {"label": "明天", "basis": "history"}
        await self.monitor.poll()
        self.assertIn("预计生效", self.send.call_args.args[1])
        self.assertIn("明天", self.send.call_args.args[1])
        event["presentation"]["status"] = "likely_completed"
        await self.monitor.poll()
        self.assertIn("推测已完成（非官方确认）", self.send.call_args.args[1])
        self.assertEqual(self.send.await_count, 3)
        event["presentation"]["internalFutureField"] = "ignored"
        event["updatedAt"] = "2026-09-28T00:00:00Z"
        self.payload["checkedAt"] = "2026-09-28T00:00:00Z"
        await self.monitor.poll()
        self.assertEqual(self.send.await_count, 3)

    async def test_legacy_fingerprints_migrate_without_replaying_unchanged_history(
        self,
    ):
        import hashlib
        import json

        from astrbot_plugin_aihot.reset_monitor import RESET_STATE_KV

        # Construct persisted hashes using the released v1 format.
        self.payload["events"].append(self.event("changed", title="Before"))
        fingerprints = {}
        for event in self.payload["events"]:
            content = {
                k: v
                for k, v in event.items()
                if k not in ("id", "createdAt", "updatedAt")
            }
            fingerprints[event["id"]] = hashlib.sha256(
                json.dumps(content, ensure_ascii=False, sort_keys=True).encode()
            ).hexdigest()
        self.stored[RESET_STATE_KV] = {
            "version": 1,
            "target": "session",
            "fingerprints": fingerprints,
        }
        self.payload["events"][0]["updatedAt"] = "2026-09-28T00:00:00Z"
        self.payload["events"][1]["title"] = "After"
        await self.monitor.restore()
        await self.monitor.poll()
        self.send.assert_awaited_once()
        self.assertIn("After", self.send.call_args.args[1])
        self.assertTrue(
            all(
                isinstance(v, dict) and "fields" in v
                for v in self.stored_events().values()
            )
        )
        await self.monitor.close()
        restored = self.make_monitor()
        await restored.restore()
        await restored.poll()
        self.send.assert_awaited_once()

    async def test_rendered_text_fingerprints_are_adopted_without_replay(self):
        from astrbot_plugin_aihot.reset_monitor import RESET_STATE_KV

        self.payload["events"].append(self.event("other", title="Other"))
        self.stored[RESET_STATE_KV] = {
            "version": 1,
            "target": "session",
            "fingerprints": {
                "old": "display-v2:" + "0" * 64,
                "other": "display-v2:" + "1" * 64,
            },
        }
        await self.monitor.restore()
        await self.monitor.poll()
        self.send.assert_not_awaited()
        self.assertTrue(
            all(
                isinstance(v, dict) and "fields" in v
                for v in self.stored_events().values()
            )
        )

    async def test_formatter_wording_changes_do_not_replay_history(self):
        from unittest.mock import patch

        from astrbot_plugin_aihot import formatter

        await self.monitor.enable("session")
        reworded = {
            key: value + "（新文案）"
            for key, value in formatter._RESET_STATUS_LABELS.items()
        }
        with patch.object(formatter, "_RESET_STATUS_LABELS", reworded):
            await self.monitor.poll()
        self.send.assert_not_awaited()

    async def test_changes_are_merged_and_failures_retry_only_that_session(self):
        await self.monitor.enable("a")
        await self.monitor.enable("b")
        self.payload["events"].extend(
            [self.event("one", title="one"), self.event("two", title="two")]
        )

        async def send(target, text):
            if target == "b":
                raise RuntimeError("delivery failed")
            return True

        self.send.side_effect = send
        with self.assertRaises(RuntimeError):
            await self.monitor.poll()
        self.assertEqual(self.send.await_count, 2)
        first = self.send.await_args_list[0].args
        self.assertEqual(first[0], "a")
        self.assertIn("one", first[1])
        self.assertIn("two", first[1])
        self.send.reset_mock(side_effect=True)
        self.send.return_value = True
        await self.monitor.poll()
        self.send.assert_awaited_once()
        self.assertEqual(self.send.call_args.args[0], "b")
        self.assertIn("two", self.send.call_args.args[1])
        self.assertIsNotNone(self.monitor.last_success_at)

    async def test_no_matching_platform_does_not_acknowledge(self):
        from astrbot_plugin_aihot.client import AihotError

        await self.monitor.enable("session")
        self.payload["events"].append(self.event("new"))
        self.send.return_value = False
        with self.assertRaises(AihotError):
            await self.monitor.poll()
        self.assertNotIn("new", self.monitor.event_states("session"))
        self.send.return_value = True
        await self.monitor.poll()
        self.assertIn("new", self.monitor.event_states("session"))

    async def test_long_notifications_deliver_every_event_and_retry_unfinished(self):
        from astrbot_plugin_aihot.formatter import MAX_MESSAGE_CHARS

        await self.monitor.enable("session")
        self.payload["events"] += [
            self.event(
                f"new-{i}",
                title=f"EVENT-{i}",
                posts=[{"text": f"SOURCE-{i}-{j}-" + "x" * 750} for j in range(3)],
            )
            for i in range(8)
        ]
        self.send.side_effect = [True, RuntimeError("second page failed")]
        with self.assertRaises(RuntimeError):
            await self.monitor.poll()
        acknowledged = set(self.monitor.event_states("session")) - {"old"}
        self.assertGreater(len(acknowledged), 0)
        self.assertLess(len(acknowledged), 8)
        successful_text = self.send.await_args_list[0].args[1]
        for key in acknowledged:
            i = key.removeprefix("new-")
            self.assertIn(f"SOURCE-{i}-2-", successful_text)
        self.send.reset_mock(side_effect=True)
        self.send.return_value = True
        await self.monitor.poll()
        retry_text = "\n".join(call.args[1] for call in self.send.await_args_list)
        for i in range(8):
            if f"new-{i}" in acknowledged:
                self.assertNotIn(f"EVENT-{i}", retry_text)
            else:
                self.assertIn(f"EVENT-{i}", retry_text)
                self.assertIn(f"SOURCE-{i}-2-", retry_text)
        self.assertTrue(
            all(
                len(call.args[1]) <= MAX_MESSAGE_CHARS
                for call in self.send.await_args_list
            )
        )
        self.assertEqual(len(self.monitor.event_states("session")), 9)
        sent = self.send.await_count
        await self.monitor.poll()
        self.assertEqual(self.send.await_count, sent)

    async def test_notifications_do_not_drop_events_after_thirty(self):
        await self.monitor.enable("session")
        self.payload["events"] += [
            self.event(str(i), title=f"EVENT-{i}!") for i in range(35)
        ]
        await self.monitor.poll()
        text = "\n".join(call.args[1] for call in self.send.await_args_list)
        for i in range(35):
            self.assertIn(f"EVENT-{i}!", text)
        self.assertEqual(len(self.monitor.event_states("session")), 36)

    async def test_failed_full_snapshot_delivery_retries_old_events_next_poll(self):
        await self.monitor.enable("a")
        await self.monitor.enable("b")
        self.payload["events"][0]["title"] = "Corrected older event"
        self.client.get_recent_codex_resets.side_effect = lambda: {"events": []}

        async def send(target, text):
            if target == "b":
                raise RuntimeError("delivery failed")
            return True

        self.send.side_effect = send
        with self.assertRaises(RuntimeError):
            await self.monitor.poll(full=True)
        # A new session must not postpone the existing session's pending retry.
        await self.monitor.enable("c")
        self.client.get_codex_resets.reset_mock()
        self.send.reset_mock(side_effect=True)
        self.send.return_value = True
        await self.monitor.poll()
        self.client.get_codex_resets.assert_awaited_once()
        self.send.assert_awaited_once()
        self.assertEqual(self.send.call_args.args[0], "b")
        self.assertIn("Corrected older event", self.send.call_args.args[1])

    async def test_restore_preserves_baseline_and_reports_changes_while_stopped(self):
        await self.monitor.enable("session")
        await self.monitor.close()
        self.payload["events"][0]["status"] = "confirmed"
        restored = self.make_monitor()
        await restored.restore()
        await restored.poll()
        await restored.poll()
        self.send.assert_awaited_once()

    async def test_withdrawal_replaces_snapshot_without_false_confirmation(self):
        await self.monitor.enable("session")
        self.payload["events"] = []
        await self.monitor.poll(full=True)
        self.assertEqual(self.monitor.event_states("session"), {})
        self.send.assert_not_awaited()

    async def test_regular_checks_poll_recent_window_and_keep_older_baseline(self):
        await self.monitor.enable("session")
        self.client.get_codex_resets.reset_mock()
        self.payload["events"] = [self.event("new")]
        await self.monitor.poll()
        self.client.get_codex_resets.assert_not_awaited()
        self.client.get_recent_codex_resets.assert_awaited_once()
        self.send.assert_awaited_once()
        self.assertEqual(set(self.monitor.event_states("session")), {"old", "new"})

    async def test_full_and_recent_source_windows_do_not_replay_updates(self):
        self.payload["events"][0]["posts"] = [
            {
                "publishedAt": "2026-10-28T00:00:00+08:00",
                "url": "https://source/new",
                "text": "New source",
            },
            {
                "publishedAt": "2026-10-18T00:00:00+08:00",
                "url": "https://source/old",
                "text": "Old source",
                "fullText": "Complete old source",
            },
        ]

        def recent():
            data = self.copy(self.payload)
            data["historyFrom"] = "2026-10-21T00:00:00+08:00"
            data["events"][0]["posts"] = data["events"][0]["posts"][:1]
            return data

        self.client.get_recent_codex_resets.side_effect = recent
        await self.monitor.enable("session")
        self.payload["events"][0]["posts"][1]["fullText"] = None
        for full in (False, True, False):
            await self.monitor.poll(full=full)
        self.send.assert_not_awaited()
        self.payload["events"][0]["posts"][0]["text"] = "Corrected new source"
        await self.monitor.poll(full=False)
        self.send.assert_awaited_once()
        for full in (True, False):
            await self.monitor.poll(full=full)
        self.send.assert_awaited_once()
        self.payload["events"][0]["posts"][1]["text"] = "Corrected old source"
        await self.monitor.poll(full=True)
        self.assertEqual(self.send.await_count, 2)
        await self.monitor.poll(full=False)
        self.assertEqual(self.send.await_count, 2)
        await self.monitor.close()
        restored = self.make_monitor()
        await restored.restore()
        await restored.poll(full=True)
        await restored.poll(full=False)
        self.assertEqual(self.send.await_count, 2)
        saved = str(self.stored)
        self.assertNotIn("Corrected", saved)
        self.assertNotIn("https://source", saved)

    async def test_recent_source_withdrawal_inside_window_still_notifies(self):
        self.payload["historyFrom"] = "2026-10-21T00:00:00+08:00"
        self.payload["events"][0]["posts"] = [
            {
                "publishedAt": "2026-10-28T00:00:00+08:00",
                "url": "https://source/new",
                "text": "Source",
            },
        ]
        await self.monitor.enable("session")
        self.payload["events"][0]["posts"] = []
        await self.monitor.poll(full=False)
        self.send.assert_awaited_once()
        await self.monitor.poll(full=True)
        self.send.assert_awaited_once()

    async def test_hidden_source_edits_stay_silent(self):
        self.payload["events"][0]["posts"] = [
            {"url": f"https://source/{i}", "text": "Source"} for i in range(4)
        ]
        await self.monitor.enable("session")
        self.payload["events"][0]["posts"][3]["text"] = "Hidden correction"
        await self.monitor.poll(full=True)
        self.send.assert_not_awaited()

    async def test_hidden_source_replacement_is_silent_but_visible_changes_notify(self):
        from astrbot_plugin_aihot.formatter import format_codex_resets

        posts = [
            {"id": str(i), "url": f"https://source/{i}", "text": f"Source {i}"}
            for i in range(4)
        ]
        self.payload["events"][0]["posts"] = posts
        await self.monitor.enable("session")
        before = format_codex_resets(self.payload)
        posts[3] = {
            "id": "replacement",
            "url": "https://source/replacement",
            "text": "Hidden replacement",
        }
        self.assertEqual(format_codex_resets(self.payload), before)
        await self.monitor.poll(full=True)
        self.send.assert_not_awaited()
        posts.pop()
        await self.monitor.poll(full=True)
        self.send.assert_awaited_once()
        posts[0] = {
            "id": "visible",
            "url": "https://source/visible",
            "text": "Visible replacement",
        }
        await self.monitor.poll(full=True)
        self.assertEqual(self.send.await_count, 2)
        self.assertIn("Visible replacement", self.send.call_args.args[1])

    async def test_version_two_fingerprints_gain_source_hashes_without_replay(self):
        from astrbot_plugin_aihot.reset_monitor import RESET_STATE_KV, _fingerprint

        self.payload["events"][0]["posts"] = [
            {"publishedAt": "2026-10-18T00:00:00+08:00", "text": "Old source"}
        ]
        self.stored[RESET_STATE_KV] = {
            "version": 2,
            "subscriptions": {
                "session": {
                    "fingerprints": {"old": _fingerprint(self.payload["events"][0])}
                }
            },
        }
        await self.monitor.restore()
        await self.monitor.poll()
        self.payload["events"][0]["posts"] = []
        self.payload["historyFrom"] = "2026-10-21T00:00:00+08:00"
        await self.monitor.poll(full=False)
        self.send.assert_not_awaited()
        self.assertIn("old", self.stored_events())

    async def test_version_two_source_views_survive_migration_and_restart(self):
        from astrbot_plugin_aihot.reset_monitor import RESET_STATE_KV, _source_view

        view = _source_view(self.payload["events"][0])
        self.stored[RESET_STATE_KV] = {
            "version": 2,
            "subscriptions": {
                "session": {
                    "fingerprints": {"old": "fields-v3:older-window-hash"},
                    "source_views": {"old": view},
                }
            },
        }
        await self.monitor.restore()
        self.assertEqual(
            self.stored_subscriptions()["session"],
            {"providers": {"codex": {"events": {"old": view}}}},
        )
        await self.monitor.close()
        restored = self.make_monitor()
        await restored.restore()
        await restored.poll()
        self.send.assert_not_awaited()
        self.payload["events"][0]["status"] = "confirmed"
        await restored.poll()
        self.send.assert_awaited_once()

    async def test_pending_legacy_migration_survives_restart_and_delivery_failure(self):
        from astrbot_plugin_aihot.reset_monitor import RESET_STATE_KV, _fingerprint

        self.payload["events"][0]["title"] = "Unchanged baseline"
        self.payload["events"].append(self.event("changed"))
        self.stored[RESET_STATE_KV] = {
            "version": 2,
            "subscriptions": {
                "session": {
                    "fingerprints": {
                        event["id"]: _fingerprint(event)
                        for event in self.payload["events"]
                    }
                }
            },
        }
        await self.monitor.restore()
        await self.monitor.close()
        restored = self.make_monitor()
        await restored.restore()
        self.payload["events"][1]["title"] = "Changed while stopped"
        self.send.side_effect = RuntimeError("offline")
        with self.assertRaises(RuntimeError):
            await restored.poll()
        self.send.side_effect = None
        self.send.return_value = True
        await restored.poll()
        await restored.poll()
        self.assertEqual(self.send.await_count, 2)
        self.assertIn("Changed while stopped", self.send.call_args.args[1])
        self.assertNotIn("Unchanged baseline", self.send.call_args.args[1])
        self.assertTrue(
            all(isinstance(view, dict) for view in self.stored_events().values())
        )

    async def test_invalid_persisted_state_does_not_start_monitoring(self):
        from astrbot_plugin_aihot.reset_monitor import RESET_STATE_KV

        for state in (
            {"version": 1, "target": "session"},
            {
                "version": 3,
                "subscriptions": {
                    "session": {"events": {"old": {"fields": "hash", "posts": [{}]}}}
                },
            },
        ):
            with self.subTest(state=state):
                self.stored[RESET_STATE_KV] = state
                monitor = self.make_monitor()
                await monitor.restore()
                self.assertEqual(monitor.targets, [])
                self.assertIsNone(monitor._task)
        self.send.assert_not_awaited()

    async def test_unsubscribe_keeps_another_sessions_concurrent_ack(self):
        import asyncio

        await self.monitor.enable("a")
        await self.monitor.enable("b")
        original_save = self.monitor._save_state
        entered, release = asyncio.Event(), asyncio.Event()

        async def save(key, state):
            entered.set()
            await release.wait()
            await original_save(key, state)

        self.monitor._save_state = save
        self.payload["events"].append(self.event("new"))
        poll = asyncio.create_task(self.monitor.poll())
        await asyncio.wait_for(entered.wait(), 1)
        disable = asyncio.create_task(self.monitor.disable("b"))
        await asyncio.sleep(0)
        release.set()
        await asyncio.gather(poll, disable)
        self.assertEqual(self.monitor.targets, ["a"])
        self.assertIn("new", self.monitor.event_states("a"))

    async def test_restored_monitor_reconciles_with_a_full_snapshot_first(self):
        await self.monitor.enable("session")
        await self.monitor.close()
        restored = self.make_monitor()
        await restored.restore()
        self.client.get_codex_resets.reset_mock()
        await restored.poll()
        self.client.get_codex_resets.assert_awaited_once()

    async def test_repeated_enable_keeps_pending_changes_and_new_session_seeds_baseline(
        self,
    ):
        self.assertTrue(await self.monitor.enable("first"))
        self.payload["events"].append(self.event("new"))
        self.assertFalse(await self.monitor.enable("first"))
        await self.monitor.poll()
        self.send.assert_awaited_once()
        await self.monitor.enable("second")
        await self.monitor.poll()
        self.assertEqual(self.send.await_count, 1)
        self.assertEqual(self.monitor.targets, ["first", "second"])

    async def test_failed_enable_preserves_previous_subscription(self):
        await self.monitor.enable("first")
        self.client.get_codex_resets.side_effect = RuntimeError("offline")
        with self.assertRaises(RuntimeError):
            await self.monitor.enable("second")
        self.assertEqual(self.monitor.targets, ["first"])

    async def test_disable_one_session_keeps_the_others(self):
        await self.monitor.enable("a")
        await self.monitor.enable("b")
        self.assertFalse(await self.monitor.disable("missing"))
        self.assertTrue(await self.monitor.disable("a"))
        self.assertEqual(self.monitor.targets, ["b"])
        self.assertEqual(list(self.stored_subscriptions()), ["b"])
        self.assertIsNotNone(self.monitor._task)
        self.payload["events"].append(self.event("new"))
        await self.monitor.poll()
        self.send.assert_awaited_once()
        self.assertEqual(self.send.call_args.args[0], "b")

    async def test_version_1_state_is_upgraded_on_restore(self):
        from astrbot_plugin_aihot.reset_monitor import RESET_STATE_KV

        self.stored[RESET_STATE_KV] = {
            "version": 1,
            "target": "session",
            "fingerprints": {"old": "x"},
        }
        await self.monitor.restore()
        self.assertEqual(self.monitor.targets, ["session"])
        self.assertEqual(self.stored[RESET_STATE_KV]["version"], 4)
        self.assertEqual(self.stored_events(), {"old": "x"})

    async def test_disable_deletes_subscription_and_stops_requests(self):
        await self.monitor.enable("session")
        await self.monitor.disable("session")
        self.client.get_codex_resets.reset_mock()
        await self.monitor.poll()
        self.assertIsNone(self.monitor.state)
        self.assertEqual(self.stored, {})
        self.client.get_codex_resets.assert_not_awaited()
        restored = self.make_monitor()
        await restored.restore()
        self.assertIsNone(restored._task)

    async def test_disable_does_not_wait_for_a_stuck_delivery(self):
        import asyncio

        await self.monitor.enable("session")
        entered = asyncio.Event()
        release = asyncio.Event()

        async def slow_send(target, text):
            entered.set()
            await release.wait()
            return True

        self.send.side_effect = slow_send
        self.payload["events"].append(self.event("new"))
        poll = asyncio.create_task(self.monitor.poll())
        await asyncio.wait_for(entered.wait(), 1)
        await asyncio.wait_for(self.monitor.disable("session"), 1)
        self.assertEqual(self.stored, {})
        release.set()
        await poll
        self.assertEqual(self.stored, {})
        self.assertIsNone(self.monitor.state)

    async def test_unsubscribe_skips_a_session_waiting_behind_another_send(self):
        import asyncio

        await self.monitor.enable("a")
        await self.monitor.enable("b")
        entered, release = asyncio.Event(), asyncio.Event()

        async def send(target, text):
            if target == "a":
                entered.set()
                await release.wait()
            return True

        self.send.side_effect = send
        self.payload["events"].append(self.event("new", title="New event"))
        poll = asyncio.create_task(self.monitor.poll())
        await asyncio.wait_for(entered.wait(), 1)
        await self.monitor.disable("b")
        release.set()
        await poll
        self.assertEqual([call.args[0] for call in self.send.await_args_list], ["a"])

    async def test_renewed_subscription_rejects_an_inflight_ack(self):
        import asyncio

        await self.monitor.enable("a")
        await self.monitor.enable("b")
        entered, release = asyncio.Event(), asyncio.Event()

        async def send(target, text):
            if target == "a":
                entered.set()
                await release.wait()
            return True

        self.send.side_effect = send
        self.payload["events"].append(self.event("new", title="Before renewal"))
        poll = asyncio.create_task(self.monitor.poll())
        await asyncio.wait_for(entered.wait(), 1)
        await self.monitor.disable("a")
        self.payload["events"][-1]["title"] = "After renewal"
        await self.monitor.enable("a")
        baseline = self.copy(self.stored_subscriptions()["a"])
        release.set()
        await poll
        self.assertEqual(self.stored_subscriptions()["a"], baseline)
        await self.monitor.poll()
        self.assertEqual(
            [call.args[0] for call in self.send.await_args_list].count("a"), 1
        )

    async def test_new_subscription_does_not_receive_a_poll_started_before_enable(self):
        import asyncio

        await self.monitor.enable("a")
        entered, release = asyncio.Event(), asyncio.Event()

        async def fetch():
            data = self.copy(self.payload)
            entered.set()
            await release.wait()
            return data

        self.client.get_recent_codex_resets.side_effect = fetch
        poll = asyncio.create_task(self.monitor.poll(full=False))
        await asyncio.wait_for(entered.wait(), 1)
        self.payload["events"][0]["title"] = "Newer baseline"
        await self.monitor.enable("b")
        baseline = self.copy(self.stored_subscriptions()["b"])
        release.set()
        await poll
        self.send.assert_not_awaited()
        self.assertEqual(self.stored_subscriptions()["b"], baseline)

    async def test_concurrent_polls_do_not_duplicate_and_close_cancels_loop(self):
        import asyncio

        await self.monitor.enable("session")
        task = self.monitor._task
        self.payload["events"].append(self.event("new"))
        await asyncio.gather(self.monitor.poll(), self.monitor.poll())
        self.send.assert_awaited_once()
        await self.monitor.close()
        self.assertTrue(task.cancelled())

    async def test_latest_reset_and_admin_command_registration(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock

        from astrbot.core.star.star_handler import star_handlers_registry

        from astrbot_plugin_aihot.main import AihotPlugin, _help_text

        plugin = AihotPlugin(SimpleNamespace(), {})
        plugin._client.get_latest_resets = AsyncMock(return_value=self.payload)
        event = SimpleNamespace(plain_result=lambda text: text)
        try:
            self.assertIn("Codex 最新重置", await plugin._aihot_reset(event))
            self.assertIn("/aihot reset", _help_text())
            self.assertNotIn("/aihot resets", _help_text())
            self.assertIn("/aihot resetwatch", _help_text())
            status_event = SimpleNamespace(unified_msg_origin="session")
            self.assertIn("未开启", plugin._resetwatch_status_text("session"))
            plugin._reset_monitor.state = {
                "version": 4,
                "subscriptions": {"session": {"providers": {"codex": {"events": {}}}}},
            }
            plugin._reset_monitor.last_error = "offline"
            from datetime import UTC, datetime

            plugin._reset_monitor.last_error_at = datetime(2026, 10, 28, tzinfo=UTC)
            status = plugin._resetwatch_status_text(status_event.unified_msg_origin)
            self.assertIn("共 1 个会话，本会话已订阅", status)
            self.assertIn("上次成功检查：尚未完成", status)
            self.assertIn("2026-10-28 08:00", status)
            self.assertIn("offline", status)
            handlers = star_handlers_registry.get_handlers_by_module_name(
                AihotPlugin.__module__
            )
            names = {h.handler_name for h in handlers}
            self.assertIn("_aihot_reset", names)
            self.assertNotIn("_reset", names)
            self.assertNotIn("_aihot_resets", names)
            watch = next(h for h in handlers if h.handler_name == "_aihot_resetwatch")
            from astrbot.api.event.filter import PermissionType, PermissionTypeFilter

            self.assertTrue(
                any(
                    isinstance(f, PermissionTypeFilter)
                    and f.permission_type == PermissionType.ADMIN
                    for f in watch.event_filters
                )
            )
        finally:
            await plugin._client.close()

    async def test_monitor_status_never_exposes_exception_details(self):
        from types import SimpleNamespace

        from astrbot_plugin_aihot.client import (
            AihotAPIError,
            AihotDataError,
            AihotError,
        )
        from astrbot_plugin_aihot.main import AihotPlugin

        plugin = AihotPlugin(SimpleNamespace(), {})
        plugin._reset_monitor = self.monitor
        await self.monitor.enable("session")
        secret = "INTERNAL_DETAIL https://example.invalid/private"
        failures = [
            AihotError(secret),
            AihotDataError(secret),
            AihotAPIError(429, secret, detail=secret),
            RuntimeError(secret),
        ]
        try:
            for exc in failures:
                with self.subTest(error=type(exc).__name__):
                    self.client.get_codex_resets.side_effect = exc
                    with self.assertRaises(type(exc)):
                        await self.monitor.poll(full=True)
                    text = plugin._resetwatch_status_text("session")
                    self.assertIn("最近一次检查失败", text)
                    self.assertNotIn("INTERNAL_DETAIL", text)
                    self.assertNotIn("https://", text)
            self.client.get_codex_resets.side_effect = lambda: self.copy(self.payload)
            self.payload["events"].append(self.event("new"))
            self.send.side_effect = RuntimeError(secret)
            with self.assertRaises(RuntimeError):
                await self.monitor.poll(full=True)
            self.assertIn(
                "检查或通知发送失败", plugin._resetwatch_status_text("session")
            )
            self.assertNotIn(
                "INTERNAL_DETAIL", plugin._resetwatch_status_text("session")
            )
        finally:
            await plugin._client.close()

    async def test_version_three_state_migrates_to_v4_without_replay(self):
        from astrbot_plugin_aihot.reset_monitor import RESET_STATE_KV, _source_view

        view = _source_view(self.payload["events"][0])
        self.stored[RESET_STATE_KV] = {
            "version": 3,
            "subscriptions": {"session": {"events": {"old": view}}},
        }
        await self.monitor.restore()
        self.assertEqual(self.stored[RESET_STATE_KV]["version"], 4)
        self.assertEqual(self.stored_events(), {"old": view})
        await self.monitor.poll()
        self.send.assert_not_awaited()

    async def test_multi_provider_monitor_polls_on_demand_and_isolates_failures(self):
        claude_payload = {"schemaVersion": 1, "events": [self.event("c1", title="C1")]}
        ag_payload = {"schemaVersion": 1, "events": [self.event("a1", title="A1")]}
        called = []

        async def get_resets(provider):
            called.append(("full", provider))
            if provider == "claude":
                return self.copy(claude_payload)
            if provider == "antigravity":
                return self.copy(ag_payload)
            return {"schemaVersion": 1, "events": []}

        async def get_recent_resets(provider):
            called.append(("recent", provider))
            if provider == "claude":
                raise RuntimeError("claude temporary failure")
            if provider == "antigravity":
                return self.copy(ag_payload)
            return {"schemaVersion": 1, "events": []}

        self.client.get_resets = get_resets
        self.client.get_recent_resets = get_recent_resets
        self.assertEqual(
            await self.monitor.enable("session", ["claude", "antigravity"]),
            ["claude", "antigravity"],
        )
        self.assertEqual(
            self.monitor.subscribed_providers("session"), ["claude", "antigravity"]
        )
        ag_payload["events"][0]["status"] = "confirmed"
        with self.assertRaises(RuntimeError):
            await self.monitor.poll()
        # Codex and grok were never polled because nobody subscribed to them.
        self.assertFalse(any(p in ("codex", "grok") for _, p in called))
        self.send.assert_awaited_once()
        self.assertIn("Antigravity", self.send.call_args.args[1])

        # Removing only claude keeps antigravity active.
        self.assertEqual(await self.monitor.disable("session", ["claude"]), ["claude"])
        self.assertEqual(self.monitor.subscribed_providers("session"), ["antigravity"])
        await self.monitor.poll()
        self.assertEqual(self.send.await_count, 1)

    async def test_batch_one_plugin_commands_and_platform_adaptation(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock

        from astrbot_plugin_aihot.main import AihotPlugin

        plugin = AihotPlugin(
            SimpleNamespace(),
            {
                "show_links": True,
                "hide_links_on_qq_official": True,
                "items_show_limit": 10,
            },
        )
        plugin._client.get_items = AsyncMock(
            return_value={
                "items": [
                    {
                        "title": "Paper item",
                        "category": "paper",
                        "links": {"aihot": "https://aihot.news/items/1"},
                    }
                ]
            }
        )
        plugin._client.get_resets = AsyncMock(
            side_effect=lambda p="codex": {
                "schemaVersion": 1,
                "events": [
                    {
                        "id": p,
                        "title": f"{p}-latest",
                        "status": "confirmed",
                        "posts": [],
                    }
                ],
            }
        )
        plugin._client.get_latest_resets = plugin._client.get_resets
        plugin._client.get_codex_resets = AsyncMock(
            return_value={
                "schemaVersion": 1,
                "events": [
                    {
                        "id": "codex",
                        "title": "codex-latest",
                        "status": "confirmed",
                        "posts": [],
                    }
                ],
            }
        )

        qq_event = SimpleNamespace(
            get_platform_name=lambda: "qq_official",
            plain_result=lambda text: text,
        )
        tg_event = SimpleNamespace(
            get_platform_name=lambda: "telegram",
            plain_result=lambda text: text,
        )
        try:
            qq_text = await plugin._aihot_items(qq_event, "论文 24h 5")
            self.assertNotIn("https://", qq_text)
            self.assertIn("论文｜24h", qq_text)
            self.assertIn("官网时间线", qq_text)
            self.assertEqual(
                plugin._client.get_items.call_args.kwargs,
                {"limit": 5, "category": "paper", "window": "24h", "items_only": True},
            )
            tg_text = await plugin._aihot_items(tg_event, "模型")
            self.assertIn("https://aihot.news/items/1", tg_text)
            self.assertIn("参数有误", await plugin._aihot_items(tg_event, "bogus"))

            # When hide_links_on_qq_official is disabled, qq_official keeps links.
            plugin.config["hide_links_on_qq_official"] = False
            self.assertIn("https://", await plugin._aihot_items(qq_event, "5"))

            # Discord message chunking splits replies > 1900 chars while image_render does not.
            sent_chunks = []

            async def event_send(chain):
                sent_chunks.append(chain.get_plain_text())

            discord_event = SimpleNamespace(
                get_platform_name=lambda: "discord",
                send=event_send,
                plain_result=lambda text: text,
            )

            async def big_payload():
                return {
                    "items": [
                        {"title": f"item-{i}", "summary": "s" * 300} for i in range(10)
                    ]
                }

            tail = await plugin._run(
                discord_event,
                big_payload,
                lambda d: plugin._renderer(
                    __import__(
                        "astrbot_plugin_aihot.formatter", fromlist=["format_items"]
                    ).format_items,
                    10,
                )(d),
            )
            self.assertGreater(len(sent_chunks), 0)
            self.assertTrue(all(len(c) <= 1900 for c in [*sent_chunks, tail]))

            # Multi-provider /aihot reset and /aihot resetwatch.
            claude_reply = await plugin._aihot_reset(tg_event, "claude")
            self.assertIn("Claude 最新重置", claude_reply)
            all_reply = await plugin._aihot_reset(tg_event, "all")
            self.assertIn("【Codex】", all_reply)
            self.assertIn("【Claude】", all_reply)
            self.assertIn("【Antigravity】", all_reply)
            self.assertIn("【Grok Bot】", all_reply)
            self.assertIn("【MiniMax】", all_reply)
            self.assertIn("参数有误", await plugin._aihot_reset(tg_event, "bad"))

            plugin.kv = {}

            async def put(k, v):
                plugin.kv[k] = v

            async def get(k, d=None):
                return plugin.kv.get(k, d)

            async def delete(k):
                plugin.kv.pop(k, None)

            plugin.put_kv_data, plugin.get_kv_data, plugin.delete_kv_data = (
                put,
                get,
                delete,
            )
            watch_event = SimpleNamespace(
                unified_msg_origin="tg:GroupMessage:1",
                get_platform_name=lambda: "telegram",
                plain_result=lambda text: text,
            )
            on_reply = await plugin._aihot_resetwatch(
                watch_event, "on claude antigravity minimax"
            )
            self.assertIn("Claude、Antigravity", on_reply)
            status_reply = await plugin._aihot_resetwatch(watch_event, "status")
            self.assertIn("Claude、Antigravity", status_reply)
            self.assertIn("MiniMax", status_reply)
            refused = await plugin._aihot_resetwatch(watch_event, "clear claude")
            self.assertIn("clear all", refused)
            off_reply = await plugin._aihot_resetwatch(watch_event, "off claude")
            self.assertIn("当前仍监控：Antigravity", off_reply)
            await plugin._reset_monitor.close()
        finally:
            await plugin._client.close()

    def test_watch_phrase_must_match_within_one_field(self):
        from astrbot_plugin_aihot.watch_monitor import _match_item

        rule = {"keywords": ["Claude Code"]}
        item = {"title": "News from Claude", "summary": "Code editors"}
        self.assertEqual(_match_item(item, rule), [])
        self.assertEqual(
            _match_item({"title": "Claude Code updates"}, rule), ["Claude Code"]
        )

    async def test_selected_watch_radar_cursor_409_and_content_free_persistence(self):
        import copy
        import logging
        from unittest.mock import AsyncMock

        from astrbot_plugin_aihot.client import AihotAPIError
        from astrbot_plugin_aihot.watch_monitor import (
            WATCH_STATE_KV,
            SelectedWatchMonitor,
        )

        stored = {}

        async def load(k, d):
            return copy.deepcopy(stored.get(k, d))

        async def save(k, v):
            stored[k] = copy.deepcopy(v)

        async def delete(k):
            stored.pop(k, None)

        pages = [
            {
                "schemaVersion": 1,
                "cursor": "cur-1",
                "hasMore": True,
                "changes": [
                    {
                        "op": "upsert",
                        "item": {"id": "i0", "title": "DeepSeek withdrawn"},
                    },
                    {
                        "op": "upsert",
                        "item": {
                            "id": "i1",
                            "title": "DeepSeek-R2 Released",
                            "category": "ai-models",
                            "links": {"aihot": "https://aihot.news/i/1"},
                        },
                    },
                ],
            },
            {
                "schemaVersion": 1,
                "cursor": "cur-2",
                "hasMore": False,
                "changes": [
                    {"op": "remove", "id": "i0"},
                    {
                        "op": "upsert",
                        "item": {
                            "id": "i2",
                            "title": "New Benchmark Study",
                            "category": "paper",
                            "links": {"aihot": "https://aihot.news/i/2"},
                        },
                    },
                ],
            },
        ]
        client = AsyncMock()
        client.get_selected_snapshot = AsyncMock(
            side_effect=[
                {"cursor": "cur-0", "hasMore": True, "nextPage": "p2"},
                {"cursor": "cur-0", "hasMore": False},
                {"cursor": "cur-reset", "hasMore": False},
            ]
        )
        client.get_selected_changes = AsyncMock(side_effect=pages)
        send = AsyncMock(return_value=True)
        monitor = SelectedWatchMonitor(
            client,
            load_state=load,
            save_state=save,
            delete_state=delete,
            send=send,
            logger=logging.getLogger("test.watch_monitor"),
        )
        try:
            added_kw, added_cat = await monitor.add_rules(
                "s1", keywords=["DeepSeek"], categories=["paper"]
            )
            self.assertEqual(added_kw, ["DeepSeek"])
            self.assertEqual(added_cat, ["paper"])
            self.assertEqual(monitor.cursor, "cur-0")
            await monitor.poll()
            send.assert_awaited_once()
            alert_text = send.call_args.args[1]
            self.assertNotIn("withdrawn", alert_text)
            self.assertIn("DeepSeek-R2 Released", alert_text)
            self.assertIn("New Benchmark Study", alert_text)
            self.assertEqual(monitor.cursor, "cur-2")
            self.assertNotIn("DeepSeek-R2", str(stored))

            # 409 snapshot_required re-bootstraps cursor without replaying old items.
            client.get_selected_changes.side_effect = AihotAPIError(
                409, "snapshot_required"
            )
            await monitor.poll()
            self.assertEqual(monitor.cursor, "cur-reset")
            self.assertEqual(send.await_count, 1)

            # Remove rules and restore from KV.
            restored = SelectedWatchMonitor(
                client,
                load_state=load,
                save_state=save,
                delete_state=delete,
                send=send,
                logger=logging.getLogger("test.watch_monitor"),
            )
            await restored.restore()
            self.assertEqual(restored.rules("s1"), (["DeepSeek"], ["paper"]))
            await restored.remove_rules("s1", keywords=["deepseek"])
            self.assertEqual(restored.rules("s1"), ([], ["paper"]))
            await restored.disable("s1")
            self.assertNotIn(WATCH_STATE_KV, stored)
            await restored.close()
        finally:
            await monitor.close()

    async def test_watch_retries_only_failed_session_after_restart(self):
        from unittest.mock import AsyncMock

        from astrbot_plugin_aihot.card_renderer import RenderedPage, card_pages
        from astrbot_plugin_aihot.client import AihotError
        from astrbot_plugin_aihot.watch_monitor import SelectedWatchMonitor

        client = AsyncMock()
        client.get_selected_snapshot.return_value = {
            "cursor": "start",
            "hasMore": False,
        }
        changes = [
            {"op": "upsert", "item": {"id": str(i), "title": f"DeepSeek {i}"}}
            for i in range(13)
        ]
        client.get_selected_changes.side_effect = lambda cursor, limit: {
            "cursor": "end",
            "hasMore": False,
            "changes": changes if cursor == "start" else [],
        }
        save = AsyncMock()

        async def render(card):
            result = []
            for page in card_pages(card):
                items = page["sections"][0]["items"]
                result.append(
                    RenderedPage(",".join(item["title"] for item in items), len(items))
                )
            return result

        received = {"ok": [], "offline": []}

        async def send(target, image):
            if target == "offline" and received[target] and not online:
                return False
            received[target].extend(image.image.split(","))
            return True

        online = False
        monitor = SelectedWatchMonitor(
            client,
            load_state=AsyncMock(),
            save_state=save,
            delete_state=AsyncMock(),
            send=send,
            render_cards=render,
            logger=self.logger,
        )
        self.monitors.append(monitor)
        for target in ("ok", "offline"):
            await monitor.add_rules(target, keywords=["DeepSeek"])
        with self.assertRaises(AihotError):
            await monitor.poll()
        await monitor.close()
        self.assertNotIn("DeepSeek 0", str(save.call_args.args[1]))
        monitor._load_state.return_value = save.call_args.args[1]
        online = True
        await monitor.restore()
        await monitor.poll()
        for titles in received.values():
            self.assertEqual(titles, [f"DeepSeek {i}" for i in range(13)])

    async def test_weekly_monthly_push_watch_command_and_card_render_with_fallback(
        self,
    ):
        from datetime import datetime, timedelta
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        from zoneinfo import ZoneInfo

        from astrbot.api.event import MessageEventResult
        from astrbot.api.event.filter import PermissionType, PermissionTypeFilter
        from astrbot.core.star.star_handler import star_handlers_registry
        from PIL import Image

        from astrbot_plugin_aihot.main import (
            MONTHLY_PUSH_TARGETS_KV,
            WEEKLY_PUSH_TARGETS_KV,
            AihotPlugin,
        )

        cron = _FakeCron()
        plugin = AihotPlugin(SimpleNamespace(cron_manager=cron), {"card_render": True})
        plugin.kv = {}

        async def put(k, v):
            plugin.kv[k] = v

        async def get(k, d=None):
            return plugin.kv.get(k, d)

        async def delete(k):
            plugin.kv.pop(k, None)

        plugin.put_kv_data, plugin.get_kv_data, plugin.delete_kv_data = put, get, delete
        sent_messages = []

        async def send_message(target, chain):
            sent_messages.append((target, chain))
            return True

        plugin.context.send_message = send_message
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        image = Path(temporary.name) / "card.jpg"
        Image.new("RGB", (1, 1)).save(image)
        plugin.html_render = AsyncMock(return_value=str(image))
        plugin._client.get_hot_topics = AsyncMock(
            return_value={"count": 1, "items": [{"rank": 1, "title": "Hot 1"}]}
        )
        last_week = datetime.now(ZoneInfo("Asia/Shanghai")) - timedelta(weeks=1)
        plugin._sleep = AsyncMock()
        plugin._client.get_latest_weekly = AsyncMock(
            side_effect=[
                {"report": {"week": "2000-W01"}},
                {
                    "report": {
                        "week": last_week.strftime("%G-W%V"),
                        "headline": "Weekly H",
                    }
                },
            ]
        )
        plugin._client.get_latest_monthly = AsyncMock(
            return_value={"report": {"month": "2026-12", "headline": "Monthly H"}}
        )
        plugin._client.get_selected_snapshot = AsyncMock(
            return_value={
                "schemaVersion": 1,
                "cursor": "c0",
                "items": [],
                "hasMore": False,
            }
        )

        handlers = star_handlers_registry.get_handlers_by_module_name(
            AihotPlugin.__module__
        )
        watch_handler = next(h for h in handlers if h.handler_name == "_aihot_watch")
        self.assertTrue(
            any(
                isinstance(f, PermissionTypeFilter)
                and f.permission_type == PermissionType.ADMIN
                for f in watch_handler.event_filters
            )
        )

        try:
            # Weekly & monthly push scheduling.
            on_reply = await plugin._aihot_push(
                _Event("tg:Group:1"), "on weekly monthly"
            )
            self.assertIn("每周周报推送", on_reply)
            self.assertIn("每月月报推送", on_reply)
            self.assertEqual(len(cron.added), 2)
            self.assertEqual(cron.added[0]["cron_expression"], "5 10 * * mon")
            self.assertEqual(cron.added[1]["cron_expression"], "35 10 1 * *")
            self.assertEqual(plugin.kv[WEEKLY_PUSH_TARGETS_KV], ["tg:Group:1"])
            self.assertEqual(plugin.kv[MONTHLY_PUSH_TARGETS_KV], ["tg:Group:1"])

            status = await plugin._aihot_push(_Event("tg:Group:1"), "status")
            self.assertIn("每周周报推送", status)
            self.assertIn("每月月报推送", status)

            # Card render on weekly push & interactive command.
            await plugin._run_weekly_push()
            plugin._sleep.assert_awaited_once()
            self.assertEqual(len(sent_messages), 1)
            self.assertTrue(
                any(type(c).__name__ == "Image" for c in sent_messages[0][1].chain)
            )
            hot_res = await plugin._aihot_hot(
                SimpleNamespace(
                    get_platform_name=lambda: "telegram",
                    image_result=lambda ref: f"IMAGE:{ref}",
                    plain_result=lambda text: f"TEXT:{text}",
                )
            )
            self.assertEqual(hot_res, f"IMAGE:{image}")

            # AstrBot can persist an HTTP error body as a .jpg instead of raising.
            plugin.config["image_render"] = True
            image.write_text("Service Unavailable")
            for error in (None, RuntimeError("render service down")):
                plugin.html_render.side_effect = error
                fallback_res = await plugin._aihot_hot(
                    SimpleNamespace(
                        get_platform_name=lambda: "telegram",
                        plain_result=lambda text: MessageEventResult().message(text),
                    )
                )
                self.assertTrue(
                    fallback_res.get_plain_text().startswith("AI HOT 热点榜")
                )
                self.assertIs(fallback_res.use_t2i_, False)

            # /aihot watch commands.
            watch_on = await plugin._aihot_watch(
                _Event("tg:Group:1"), """add DeepSeek "Claude Code" O'Reilly 论文"""
            )
            self.assertIn("动态雷达规则", watch_on)
            watch_status = await plugin._aihot_watch(_Event("tg:Group:1"), "status")
            self.assertIn("DeepSeek", watch_status)
            self.assertIn("Claude Code", watch_status)
            self.assertIn("O'Reilly", watch_status)
            self.assertIn("论文", watch_status)
            refused = await plugin._aihot_watch(_Event("tg:Group:1"), "clear all 论文")
            self.assertIn("clear all", refused)
            refused = await plugin._aihot_watch(
                _Event("tg:Group:1"), 'off "Claude Code"'
            )
            self.assertIn('watch remove "Claude Code"', refused)
            removed = await plugin._aihot_watch(
                _Event("tg:Group:1"), 'remove "Claude Code"'
            )
            self.assertIn("已移除", removed)
            watch_clear = await plugin._aihot_watch(_Event("tg:Group:1"), "clear all")
            self.assertIn("已关闭", watch_clear)

            # Unsubscribe weekly/monthly.
            off_reply = await plugin._aihot_push(_Event("tg:Group:1"), "off")
            self.assertIn("每周周报推送", off_reply)
            self.assertEqual(len(cron.deleted), 2)
        finally:
            await plugin.terminate()


if __name__ == "__main__":
    unittest.main()
