"""AI HOT AstrBot plugin.

The plugin uses AI HOT's anonymous, read-only REST API v1 and keeps all
AstrBot handler registration on :class:`AihotPlugin`.  Rendering lives in the
AstrBot-independent :mod:`formatter` module so it can be tested without a
running AstrBot process.
"""

from __future__ import annotations

import asyncio
import inspect
import math
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from astrbot.api import AstrBotConfig
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.event.filter import CustomFilter, PermissionType
from astrbot.api.star import Context, Star
from astrbot.core.star.filter.command import GreedyStr

from .client import (
    AihotAPIError,
    AihotClient,
    AihotDataError,
    AihotError,
    story_id_from_link,
)
from .formatter import (
    ATTR_TEXT,
    MAX_ITEMS_PER_REPLY,
    format_dailies_index,
    format_daily,
    format_hot_topics,
    format_items,
    format_latest_codex_reset,
    format_period_index,
    format_period_report,
    format_story,
)
from .reset_monitor import POLL_SECONDS, ResetMonitor

PUSH_JOB_ID = "aihot_daily_push"
PUSH_TARGETS_KV = "aihot_push_targets"
# Single-target key used by releases up to 1.0.3; migrated on start-up.
LEGACY_PUSH_TARGET_KV = "aihot_push_target"
DEFAULT_PUSH_TIME = "08:00"
DEFAULT_PUSH_TZ = "Asia/Shanghai"
POLL_MINUTES = POLL_SECONDS // 60
# Upper bound for a chat command waiting on AI HOT.  The shared request keeps
# honouring Retry-After in the background and fills the cache for later.
INTERACTIVE_TIMEOUT_SECONDS = 20.0
# The hot-topic board is a Top 10; small numbers in /aihot story are ranks.
HOT_BOARD_SIZE = 10
# Bound on remembered senders for the per-user command cooldown.
MAX_COOLDOWN_ENTRIES = 1024
# Adapters whose send_by_session only delivers in some scenes (AstrBot skips
# channel sends without a recently cached message ID).
PROACTIVE_LIMITED_PLATFORMS = frozenset({"qq_official", "qq_official_webhook"})
# Daily reports are dated on the Asia/Shanghai calendar and published around
# 08:00.  A push that fires before publication re-checks for a while before
# falling back to the newest report.
DAILY_TIMEZONE = "Asia/Shanghai"
PUSH_DAILY_RETRIES = 6
PUSH_DAILY_RETRY_SECONDS = 300


class _NotBareAihotFilter(CustomFilter):
    """Route only subcommands to the command group."""

    def filter(self, event: AstrMessageEvent, cfg: AstrBotConfig) -> bool:
        return event.message_str.strip() != "aihot"


class _BareAihotFilter(CustomFilter):
    """Match only a bare ``aihot`` invocation."""

    def filter(self, event: AstrMessageEvent, cfg: AstrBotConfig) -> bool:
        return event.is_at_or_wake_command and event.message_str.strip() == "aihot"


def _beijing_clock(moment: datetime | None) -> str:
    if moment is None:
        return "尚未完成"
    return moment.astimezone(ZoneInfo(DAILY_TIMEZONE)).strftime("%Y-%m-%d %H:%M")


def _help_text() -> str:
    return (
        "AI HOT 指令：\n"
        "· /aihot items [数量] 最新动态\n"
        "· /aihot hot 热点榜\n"
        "· /aihot daily [YYYY-MM-DD] 日报\n"
        "· /aihot dailies [数量] 日报索引\n"
        "· /aihot weekly [YYYY-Www] 周报\n"
        "· /aihot weeklies [数量] 周报索引\n"
        "· /aihot monthly [YYYY-MM] 月报\n"
        "· /aihot monthlies [数量] 月报索引\n"
        "· /aihot story <名次|publicId|链接> 事件详情\n"
        "· /aihot search <关键词> 关键词搜索\n"
        "· /aihot reset 最新 Codex 重置/发卡状态\n"
        "· /aihot resetwatch on/off/status/clear 重置监控（管理员）\n"
        "· /aihot push on/off/status/clear 实验性每日推送（管理员）\n"
        "\n推送需在目标会话执行 push on，可为多个会话分别开启；clear 清空全部。"
        f"\n重置监控每 {POLL_MINUTES} 分钟检查，可为多个会话分别开启，首次开启不推送历史。"
        "\n" + ATTR_TEXT
    )


class AihotPlugin(Star):
    """AI HOT command handlers and lifecycle."""

    # Register handlers on the plugin class.  AstrBot binds these functions to
    # the live instance when it activates the Star.
    @filter.command_group("aihot")
    def _aihot_group(self):
        """AI HOT command group."""

    _aihot_group.parent_group.add_custom_filter(_NotBareAihotFilter())

    @filter.custom_filter(_BareAihotFilter)
    async def _aihot_bare(self, event: AstrMessageEvent):
        return await self._aihot_help(event)

    @_aihot_group.command("help")
    async def _aihot_help(self, event: AstrMessageEvent):
        return event.plain_result(_help_text())

    @_aihot_group.command("items")
    async def _aihot_items(self, event: AstrMessageEvent, limit: int = 10):
        show = self._show_limit()
        # Fetch only what one reply can show; 0 still fails API validation.
        fetch = min(limit, show)
        return await self._run(
            event,
            lambda: self._client.get_items(limit=fetch),
            lambda data: format_items(
                data, show, requested=limit, show_links=self._show_links()
            ),
        )

    @_aihot_group.command("hot")
    async def _aihot_hot(self, event: AstrMessageEvent):
        return await self._run(
            event, self._client.get_hot_topics, self._renderer(format_hot_topics)
        )

    @_aihot_group.command("daily")
    async def _aihot_daily(self, event: AstrMessageEvent, date: str = ""):
        return await self._run(
            event,
            lambda: (
                self._client.get_daily(date)
                if date
                else self._client.get_latest_daily()
            ),
            self._renderer(format_daily),
        )

    @_aihot_group.command("dailies")
    async def _aihot_dailies(self, event: AstrMessageEvent, limit: int = 10):
        return await self._run(
            event,
            lambda: self._client.get_dailies(limit=limit),
            self._renderer(format_dailies_index),
        )

    @_aihot_group.command("weekly")
    async def _aihot_weekly(self, event: AstrMessageEvent, week: str = ""):
        return await self._run(
            event,
            lambda: (
                self._client.get_weekly(week)
                if week
                else self._client.get_latest_weekly()
            ),
            self._renderer(format_period_report, kind="周报", period_key="week"),
        )

    @_aihot_group.command("weeklies")
    async def _aihot_weeklies(self, event: AstrMessageEvent, limit: int = 12):
        return await self._run(
            event,
            lambda: self._client.get_weeklies(limit=limit),
            self._renderer(format_period_index, kind="周报", period_key="week"),
        )

    @_aihot_group.command("monthly")
    async def _aihot_monthly(self, event: AstrMessageEvent, month: str = ""):
        return await self._run(
            event,
            lambda: (
                self._client.get_monthly(month)
                if month
                else self._client.get_latest_monthly()
            ),
            self._renderer(format_period_report, kind="月报", period_key="month"),
        )

    @_aihot_group.command("monthlies")
    async def _aihot_monthlies(self, event: AstrMessageEvent, limit: int = 12):
        return await self._run(
            event,
            lambda: self._client.get_monthlies(limit=limit),
            self._renderer(format_period_index, kind="月报", period_key="month"),
        )

    @_aihot_group.command("story")
    async def _aihot_story(self, event: AstrMessageEvent, public_id: GreedyStr):
        async def fetch():
            return await self._client.get_story(await self._resolve_story_id(public_id))

        return await self._run(event, fetch, self._renderer(format_story))

    async def _resolve_story_id(self, arg: str) -> str:
        """Accept a publicId, a hot-board rank (1-10) or a story page link."""

        arg = str(arg or "").strip()
        if arg.isdigit() and 1 <= int(arg) <= HOT_BOARD_SIZE:
            rank = int(arg)
            hot = await self._client.get_hot_topics()
            items = hot.get("items")
            for topic in items if isinstance(items, list) else []:
                if not isinstance(topic, dict) or topic.get("rank") != rank:
                    continue
                links = topic.get("links")
                link = links.get("story") if isinstance(links, dict) else None
                if not link:
                    raise ValueError(f"热点榜第 {rank} 名暂无事件详情")
                return story_id_from_link(str(link))
            raise ValueError(f"热点榜当前没有第 {rank} 名")
        if arg.startswith(("http://", "https://")):
            return story_id_from_link(arg)
        return arg

    @_aihot_group.command("search")
    async def _aihot_search(self, event: AstrMessageEvent, keyword: GreedyStr):
        show = self._show_limit()

        def _search_formatter(data: dict) -> str:
            if not (data.get("items") or []):
                return f"AI HOT：没有找到与“{keyword}”相关的动态。"
            return format_items(
                data, show, title=f"搜索“{keyword}”", show_links=self._show_links()
            )

        return await self._run(
            event,
            lambda: self._client.get_items(q=keyword, mode="all", limit=show),
            _search_formatter,
        )

    @_aihot_group.command("push")
    @filter.permission_type(PermissionType.ADMIN)
    async def _aihot_push(self, event: AstrMessageEvent, action: str = "status"):
        target = str(getattr(event, "unified_msg_origin", "") or "").strip()
        if action == "status":
            return event.plain_result(self._push_status_text(target))
        if action == "on":
            return event.plain_result(await self._push_on(event, target))
        if action == "off":
            return event.plain_result(await self._push_off(target))
        if action == "clear":
            return event.plain_result(await self._push_clear())
        return event.plain_result(
            "用法：/aihot push on 为本会话开启每日推送；off 关闭本会话；"
            "status 查看状态；clear 清空所有推送会话。"
        )

    def _push_status_text(self, target: str) -> str:
        if not self._push_targets:
            return "AI HOT 每日推送：未开启。"
        hh, mm, tz = self._push_schedule()
        here = "已订阅" if target in self._push_targets else "未订阅"
        return (
            f"AI HOT 每日推送：已开启，共 {len(self._push_targets)} 个会话，"
            f"本会话{here}；每天 {hh:02d}:{mm:02d}（{tz}）推送。"
        )

    async def _push_on(self, event: AstrMessageEvent, target: str) -> str:
        if not target:
            return "开启推送失败：当前会话没有可保存的目标。"
        if self._push_job_id is None and not await self._schedule_push():
            return "开启推送失败：无法访问定时调度器。"
        if target not in self._push_targets:
            self._push_targets = [*self._push_targets, target]
            await self.put_kv_data(PUSH_TARGETS_KV, self._push_targets)
        if not self.config.get("push_enable", False):
            self.config["push_enable"] = True
            await self._save_config()
        hh, mm, tz = self._push_schedule()
        return (
            f"已为本会话开启 AI HOT 每日推送，每天 {hh:02d}:{mm:02d}（{tz}）推送；"
            f"当前共 {len(self._push_targets)} 个推送会话。"
            + self._proactive_note(event)
        )

    async def _push_off(self, target: str) -> str:
        if target not in self._push_targets:
            return "本会话未开启 AI HOT 每日推送。"
        remaining = [t for t in self._push_targets if t != target]
        if not remaining:
            return await self._push_clear()
        self._push_targets = remaining
        await self.put_kv_data(PUSH_TARGETS_KV, remaining)
        return f"已关闭本会话的 AI HOT 每日推送，仍有 {len(remaining)} 个会话在推送。"

    async def _push_clear(self) -> str:
        if not await self._unschedule_push():
            return "关闭推送失败：定时任务仍保留，未修改配置。"
        self._push_targets = []
        await self.delete_kv_data(PUSH_TARGETS_KV)
        self.config["push_enable"] = False
        await self._save_config()
        return "已关闭 AI HOT 每日推送。"

    async def _load_push_targets(self) -> list[str]:
        """Load push targets, migrating the single-target key of 1.0.x."""

        stored = await self.get_kv_data(PUSH_TARGETS_KV, None)
        if stored is None:
            legacy = await self.get_kv_data(LEGACY_PUSH_TARGET_KV, None)
            if isinstance(legacy, str) and legacy.strip():
                stored = [legacy.strip()]
                await self.put_kv_data(PUSH_TARGETS_KV, stored)
                await self.delete_kv_data(LEGACY_PUSH_TARGET_KV)
        if not isinstance(stored, list):
            return []
        targets: list[str] = []
        for target in stored:
            if isinstance(target, str) and target.strip() and target not in targets:
                targets.append(target)
        return targets

    @_aihot_group.command("reset")
    async def _aihot_reset(self, event: AstrMessageEvent):
        return await self._run(
            event,
            self._client.get_codex_resets,
            self._renderer(format_latest_codex_reset),
        )

    @_aihot_group.command("resetwatch")
    @filter.permission_type(PermissionType.ADMIN)
    async def _aihot_resetwatch(self, event: AstrMessageEvent, action: str = "status"):
        target = str(getattr(event, "unified_msg_origin", "") or "").strip()
        if action == "status":
            return event.plain_result(self._resetwatch_status_text(target))
        if action not in ("on", "off", "clear"):
            return event.plain_result(
                "用法：/aihot resetwatch on/off/status/clear（clear 清空所有会话）"
            )
        try:
            if action == "clear":
                await self._reset_monitor.disable()
                return event.plain_result("已关闭 AI HOT 重置监控（所有会话）。")
            if not target:
                return event.plain_result("操作失败：当前会话没有可保存的目标。")
            if action == "off":
                if not await self._reset_monitor.disable(target):
                    return event.plain_result("本会话未开启 AI HOT 重置监控。")
                return event.plain_result("已关闭本会话的 AI HOT 重置监控。")
            added = await asyncio.wait_for(
                self._reset_monitor.enable(target), INTERACTIVE_TIMEOUT_SECONDS
            )
        except TimeoutError:
            return event.plain_result(self._busy_text())
        except AihotError as exc:
            return event.plain_result(self._error_text(exc))
        except Exception:
            self.logger.exception("AI HOT reset watch configuration failed.")
            return event.plain_result("重置监控设置失败，请查看插件日志后重试。")
        if not added:
            return event.plain_result("本会话已开启 AI HOT 重置监控。")
        return event.plain_result(
            f"已为本会话开启 AI HOT 重置监控，每 {POLL_MINUTES} 分钟检查；"
            "首次开启不推送历史记录。" + self._proactive_note(event)
        )

    def _resetwatch_status_text(self, target: str) -> str:
        monitor = self._reset_monitor
        targets = monitor.targets
        if not targets:
            return "AI HOT 重置监控：未开启。"
        here = "已订阅" if target in targets else "未订阅"
        lines = [
            (
                f"AI HOT 重置监控：已开启，共 {len(targets)} 个会话，本会话{here}；"
                f"每 {POLL_MINUTES} 分钟检查。"
            ),
            "上次成功检查：" + _beijing_clock(monitor.last_success_at),
        ]
        if monitor.last_error and (
            monitor.last_success_at is None
            or monitor.last_error_at > monitor.last_success_at
        ):
            lines.append(
                f"最近一次检查失败（{_beijing_clock(monitor.last_error_at)}）："
                f"{monitor.last_error}"
            )
        return "\n".join(lines)

    # ------------------------------------------------------------ LLM tools
    # Tool results are returned to the model, which summarises them for the
    # user; the same renderers keep attribution and length bounds.

    @filter.llm_tool(name="aihot_search_news")
    async def _llm_search_news(self, event: AstrMessageEvent, query: str) -> str:
        """搜索 AI HOT 最近 7 天的 AI 行业动态。用户询问某家 AI 公司、模型、产品或技术话题的最新消息时调用。

        Args:
            query(string): 搜索关键词，2–200 个字符，例如公司名、模型名或话题
        """

        show = self._show_limit()
        return await self._fetch_text(
            lambda: self._client.get_items(q=query, mode="all", limit=show),
            lambda data: format_items(
                data, show, title=f"搜索“{query}”", show_links=self._show_links()
            ),
        )

    @filter.llm_tool(name="aihot_latest_daily")
    async def _llm_latest_daily(self, event: AstrMessageEvent) -> str:
        """获取 AI HOT 最新一期 AI 日报。用户想了解今天或最近的 AI 行业要闻时调用。"""

        return await self._fetch_text(
            self._client.get_latest_daily, self._renderer(format_daily)
        )

    @filter.llm_tool(name="aihot_hot_topics")
    async def _llm_hot_topics(self, event: AstrMessageEvent) -> str:
        """获取 AI HOT 当前多来源 AI 热点榜 Top 10。用户询问现在 AI 圈最热的话题时调用。"""

        return await self._fetch_text(
            self._client.get_hot_topics, self._renderer(format_hot_topics)
        )

    def __init__(self, context: Context, config: AstrBotConfig | None = None) -> None:
        super().__init__(context)
        self.config = config if config is not None else AstrBotConfig()
        self._client = AihotClient(logger=self.logger)
        self._reset_monitor = self._make_reset_monitor()
        self._push_targets: list[str] = []
        self._push_job_id: str | None = None
        self._sleep = asyncio.sleep
        self._clock = time.monotonic
        self._last_query_at: dict[str, float] = {}

    async def initialize(self) -> None:
        """Restore reset watch and a valid scheduled push."""

        if self._client.closed:
            # Re-activation after terminate() needs a fresh HTTP client.
            self._client = AihotClient(logger=self.logger)
            self._reset_monitor = self._make_reset_monitor()
        await self._reset_monitor.restore()
        self._push_targets = await self._load_push_targets()
        if not self.config.get("push_enable", False):
            return
        if not self._push_targets:
            self.logger.warning(
                "AI HOT push_enable is true but no target session is stored; disabling push."
            )
            self.config["push_enable"] = False
            await self._save_config()
            return
        if not await self._schedule_push():
            self.logger.warning("AI HOT push could not be restored; disabling push.")
            self.config["push_enable"] = False
            await self._save_config()

    async def terminate(self) -> None:
        await self._reset_monitor.close()
        if not await self._unschedule_push():
            self.logger.error("AI HOT push cleanup failed during plugin termination.")
        await self._client.close()

    def _make_reset_monitor(self) -> ResetMonitor:
        return ResetMonitor(
            self._client,
            load_state=lambda key, default: self.get_kv_data(key, default),
            save_state=lambda key, value: self.put_kv_data(key, value),
            delete_state=lambda key: self.delete_kv_data(key),
            send=self._send_reset_notification,
            logger=self.logger,
            show_links=self._show_links,
        )

    async def _send_reset_notification(self, target: str, text: str) -> bool:
        return await self.context.send_message(target, MessageChain().message(text))

    # ----------------------------------------------------------------- push

    async def _schedule_push(self) -> bool:
        """Schedule the daily job through CronJobManager's public API.

        One job delivers to every stored target, so adding or removing a
        target never needs rescheduling.
        """

        hh, mm, tz = self._push_schedule()
        cron = getattr(self.context, "cron_manager", None)
        add_basic_job = getattr(cron, "add_basic_job", None)
        if not callable(add_basic_job):
            self.logger.error("AI HOT push scheduling API is unavailable.")
            return False
        old_job_id = self._push_job_id
        try:
            job_result = add_basic_job(
                name=PUSH_JOB_ID,
                cron_expression=f"{mm} {hh} * * *",
                handler=self._run_push,
                description="AI HOT experimental daily push",
                timezone=tz,
                persistent=False,
            )
            job = await job_result if inspect.isawaitable(job_result) else job_result
        except Exception as exc:  # noqa: BLE001
            self.logger.error("AI HOT push scheduling failed: %s", exc)
            return False
        new_job_id = getattr(job, "job_id", None)
        if not new_job_id:
            self.logger.error("AI HOT push scheduler returned no job id.")
            return False

        if old_job_id and old_job_id != new_job_id:
            delete_job = getattr(cron, "delete_job", None)
            if not callable(delete_job):
                self.logger.error("AI HOT push cleanup API is unavailable.")
                await self._rollback_new_job(cron, new_job_id)
                return False
            try:
                result = delete_job(old_job_id)
                if inspect.isawaitable(result):
                    await result
            except Exception as exc:  # noqa: BLE001
                self.logger.error("AI HOT old push job cleanup failed: %s", exc)
                await self._rollback_new_job(cron, new_job_id)
                return False

        self._push_job_id = new_job_id
        self.logger.info("AI HOT scheduled daily push at %02d:%02d (%s).", hh, mm, tz)
        return True

    async def _rollback_new_job(self, cron, job_id: str) -> None:
        delete_job = getattr(cron, "delete_job", None)
        if not callable(delete_job):
            return
        try:
            result = delete_job(job_id)
            if inspect.isawaitable(result):
                await result
        except Exception as exc:  # noqa: BLE001
            self.logger.error("AI HOT new push job rollback failed: %s", exc)

    async def _unschedule_push(self) -> bool:
        cron = getattr(self.context, "cron_manager", None)
        if not self._push_job_id:
            return True
        delete_job = getattr(cron, "delete_job", None)
        if not callable(delete_job):
            self.logger.error("AI HOT push cleanup API is unavailable.")
            return False
        try:
            result = delete_job(self._push_job_id)
            if inspect.isawaitable(result):
                await result
        except Exception as exc:  # noqa: BLE001
            self.logger.error("AI HOT push cleanup failed: %s", exc)
            return False
        self._push_job_id = None
        return True

    async def _run_push(self) -> None:
        if not self._push_targets:
            self.logger.warning("AI HOT push: no target session, skipped.")
            return
        chain = await self._build_push_message()
        if chain is None:
            self.logger.warning("AI HOT push: nothing to send, skipped.")
            return
        # Snapshot targets: a command may edit the list while delivering.
        for target in list(self._push_targets):
            try:
                delivered = await self.context.send_message(target, chain)
            except Exception as exc:  # noqa: BLE001 - never break scheduler loop
                self.logger.error("AI HOT push to %s failed: %s", target, exc)
                continue
            if delivered is False:
                self.logger.warning(
                    "AI HOT push: no running platform matches target %s.", target
                )

    async def _fetch_push_daily(self) -> tuple[dict | None, bool]:
        """Return today's report, or the newest one once retries run out.

        The second value tells whether the report is dated today.
        """

        today = datetime.now(ZoneInfo(DAILY_TIMEZONE)).date().isoformat()
        for attempt in range(PUSH_DAILY_RETRIES + 1):
            try:
                index = await self._client.get_dailies(limit=1)
                entries = index.get("items")
                newest = entries[0] if isinstance(entries, list) and entries else {}
                if isinstance(newest, dict) and newest.get("date") == today:
                    # A dated URL is stable, unlike /dailies/latest.
                    return await self._client.get_daily(today), True
            except AihotError as exc:
                self.logger.warning("AI HOT push: daily index unavailable: %s", exc)
            if attempt < PUSH_DAILY_RETRIES:
                await self._sleep(PUSH_DAILY_RETRY_SECONDS)
        self.logger.warning(
            "AI HOT push: today's daily (%s) is not published; using the newest.",
            today,
        )
        try:
            return await self._client.get_latest_daily(), False
        except AihotError as exc:
            self.logger.warning("AI HOT push: latest daily unavailable: %s", exc)
            return None, False

    async def _build_push_message(self) -> MessageChain | None:
        parts: list[str] = []
        daily, is_today = await self._fetch_push_daily()
        if daily is not None:
            text = format_daily(daily, show_links=self._show_links())
            if not is_today:
                text = "今日日报暂未发布，以下为最近一期。\n\n" + text
            parts.append(text)
        if self.config.get("push_include_hot", True):
            try:
                hot = await self._client.get_hot_topics()
                parts.append(format_hot_topics(hot, show_links=self._show_links()))
            except AihotError as exc:
                self.logger.warning("AI HOT push: hot topics unavailable: %s", exc)
        if not parts:
            return None
        return MessageChain().message("\n\n".join(parts))

    # ----------------------------------------------------------------- utils

    async def _run(self, event, coro_factory, formatter):
        """Run an API call with shared user-facing error handling."""

        wait = self._cooldown_remaining(event)
        if wait > 0:
            return event.plain_result(f"操作太频繁，请 {math.ceil(wait)} 秒后再试。")
        result = event.plain_result(await self._fetch_text(coro_factory, formatter))
        use_t2i = getattr(result, "use_t2i", None)
        if self.config.get("image_render", False) and callable(use_t2i):
            # AstrBot renders only replies above its t2i_word_threshold.
            use_t2i(True)
        return result

    async def _fetch_text(self, coro_factory, formatter) -> str:
        """Fetch and render; every failure becomes a short Chinese message."""

        try:
            data = await asyncio.wait_for(coro_factory(), INTERACTIVE_TIMEOUT_SECONDS)
        except TimeoutError:
            return self._busy_text()
        except ValueError as exc:
            return f"参数有误：{exc}"
        except AihotError as exc:
            return self._error_text(exc)
        except Exception:
            # Never surface a traceback to the chat.
            self.logger.exception("AI HOT request crashed.")
            return "AI HOT 暂时无法访问，请稍后再试。"
        try:
            return formatter(data)
        except Exception:
            # An unexpected payload shape must not break the command.
            self.logger.exception("AI HOT reply rendering failed.")
            return "AI HOT 返回的数据格式异常，暂时无法展示。"

    def _cooldown_remaining(self, event) -> float:
        """Per-user cooldown for query commands; admins are exempt.

        Records the attempt when allowed, so the window starts at each
        accepted command.
        """

        try:
            cooldown = max(0.0, float(self.config.get("user_cooldown_seconds", 5)))
        except (TypeError, ValueError):
            cooldown = 5.0
        get_sender = getattr(event, "get_sender_id", None)
        if cooldown == 0 or not callable(get_sender):
            return 0.0
        is_admin = getattr(event, "is_admin", None)
        if callable(is_admin) and is_admin():
            return 0.0
        sender = f"{getattr(event, 'unified_msg_origin', '')}|{get_sender()}"
        now = self._clock()
        last = self._last_query_at.get(sender)
        if last is not None and now - last < cooldown:
            return cooldown - (now - last)
        self._last_query_at[sender] = now
        if len(self._last_query_at) > MAX_COOLDOWN_ENTRIES:
            self._last_query_at = {
                key: at
                for key, at in self._last_query_at.items()
                if now - at < cooldown
            }
        return 0.0

    def _show_links(self) -> bool:
        return bool(self.config.get("show_links", True))

    def _renderer(self, func, *args, **kwargs):
        """Bind display options from config to one formatter."""

        return lambda data: func(data, *args, **kwargs, show_links=self._show_links())

    @staticmethod
    def _proactive_note(event) -> str:
        """Explain QQ official proactive-message limits when enabling delivery."""

        get_platform = getattr(event, "get_platform_name", None)
        platform = get_platform() if callable(get_platform) else ""
        if platform not in PROACTIVE_LIMITED_PLATFORMS:
            return ""
        return (
            "\n提示：QQ 官方平台对主动消息有频次和场景限制；频道场景需要近期有消息互动，"
            "否则 AstrBot 会跳过发送。"
        )

    async def _save_config(self) -> None:
        save = getattr(self.config, "save_config_async", None)
        if callable(save):
            result = save()
            if inspect.isawaitable(result):
                await result

    def _show_limit(self) -> int:
        return min(self._int_config("items_show_limit", 10), MAX_ITEMS_PER_REPLY)

    def _int_config(self, key: str, default: int) -> int:
        try:
            return max(1, int(self.config.get(key, default)))
        except (TypeError, ValueError):
            return default

    def _push_schedule(self) -> tuple[int, int, str]:
        """Resolve push time and timezone from config with safe fallbacks."""

        hh, mm = self._parse_push_time(self.config.get("push_time", DEFAULT_PUSH_TIME))
        tz = self.config.get("push_timezone", DEFAULT_PUSH_TZ)
        try:
            ZoneInfo(tz)
        except (KeyError, TypeError, ValueError):
            self.logger.warning(
                "AI HOT invalid push_timezone %r; falling back to %s.",
                tz,
                DEFAULT_PUSH_TZ,
            )
            tz = DEFAULT_PUSH_TZ
        return hh, mm, tz

    @staticmethod
    def _parse_push_time(raw: str) -> tuple[int, int]:
        try:
            hh, mm = str(raw).split(":")
            hour, minute = int(hh), int(mm)
            if not (0 <= hour <= 23 and 0 <= minute <= 59):
                raise ValueError
        except (TypeError, ValueError):
            hour, minute = 8, 0
        return hour, minute

    def _busy_text(self) -> str:
        remaining = self._client.backoff_remaining()
        if remaining > 0:
            return f"AI HOT 正在限流，请约 {math.ceil(remaining)} 秒后再试。"
        return "AI HOT 响应超时，请稍后再试。"

    def _error_text(self, exc: AihotError) -> str:
        """Map a client error to a short Chinese reply; details go to the log."""

        self.logger.warning("AI HOT request failed: %s", exc)
        if isinstance(exc, AihotAPIError):
            suffix = f"（requestId：{exc.request_id}）" if exc.request_id else ""
            if exc.status == 404:
                text = "AI HOT 未找到对应内容，请检查 ID 或日期。"
            elif exc.status == 429:
                text = self._busy_text().replace("响应超时", "请求过于频繁")
            elif exc.status >= 500:
                text = "AI HOT 服务暂时不可用，请稍后再试。"
            else:
                text = f"AI HOT 未接受这次请求（{exc.code}），请检查参数。"
            return text + suffix
        if isinstance(exc, AihotDataError):
            return "AI HOT 返回的数据格式异常，暂时无法展示。"
        return "AI HOT 暂时无法访问，请稍后再试。"
