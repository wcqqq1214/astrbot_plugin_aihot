"""AI HOT AstrBot plugin.

The plugin uses AI HOT's anonymous, read-only REST API v1 and keeps all
AstrBot handler registration on :class:`AihotPlugin`.  Rendering lives in the
AstrBot-independent :mod:`formatter` module so it can be tested without a
running AstrBot process.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import math
import re
import shlex
import time
from collections import OrderedDict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from astrbot.api import AstrBotConfig
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.event.filter import CustomFilter, PermissionType
from astrbot.api.star import Context, Star
from astrbot.core.star.filter.command import GreedyStr

from .card_renderer import (
    CARD_RENDER_OPTIONS,
    CARD_TEMPLATE_HTML,
    RenderedPage,
    build_all_resets_card,
    build_daily_card,
    build_hot_topics_card,
    build_items_card,
    build_period_card,
    build_reset_card,
    build_story_card,
    card_pages,
)
from .client import (
    HOURLY_LIMIT_STATUSES,
    RESET_PROVIDER_ORDER,
    RESET_PROVIDERS,
    AihotAPIError,
    AihotClient,
    AihotDataError,
    AihotError,
    normalize_reset_provider,
    story_id_from_link,
)
from .formatter import (
    ATTR_TEXT,
    ATTR_TEXT_NO_LINK,
    CATEGORY_LABELS,
    MAX_ITEMS_PER_REPLY,
    MAX_MESSAGE_CHARS,
    format_all_latest_resets,
    format_dailies_index,
    format_daily,
    format_hot_topics,
    format_items,
    format_latest_reset,
    format_links,
    format_period_index,
    format_period_report,
    format_story,
    split_message,
)
from .reset_monitor import POLL_SECONDS, ResetMonitor
from .watch_monitor import WATCH_POLL_SECONDS, SelectedWatchMonitor

PUSH_JOB_ID = "aihot_daily_push"
PUSH_TARGETS_KV = "aihot_push_targets"
WEEKLY_PUSH_JOB_ID = "aihot_weekly_push"
WEEKLY_PUSH_TARGETS_KV = "aihot_weekly_push_targets"
MONTHLY_PUSH_JOB_ID = "aihot_monthly_push"
MONTHLY_PUSH_TARGETS_KV = "aihot_monthly_push_targets"
# Single-target key used by releases up to 1.0.3; migrated on start-up.
LEGACY_PUSH_TARGET_KV = "aihot_push_target"
DEFAULT_PUSH_TIME = "08:00"
DEFAULT_PUSH_TZ = "Asia/Shanghai"
POLL_MINUTES = POLL_SECONDS // 60
WATCH_POLL_MINUTES = WATCH_POLL_SECONDS // 60
# Upper bound for a chat command waiting on AI HOT.  The shared request keeps
# honouring Retry-After in the background and fills the cache for later.
INTERACTIVE_TIMEOUT_SECONDS = 20.0
# The hot-topic board is a Top 10; small numbers in /aihot story are ranks.
HOT_BOARD_SIZE = 10
HOT_BOARD_TTL_SECONDS = 10 * 60
# Bound on remembered senders for the per-user command cooldown.
MAX_COOLDOWN_ENTRIES = 1024
MAX_CARD_REPLIES = 128
# Adapters whose send_by_session only delivers in some scenes (AstrBot skips
# channel sends without a recently cached message ID).
PROACTIVE_LIMITED_PLATFORMS = frozenset({"qq_official", "qq_official_webhook"})
LINK_RESTRICTED_PLATFORMS = PROACTIVE_LIMITED_PLATFORMS
PLATFORM_MESSAGE_LIMITS: dict[str, int] = {
    "discord": 1900,
    "telegram": 3900,
    "qq_official": 3800,
    "qq_official_webhook": 3800,
    "wecom": 2000,
    "wecom_ai_bot": 2000,
    "dingtalk": 3800,
}

_ITEMS_CATEGORY_ALIASES: dict[str, str] = {
    "ai-models": "ai-models",
    "model": "ai-models",
    "models": "ai-models",
    "模型": "ai-models",
    "ai-products": "ai-products",
    "product": "ai-products",
    "products": "ai-products",
    "产品": "ai-products",
    "industry": "industry",
    "产业": "industry",
    "行业": "industry",
    "paper": "paper",
    "papers": "paper",
    "论文": "paper",
    "tip": "tip",
    "tips": "tip",
    "技巧": "tip",
    "opinion": "opinion",
    "opinions": "opinion",
    "观点": "opinion",
}
_DAY_MINUTES = 24 * 60
_MAX_WINDOW_MINUTES = 7 * _DAY_MINUTES
_WINDOW_MINUTES = {"m": 1, "h": 60, "d": _DAY_MINUTES}
# Recognize mistyped durations without treating terms like 3D or 5G as windows.
_WINDOW_TOKEN = re.compile(r"[+-]?\d+(?:\.\d+)?[mhdwsMH]")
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


def _reader_key(event: AstrMessageEvent) -> tuple[str, str] | None:
    get_sender = getattr(event, "get_sender_id", None)
    if not get_sender:
        return None
    return event.unified_msg_origin, get_sender()


def _parse_items_args(raw: object) -> tuple[int, str | None, str]:
    """Parse count, category and rolling window in any order."""

    limit: int | None = None
    category: str | None = None
    window: str | None = None
    for token in str(raw if raw is not None else "").split():
        lower = token.lower()
        if lower.lstrip("+-").isdigit():
            if limit is not None:
                raise ValueError("只能指定一个数量参数")
            limit = int(lower)
        elif lower in _ITEMS_CATEGORY_ALIASES:
            if category is not None:
                raise ValueError("只能指定一个分类参数")
            category = _ITEMS_CATEGORY_ALIASES[lower]
        elif _WINDOW_TOKEN.fullmatch(token):
            if window is not None:
                raise ValueError("只能指定一个时间窗口")
            window = token
        else:
            raise ValueError(
                f"无法识别的筛选参数“{token}”；"
                "分类可选：模型/产品/产业/论文/技巧/观点。"
                "时间窗口仅支持 m、h、d，例如 30m、5h、3d，最长 7d。"
            )
    return (10 if limit is None else limit), category, window or "7d"


def _subscription_args(command: str, raw: str) -> tuple[str, str]:
    """Require an explicit global scope before clearing any subscription."""
    action, _, args = raw.strip().partition(" ")
    action = action.lower() or "status"
    args = args.strip()
    if action == "clear" and args.lower() != "all":
        raise ValueError(
            f"仅关闭本会话请用 /aihot {command} off。"
            f"清空所有会话请用 /aihot {command} clear all。"
        )
    return action, args


def _parse_reset_providers(
    tokens: list[str], *, default_all_on_empty: bool = False
) -> list[str] | None:
    """Parse reset provider arguments; returns None when empty and unrestricted."""

    if not tokens:
        return None if default_all_on_empty else ["codex"]
    selected: set[str] = set()
    for token in tokens:
        if token.strip().lower() == "all":
            return list(RESET_PROVIDER_ORDER)
        selected.add(normalize_reset_provider(token))
    return [provider for provider in RESET_PROVIDER_ORDER if provider in selected]


def _provider_names(providers: list[str]) -> str:
    return "、".join(RESET_PROVIDERS[p]["name"] for p in providers)


_PUSH_KIND_ORDER = ("daily", "weekly", "monthly")
_PUSH_KIND_LABELS = {
    "daily": "每日推送",
    "weekly": "每周周报推送",
    "monthly": "每月月报推送",
}
_PUSH_KIND_ALIASES: dict[str, str] = {
    "daily": "daily",
    "day": "daily",
    "日报": "daily",
    "每日": "daily",
    "weekly": "weekly",
    "week": "weekly",
    "周报": "weekly",
    "每周": "weekly",
    "monthly": "monthly",
    "month": "monthly",
    "月报": "monthly",
    "每月": "monthly",
}


def _parse_push_kinds(
    tokens: list[str], *, default: list[str] | None
) -> list[str] | None:
    if not tokens:
        return default
    selected: set[str] = set()
    for token in tokens:
        lower = token.strip().lower()
        if lower in ("all", "全部"):
            return list(_PUSH_KIND_ORDER)
        kind = _PUSH_KIND_ALIASES.get(lower)
        if kind is None:
            raise ValueError(
                "不支持的推送类型，可选：daily（日报）、weekly（周报）、monthly（月报）、all"
            )
        selected.add(kind)
    return [k for k in _PUSH_KIND_ORDER if k in selected]


def _parse_watch_rules(raw: str) -> tuple[list[str], list[str]]:
    lexer = shlex.shlex(raw.replace("“", '"').replace("”", '"'), posix=True)
    lexer.whitespace_split = True
    lexer.quotes = '"'
    lexer.commenters = lexer.escape = ""
    try:
        tokens = list(lexer)
    except ValueError as exc:
        raise ValueError('请用成对的双引号包住短语，例如 "Claude Code"') from exc
    keywords: list[str] = []
    categories: list[str] = []
    for raw_token in tokens:
        token = raw_token.strip()
        if not token:
            continue
        lower = token.lower()
        if lower.startswith(("category:", "cat:", "分类:", "分类：")):
            cat_raw = token.split(":", 1)[-1].split("：", 1)[-1].strip().lower()
            cat = _ITEMS_CATEGORY_ALIASES.get(cat_raw)
            if cat is None:
                raise ValueError(
                    f"无法识别的分类“{cat_raw}”，可选：模型/产品/产业/论文/技巧/观点"
                )
            if cat not in categories:
                categories.append(cat)
        elif lower.startswith(("kw:", "keyword:", "关键词:", "关键词：")):
            kw = token.split(":", 1)[-1].split("：", 1)[-1].strip()
            if kw:
                keywords.append(kw)
        elif lower in _ITEMS_CATEGORY_ALIASES:
            cat = _ITEMS_CATEGORY_ALIASES[lower]
            if cat not in categories:
                categories.append(cat)
        else:
            keywords.append(token)
    return keywords, categories


def _help_text(show_links: bool = True, card_render: bool = False) -> str:
    links = ""
    if show_links:
        links = (
            "\n【原文链接】\n"
            "/aihot link <热榜名次|重置平台>\n"
            "/aihot link <daily|weekly|monthly> [刊期]\n"
            "/aihot link story <名次|事件 ID>\n"
        )
        if card_render:
            links += (
                "/aihot link items [序号] 或 /aihot link search [序号]，默认第 1 条\n"
                "/aihot link story 查看最近事件卡片的报道\n"
            )
    return (
        "【动态与热点】\n"
        "/aihot items [分类] [时间窗口] [数量] 精选动态\n"
        "/aihot search [时间窗口] <关键词> 搜索全部动态\n"
        "窗口从 1m 到 7d，默认 7d，例如 30m、5h、3d\n"
        "分类可选模型、产品、产业、论文、技巧、观点\n"
        "/aihot hot 热点榜\n"
        "/aihot story <名次|事件 ID|链接> 事件详情\n"
        f"/aihot reset [{'|'.join(RESET_PROVIDER_ORDER)}|all] 重置状态\n"
        "\n【报告与索引】\n"
        "/aihot daily [YYYY-MM-DD] 日报\n"
        "/aihot weekly [YYYY-Www] 周报\n"
        "/aihot monthly [YYYY-MM] 月报\n"
        "/aihot dailies [数量] 日报索引\n"
        "/aihot weeklies [数量] 周报索引\n"
        "/aihot monthlies [数量] 月报索引\n"
        f"{links}"
        "\n【订阅管理 · 管理员】\n"
        "/aihot push on/off [daily|weekly|monthly|all] 定时推送\n"
        f"/aihot resetwatch on/off [源...|all] 重置监控，每 {POLL_MINUTES} 分钟检查\n"
        f"/aihot watch add/remove <关键词|分类...> 动态雷达，每 {WATCH_POLL_MINUTES} 分钟检查\n"
        '短语加双引号，例如 /aihot watch add "Claude Code"\n'
        "三类订阅均可用 status 查看、off 关闭本会话。\n"
        "clear all 会清空该类订阅的所有会话。\n"
        + (ATTR_TEXT if show_links else ATTR_TEXT_NO_LINK)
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
        return event.plain_result(
            "AI HOT · 常用指令\n"
            "/aihot items 5h  近 5 小时精选\n"
            "/aihot search 5h Claude  搜索动态\n"
            "/aihot hot  热点榜\n"
            "/aihot story 1  热榜第 1 名详情\n"
            "/aihot daily  最新日报\n"
            "/aihot reset  Codex 重置状态\n"
            "/aihot help  全部指令与订阅管理"
        )

    @_aihot_group.command("help")
    async def _aihot_help(self, event: AstrMessageEvent):
        return event.plain_result(
            _help_text(self._show_links_for_event(event), self._card_render_enabled())
        )

    async def _get_feed(self, window: str, **filters) -> dict:
        """Keep native AI HOT windows and filter custom ranges by publication time."""
        if not window[:-1].isdecimal() or window[-1] not in _WINDOW_MINUTES:
            raise ValueError("时间窗口请用正整数加 m、h、d，例如 30m、5h、3d")
        minutes = int(window[:-1]) * _WINDOW_MINUTES[window[-1]]
        if not 1 <= minutes <= _MAX_WINDOW_MINUTES:
            raise ValueError("时间窗口需在 1m 到 7d 之间，例如 30m、5h、3d")
        api_window = "24h" if minutes <= _DAY_MINUTES else "7d"
        filters["items_only"] = True
        if minutes in (_DAY_MINUTES, _MAX_WINDOW_MINUTES):
            data = await self._client.get_items(window=api_window, **filters)
            return {"items": data["items"], "site_timeline": True}

        # Published order makes one page sufficient for the requested limit.
        data = await self._client.get_items(
            window=api_window, by="published", **filters
        )
        now = datetime.now(UTC)
        start = now - timedelta(minutes=minutes)
        items = []
        for item in data["items"]:
            stamp = item.get("publishedAt") or item["discoveredAt"]
            if start <= datetime.fromisoformat(stamp) <= now:
                items.append(item)
        return {"items": items}

    @_aihot_group.command("items")
    async def _aihot_items(self, event: AstrMessageEvent, args: GreedyStr):
        show = self._show_limit()
        show_links = self._show_links_for_event(event)
        limit, category, window = 10, None, "7d"

        async def fetch():
            nonlocal limit, category, window
            limit, category, window = _parse_items_args(args)
            return await self._get_feed(
                window, limit=min(limit, show), category=category
            )

        def format_reply(data):
            filters: list[str] = []
            if category:
                filters.append(CATEGORY_LABELS.get(category, category))
            if window != "7d":
                filters.append(window)
            title = "AI HOT 动态"
            if filters:
                title += f"（{'｜'.join(filters)}）"
            if window != "7d" and not data.get("items"):
                return f"{title}：暂无符合条件的动态。"
            return format_items(
                data, show, requested=limit, title=title, show_links=show_links
            )

        return await self._run(
            event,
            fetch,
            format_reply,
            card_builder=lambda data: build_items_card(
                data, show, category=category, window=window, requested=limit
            ),
        )

    @_aihot_group.command("hot")
    async def _aihot_hot(self, event: AstrMessageEvent):
        topics = None

        async def fetch():
            nonlocal topics
            data = await self._client.get_hot_topics()
            topics = data["items"]
            return data

        result = await self._run(
            event,
            fetch,
            self._renderer(format_hot_topics, event=event),
            card_builder=build_hot_topics_card,
        )
        reader = _reader_key(event)
        if reader is not None and topics is not None:
            self._remember_hot_board(reader, topics)
        return result

    @_aihot_group.command("daily")
    async def _aihot_daily(self, event: AstrMessageEvent, date: str = ""):
        return await self._run(
            event,
            lambda: self._report("daily", date),
            self._renderer(format_daily, event=event),
            card_builder=build_daily_card,
        )

    @_aihot_group.command("dailies")
    async def _aihot_dailies(self, event: AstrMessageEvent, limit: int = 10):
        return await self._run(
            event,
            lambda: self._client.get_dailies(limit=limit),
            self._renderer(format_dailies_index, event=event),
        )

    @_aihot_group.command("weekly")
    async def _aihot_weekly(self, event: AstrMessageEvent, week: str = ""):
        return await self._run(
            event,
            lambda: self._report("weekly", week),
            self._renderer(
                format_period_report,
                kind="周报",
                period_key="week",
                event=event,
            ),
            card_builder=lambda data: build_period_card(
                data, kind="周报", period_key="week"
            ),
        )

    @_aihot_group.command("weeklies")
    async def _aihot_weeklies(self, event: AstrMessageEvent, limit: int = 12):
        return await self._run(
            event,
            lambda: self._client.get_weeklies(limit=limit),
            self._renderer(
                format_period_index,
                kind="周报",
                period_key="week",
                event=event,
            ),
        )

    @_aihot_group.command("monthly")
    async def _aihot_monthly(self, event: AstrMessageEvent, month: str = ""):
        return await self._run(
            event,
            lambda: self._report("monthly", month),
            self._renderer(
                format_period_report,
                kind="月报",
                period_key="month",
                event=event,
            ),
            card_builder=lambda data: build_period_card(
                data, kind="月报", period_key="month"
            ),
        )

    @_aihot_group.command("monthlies")
    async def _aihot_monthlies(self, event: AstrMessageEvent, limit: int = 12):
        return await self._run(
            event,
            lambda: self._client.get_monthlies(limit=limit),
            self._renderer(
                format_period_index,
                kind="月报",
                period_key="month",
                event=event,
            ),
        )

    async def _report(self, kind: str, issue: str) -> dict:
        current, by_issue = {
            "daily": (self._client.get_latest_daily, self._client.get_daily),
            "weekly": (self._client.get_latest_weekly, self._client.get_weekly),
            "monthly": (self._client.get_latest_monthly, self._client.get_monthly),
        }[kind]
        return await (by_issue(issue) if issue else current())

    def _remember_hot_board(
        self, key: tuple[str, str | None], topics: list[dict]
    ) -> None:
        self._hot_boards[key] = (
            self._clock() + HOT_BOARD_TTL_SECONDS,
            {topic["rank"]: topic for topic in topics[:HOT_BOARD_SIZE]},
        )
        self._hot_boards.move_to_end(key)
        if len(self._hot_boards) > MAX_CARD_REPLIES:
            self._hot_boards.popitem(last=False)

    def _recent_hot_board(self, event: AstrMessageEvent) -> dict[int, dict] | None:
        """Use the last board the reader saw, including a delivered session push."""
        reader = _reader_key(event)
        if reader is None:
            return None
        board = self._hot_boards.get(reader)
        pushed = self._hot_boards.get((reader[0], None))
        if pushed and (not board or pushed[0] > board[0]):
            board = pushed
        return board[1] if board and self._clock() < board[0] else None

    async def _ranked_topic(self, event: AstrMessageEvent, rank: int) -> dict:
        board = self._recent_hot_board(event)
        if board is None:
            data = await self._client.get_hot_topics()
            board = {topic["rank"]: topic for topic in data["items"]}
        if rank in board:
            return board[rank]
        raise ValueError(f"热点榜当前没有第 {rank} 名")

    @_aihot_group.command("link")
    async def _aihot_link(
        self, event: AstrMessageEvent, kind: str = "", issue: str = ""
    ):
        if not self._show_links_for_event(event):
            return event.plain_result("当前会话已关闭链接展示。")
        kind = kind.lower()
        if kind in ("items", "search") or (kind == "story" and not issue):
            if not self._card_render_enabled():
                return event.plain_result(
                    "当前未开启卡片，原文链接随文字查询结果返回。"
                )
            key = (event.unified_msg_origin, event.get_sender_id(), kind)
            replies = self._card_links.get(key)
            if not replies:
                return event.plain_result(
                    f"没有可用的卡片记录，请先用 /aihot {kind} 查询。"
                )
            if not issue:
                return await self._text_reply(event, replies[0], plain=True)
            if not issue.isdecimal() or not 1 <= int(issue) <= len(replies):
                return event.plain_result(
                    f"请使用 /aihot link {kind} [序号]，序号为 1–{len(replies)}，默认取第 1 条。"
                )
            return await self._text_reply(event, replies[int(issue) - 1], plain=True)
        if kind in RESET_PROVIDERS and not issue:
            provider = RESET_PROVIDERS[kind]
            return await self._text_reply(
                event,
                f"AI HOT · {provider['name']} 重置日历\n{provider['calendar_url']}",
                plain=True,
            )

        rank = int(kind) if kind.isdecimal() and not issue else 0
        if 1 <= rank <= HOT_BOARD_SIZE:
            board = self._recent_hot_board(event)
            if board and rank in board:
                return await self._text_reply(
                    event, format_links(board[rank]), plain=True
                )

        async def fetch():
            if kind in ("daily", "weekly", "monthly"):
                return (await self._report(kind, issue))["report"]
            if kind == "story" and issue:
                data = await self._client.get_story(
                    await self._resolve_story_id(event, issue)
                )
                return data["story"]
            if 1 <= rank <= HOT_BOARD_SIZE:
                return await self._ranked_topic(event, rank)
            raise ValueError(
                "请使用 /aihot link 1 或 /aihot link daily [日期]。更多用法见 /aihot help。"
            )

        return await self._run(event, fetch, format_links, plain=True)

    @_aihot_group.command("story")
    async def _aihot_story(self, event: AstrMessageEvent, public_id: GreedyStr):
        async def fetch():
            return await self._client.get_story(
                await self._resolve_story_id(event, public_id)
            )

        return await self._run(
            event,
            fetch,
            self._renderer(format_story, event=event),
            card_builder=build_story_card,
        )

    async def _resolve_story_id(self, event: AstrMessageEvent, arg: str) -> str:
        """Accept a publicId, a hot-board rank (1-10) or a story page link."""

        arg = str(arg or "").strip()
        if arg.isdigit() and 1 <= int(arg) <= HOT_BOARD_SIZE:
            rank = int(arg)
            topic = await self._ranked_topic(event, rank)
            if not topic.get("storyPublicId"):
                raise ValueError(f"热点榜第 {rank} 名暂无事件详情")
            return topic["storyPublicId"]
        if arg.startswith(("http://", "https://")):
            return story_id_from_link(arg)
        return arg

    @_aihot_group.command("search")
    async def _aihot_search(self, event: AstrMessageEvent, keyword: GreedyStr):
        show = self._show_limit()
        show_links = self._show_links_for_event(event)

        keyword = keyword.strip()
        prefix, _, rest = keyword.partition(" ")
        window = "7d"
        if _WINDOW_TOKEN.fullmatch(prefix):
            window = prefix
            keyword = rest.strip()
        period = f"（{window}）" if window != "7d" else ""

        def format_reply(data: dict) -> str:
            if not data["items"]:
                return f"AI HOT{period}：没有找到与“{keyword}”相关的动态。"
            return format_items(
                data, show, title=f"搜索“{keyword}”{period}", show_links=show_links
            )

        return await self._run(
            event,
            lambda: self._get_feed(window, q=keyword, mode="all", limit=show),
            format_reply,
            card_builder=lambda data: build_items_card(
                data, show, keyword=keyword, window=window
            ),
        )

    @_aihot_group.command("push")
    @filter.permission_type(PermissionType.ADMIN)
    async def _aihot_push(self, event: AstrMessageEvent, args: GreedyStr):
        target = str(getattr(event, "unified_msg_origin", "") or "").strip()
        try:
            action, kinds_arg = _subscription_args("push", args)
            kind_tokens = kinds_arg.split()
            if action == "status":
                return event.plain_result(self._push_status_text(target))
            async with self._push_lock:
                if action == "on":
                    kinds = _parse_push_kinds(kind_tokens, default=["daily"])
                    assert kinds is not None
                    if kinds == ["daily"]:
                        return event.plain_result(await self._push_on(event, target))
                    return event.plain_result(
                        await self._push_on_kinds(event, target, kinds)
                    )
                if action == "off":
                    kinds = _parse_push_kinds(kind_tokens, default=None)
                    if (
                        kinds is None
                        and not self._weekly_push_targets
                        and not self._monthly_push_targets
                    ) or kinds == ["daily"]:
                        return event.plain_result(await self._push_off(target))
                    return event.plain_result(await self._push_off_kinds(target, kinds))
                if action == "clear":
                    return event.plain_result(await self._push_clear_all())
        except ValueError as exc:
            return event.plain_result(f"参数有误：{exc}")
        return event.plain_result(
            "用法：/aihot push on [daily|weekly|monthly|all] 开启推送；"
            "off [类型] 关闭本会话；status 查看状态；clear all 清空所有会话的推送。"
        )

    def _push_targets_for(self, kind: str) -> list[str]:
        if kind == "daily":
            return self._push_targets
        if kind == "weekly":
            return self._weekly_push_targets
        return self._monthly_push_targets

    def _set_push_targets_for(self, kind: str, targets: list[str]) -> None:
        if kind == "daily":
            self._push_targets = targets
        elif kind == "weekly":
            self._weekly_push_targets = targets
        else:
            self._monthly_push_targets = targets

    def _push_kv_for(self, kind: str) -> str:
        if kind == "daily":
            return PUSH_TARGETS_KV
        if kind == "weekly":
            return WEEKLY_PUSH_TARGETS_KV
        return MONTHLY_PUSH_TARGETS_KV

    def _push_status_text(self, target: str) -> str:
        hh, mm, tz = self._push_schedule()
        if (
            not self._push_targets
            and not self._weekly_push_targets
            and not self._monthly_push_targets
        ):
            return "AI HOT 每日推送：未开启。"
        lines: list[str] = []
        if self._push_targets:
            here = "已订阅" if target in self._push_targets else "未订阅"
            lines.append(
                f"AI HOT 每日推送：已开启，共 {len(self._push_targets)} 个会话，"
                f"本会话{here}；每天 {hh:02d}:{mm:02d}（{tz}）推送。"
            )
        elif not self._weekly_push_targets and not self._monthly_push_targets:
            lines.append("AI HOT 每日推送：未开启。")
        if self._weekly_push_targets:
            hh, mm, tz = self._push_schedule("weekly")
            here = "已订阅" if target in self._weekly_push_targets else "未订阅"
            lines.append(
                f"AI HOT 每周周报推送：已开启，共 {len(self._weekly_push_targets)} 个会话，"
                f"本会话{here}；每周一 {hh:02d}:{mm:02d}（{tz}）推送。"
            )
        if self._monthly_push_targets:
            hh, mm, tz = self._push_schedule("monthly")
            here = "已订阅" if target in self._monthly_push_targets else "未订阅"
            lines.append(
                f"AI HOT 每月月报推送：已开启，共 {len(self._monthly_push_targets)} 个会话，"
                f"本会话{here}；每月 1 日 {hh:02d}:{mm:02d}（{tz}）推送。"
            )
        return "\n".join(lines)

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

    async def _push_on_kinds(
        self, event: AstrMessageEvent, target: str, kinds: list[str]
    ) -> str:
        if not target:
            return "开启推送失败：当前会话没有可保存的目标。"
        for kind in kinds:
            if not await self._schedule_push_kind(kind):
                return f"开启{_PUSH_KIND_LABELS[kind]}失败：无法访问定时调度器。"
        for kind in kinds:
            targets = self._push_targets_for(kind)
            if target not in targets:
                updated = [*targets, target]
                self._set_push_targets_for(kind, updated)
                await self.put_kv_data(self._push_kv_for(kind), updated)
        if "daily" in kinds and not self.config.get("push_enable", False):
            self.config["push_enable"] = True
            await self._save_config()
        schedules = []
        for kind in kinds:
            hh, mm, tz = self._push_schedule(kind)
            schedules.append(f"{_PUSH_KIND_LABELS[kind]} {hh:02d}:{mm:02d}（{tz}）")
        return (
            "已为本会话开启 AI HOT "
            + "、".join(schedules)
            + "。"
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

    async def _push_off_kinds(self, target: str, kinds: list[str] | None) -> str:
        target_kinds = kinds or list(_PUSH_KIND_ORDER)
        removed: list[str] = []
        for kind in target_kinds:
            targets = self._push_targets_for(kind)
            if target not in targets:
                continue
            remaining = [t for t in targets if t != target]
            if not remaining:
                if not await self._unschedule_push_kind(kind):
                    return f"关闭{_PUSH_KIND_LABELS[kind]}失败：定时任务仍保留，未修改配置。"
                self._set_push_targets_for(kind, [])
                await self.delete_kv_data(self._push_kv_for(kind))
            else:
                self._set_push_targets_for(kind, remaining)
                await self.put_kv_data(self._push_kv_for(kind), remaining)
            removed.append(kind)
        if not removed:
            return "本会话未订阅对应的 AI HOT 推送。"
        if not self._push_targets and self.config.get("push_enable", False):
            self.config["push_enable"] = False
            await self._save_config()
        names = "、".join(_PUSH_KIND_LABELS[k] for k in removed)
        return f"已关闭本会话的 AI HOT {names}。"

    async def _push_clear(self) -> str:
        if not await self._unschedule_push():
            return "关闭推送失败：定时任务仍保留，未修改配置。"
        self._push_targets = []
        await self.delete_kv_data(PUSH_TARGETS_KV)
        self.config["push_enable"] = False
        await self._save_config()
        return "已关闭 AI HOT 每日推送。"

    async def _push_clear_all(self) -> str:
        failed = []
        for kind in _PUSH_KIND_ORDER:
            if not await self._unschedule_push_kind(kind):
                failed.append(_PUSH_KIND_LABELS[kind])
                continue
            self._set_push_targets_for(kind, [])
            await self.delete_kv_data(self._push_kv_for(kind))
        if not self._push_targets and self.config.get("push_enable", False):
            self.config["push_enable"] = False
            await self._save_config()
        if failed:
            return f"关闭{'、'.join(failed)}失败，这些订阅已保留，其余推送已关闭。"
        return "已关闭所有会话的 AI HOT 定时推送。"

    async def _load_push_targets(self, kv_key: str = PUSH_TARGETS_KV) -> list[str]:
        """Load push targets, migrating the single-target key of 1.0.x."""

        stored = await self.get_kv_data(kv_key, None)
        if stored is None and kv_key == PUSH_TARGETS_KV:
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
    async def _aihot_reset(self, event: AstrMessageEvent, provider: str = "codex"):
        show_links = self._show_links_for_event(event)
        raw = str(provider or "codex").strip().lower()
        if raw == "all":

            async def fetch_all():
                results = await asyncio.gather(
                    *(
                        self._client.get_latest_resets(name)
                        for name in RESET_PROVIDER_ORDER
                    ),
                    return_exceptions=True,
                )
                snapshots: dict[str, dict] = {}
                failed: list[str] = []
                first_error: BaseException | None = None
                for name, result in zip(RESET_PROVIDER_ORDER, results, strict=True):
                    if isinstance(result, BaseException):
                        failed.append(name)
                        if first_error is None:
                            first_error = result
                    else:
                        snapshots[name] = result
                if not snapshots and first_error is not None:
                    raise first_error
                return snapshots, failed

            return await self._run(
                event,
                fetch_all,
                lambda payload: format_all_latest_resets(
                    payload[0], failed=payload[1], show_links=show_links
                ),
                card_builder=lambda payload: build_all_resets_card(
                    payload[0], failed=payload[1]
                ),
            )

        state: dict[str, str] = {"provider": "codex"}

        async def fetch_one():
            key = normalize_reset_provider(raw)
            state["provider"] = key
            return await self._client.get_latest_resets(key)

        return await self._run(
            event,
            fetch_one,
            lambda data: format_latest_reset(
                data, provider=state["provider"], show_links=show_links
            ),
            card_builder=lambda data: build_reset_card(
                data, provider=state["provider"], latest_only=True
            ),
        )

    @_aihot_group.command("resetwatch")
    @filter.permission_type(PermissionType.ADMIN)
    async def _aihot_resetwatch(self, event: AstrMessageEvent, args: GreedyStr):
        target = str(getattr(event, "unified_msg_origin", "") or "").strip()
        try:
            action, providers_arg = _subscription_args("resetwatch", args)
            provider_tokens = providers_arg.split()
            if action == "status":
                return event.plain_result(self._resetwatch_status_text(target))
            if action not in ("on", "off", "clear"):
                return event.plain_result(
                    "用法：/aihot resetwatch on [源...|all] / off [源...|all] / status / clear all"
                    f"（源可选：{'、'.join(RESET_PROVIDER_ORDER)}）"
                )
            if action == "clear":
                await self._reset_monitor.disable()
                return event.plain_result("已关闭 AI HOT 重置监控（所有会话）。")
            if not target:
                return event.plain_result("操作失败：当前会话没有可保存的目标。")
            if action == "off":
                providers = _parse_reset_providers(
                    provider_tokens, default_all_on_empty=True
                )
                removed = await self._reset_monitor.disable(target, providers)
                if not removed:
                    return event.plain_result("本会话未订阅对应的 AI HOT 重置监控。")
                remaining = self._reset_monitor.subscribed_providers(target)
                suffix = (
                    f"，当前仍监控：{_provider_names(remaining)}。"
                    if remaining
                    else "。"
                )
                return event.plain_result(
                    f"已关闭本会话的 {_provider_names(removed)} 重置监控{suffix}"
                )
            providers = _parse_reset_providers(
                provider_tokens, default_all_on_empty=False
            )
            assert providers is not None
            added = await asyncio.wait_for(
                self._reset_monitor.enable(target, providers),
                INTERACTIVE_TIMEOUT_SECONDS,
            )
        except TimeoutError:
            return event.plain_result(self._busy_text())
        except ValueError as exc:
            return event.plain_result(f"参数有误：{exc}")
        except AihotError as exc:
            return event.plain_result(self._error_text(exc))
        except Exception:
            self.logger.exception("AI HOT reset watch configuration failed.")
            return event.plain_result("重置监控设置失败，请查看插件日志后重试。")
        current = self._reset_monitor.subscribed_providers(target)
        if not added:
            return event.plain_result(
                f"本会话已开启 {_provider_names(current)} 重置监控。"
            )
        return event.plain_result(
            f"已为本会话开启 {_provider_names(added)} 重置监控，"
            f"当前监控：{_provider_names(current)}；"
            f"每 {POLL_MINUTES} 分钟检查，首次开启不推送历史记录。"
            + self._proactive_note(event)
        )

    def _resetwatch_status_text(self, target: str) -> str:
        monitor = self._reset_monitor
        targets = monitor.targets
        if not targets:
            return "AI HOT 重置监控：未开启。"
        target_providers = monitor.subscribed_providers(target)
        here = (
            f"已订阅（{_provider_names(target_providers)}）"
            if target_providers
            else "未订阅"
        )
        active = monitor.active_providers()
        active_desc = f"；全局活跃源：{_provider_names(active)}" if active else ""
        lines = [
            (
                f"AI HOT 重置监控：已开启，共 {len(targets)} 个会话，本会话{here}"
                f"{active_desc}；每 {POLL_MINUTES} 分钟检查。"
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

    @_aihot_group.command("watch")
    @filter.permission_type(PermissionType.ADMIN)
    async def _aihot_watch(self, event: AstrMessageEvent, args: GreedyStr):
        target = str(getattr(event, "unified_msg_origin", "") or "").strip()
        try:
            action, rules = _subscription_args("watch", args)
            if action == "status":
                return event.plain_result(self._watch_status_text(target))
            if action not in ("add", "remove", "del", "off", "clear"):
                return event.plain_result(
                    "用法：/aihot watch add/remove <关键词|分类...> / off / status / clear all\n"
                    '短语加双引号，例如 /aihot watch add "Claude Code"'
                )
            if action == "clear":
                await self._watch_monitor.disable()
                return event.plain_result("已关闭 AI HOT 动态雷达（所有会话）。")
            if not target:
                return event.plain_result("操作失败：当前会话没有可保存的目标。")
            if action == "off":
                if rules:
                    return event.plain_result(
                        f"移除指定规则请用 /aihot watch remove {rules}。"
                        "关闭本会话全部规则请用 /aihot watch off。"
                    )
                if not await self._watch_monitor.disable(target):
                    return event.plain_result("本会话未订阅 AI HOT 动态雷达。")
                return event.plain_result("已关闭本会话的 AI HOT 动态雷达。")
            keywords, categories = _parse_watch_rules(rules)
            if action == "add":
                added_kw, added_cat = await asyncio.wait_for(
                    self._watch_monitor.add_rules(
                        target, keywords=keywords, categories=categories
                    ),
                    INTERACTIVE_TIMEOUT_SECONDS,
                )
                kw_now, cat_now = self._watch_monitor.rules(target)
                if not added_kw and not added_cat:
                    return event.plain_result(
                        f"本会话已包含对应规则；当前订阅：{self._format_watch_rules(kw_now, cat_now)}。"
                    )
                return event.plain_result(
                    f"已为本会话添加动态雷达规则：{self._format_watch_rules(added_kw, added_cat)}；"
                    f"每 {WATCH_POLL_MINUTES} 分钟增量检查，仅推送之后新增或更新的精选动态。"
                    + self._proactive_note(event)
                )
            removed_kw, removed_cat = await self._watch_monitor.remove_rules(
                target, keywords=keywords, categories=categories
            )
            if not removed_kw and not removed_cat:
                return event.plain_result("本会话未找到要移除的订阅规则。")
            kw_now, cat_now = self._watch_monitor.rules(target)
            suffix = (
                f"，当前仍订阅：{self._format_watch_rules(kw_now, cat_now)}。"
                if kw_now or cat_now
                else "，本会话已无剩余规则并自动退订。"
            )
            return event.plain_result(
                f"已移除动态雷达规则：{self._format_watch_rules(removed_kw, removed_cat)}{suffix}"
            )
        except TimeoutError:
            return event.plain_result(self._busy_text())
        except ValueError as exc:
            return event.plain_result(f"参数有误：{exc}")
        except AihotError as exc:
            return event.plain_result(self._error_text(exc))
        except Exception:
            self.logger.exception("AI HOT watch configuration failed.")
            return event.plain_result("动态雷达设置失败，请查看插件日志后重试。")

    @staticmethod
    def _format_watch_rules(keywords: list[str], categories: list[str]) -> str:
        parts: list[str] = []
        if categories:
            parts.append(
                "分类[" + "、".join(CATEGORY_LABELS.get(c, c) for c in categories) + "]"
            )
        if keywords:
            parts.append("关键词[" + "、".join(keywords) + "]")
        return "，".join(parts) if parts else "无"

    def _watch_status_text(self, target: str) -> str:
        monitor = self._watch_monitor
        targets = monitor.targets
        if not targets:
            return "AI HOT 动态雷达：未开启。"
        kw, cat = monitor.rules(target)
        here = (
            f"已订阅（{self._format_watch_rules(kw, cat)}）"
            if (kw or cat)
            else "未订阅"
        )
        lines = [
            f"AI HOT 动态雷达：已开启，共 {len(targets)} 个会话，本会话{here}；每 {WATCH_POLL_MINUTES} 分钟检查。",
            "上次成功检查：" + _beijing_clock(monitor.last_success_at),
        ]
        if monitor.last_error and (
            monitor.last_success_at is None
            or monitor.last_error_at > monitor.last_success_at
        ):
            lines.append(
                f"最近一次检查失败（{_beijing_clock(monitor.last_error_at)}）：{monitor.last_error}"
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
                data,
                show,
                title=f"搜索“{query}”",
                show_links=self._show_links_for_event(event),
            ),
        )

    @filter.llm_tool(name="aihot_latest_daily")
    async def _llm_latest_daily(self, event: AstrMessageEvent) -> str:
        """获取 AI HOT 最新一期 AI 日报。用户想了解今天或最近的 AI 行业要闻时调用。"""

        return await self._fetch_text(
            self._client.get_latest_daily, self._renderer(format_daily, event=event)
        )

    @filter.llm_tool(name="aihot_hot_topics")
    async def _llm_hot_topics(self, event: AstrMessageEvent) -> str:
        """获取 AI HOT 当前多来源 AI 热点榜 Top 10。用户询问现在 AI 圈最热的话题时调用。"""

        return await self._fetch_text(
            self._client.get_hot_topics, self._renderer(format_hot_topics, event=event)
        )

    def __init__(self, context: Context, config: AstrBotConfig | None = None) -> None:
        super().__init__(context)
        self.config = config if config is not None else AstrBotConfig()
        self._client = AihotClient(logger=self.logger)
        self._render_slots = asyncio.Semaphore(3)
        self._rendering: dict[str, asyncio.Task[list[RenderedPage]]] = {}
        self._reset_monitor = self._make_reset_monitor()
        self._watch_monitor = self._make_watch_monitor()
        self._push_targets: list[str] = []
        self._push_job_id: str | None = None
        self._weekly_push_targets: list[str] = []
        self._weekly_push_job_id: str | None = None
        self._monthly_push_targets: list[str] = []
        self._monthly_push_job_id: str | None = None
        self._push_lock = asyncio.Lock()
        self._sleep = asyncio.sleep
        self._clock = time.monotonic
        self._last_query_at: dict[tuple[str, str], float] = {}
        self._hot_boards: OrderedDict[
            tuple[str, str | None], tuple[float, dict[int, dict]]
        ] = OrderedDict()
        self._card_links: OrderedDict[tuple[str, str, str], list[str]] = OrderedDict()

    async def initialize(self) -> None:
        """Restore reset watch, selected radar and valid scheduled pushes."""

        if self._client.closed:
            # Re-activation after terminate() needs a fresh HTTP client.
            self._client = AihotClient(logger=self.logger)
            self._reset_monitor = self._make_reset_monitor()
            self._watch_monitor = self._make_watch_monitor()
        await self._reset_monitor.restore()
        await self._watch_monitor.restore()
        async with self._push_lock:
            await self._restore_push()

    async def _restore_push(self) -> None:
        self._push_targets = await self._load_push_targets(PUSH_TARGETS_KV)
        self._weekly_push_targets = await self._load_push_targets(
            WEEKLY_PUSH_TARGETS_KV
        )
        self._monthly_push_targets = await self._load_push_targets(
            MONTHLY_PUSH_TARGETS_KV
        )
        if self._weekly_push_targets and not await self._schedule_push_kind("weekly"):
            self.logger.warning("AI HOT weekly push could not be restored.")
        if self._monthly_push_targets and not await self._schedule_push_kind("monthly"):
            self.logger.warning("AI HOT monthly push could not be restored.")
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
        await self._watch_monitor.close()
        async with self._push_lock:
            for kind in _PUSH_KIND_ORDER:
                if not await self._unschedule_push_kind(kind):
                    self.logger.error(
                        "AI HOT %s push cleanup failed during plugin termination.",
                        kind,
                    )
        self._card_links.clear()
        self._hot_boards.clear()
        renders = list(self._rendering.values())
        for task in renders:
            task.cancel()
        if renders:
            await asyncio.gather(*renders, return_exceptions=True)
        await self._client.close()

    def _make_reset_monitor(self) -> ResetMonitor:
        return ResetMonitor(
            self._client,
            load_state=lambda key, default: self.get_kv_data(key, default),
            save_state=lambda key, value: self.put_kv_data(key, value),
            delete_state=lambda key: self.delete_kv_data(key),
            send=self._send_notification,
            logger=self.logger,
            show_links=self._show_links,
            show_links_for_target=self._show_links_for_target,
            max_chars_for_target=self._message_limit_for_target,
            render_cards=self._render_cards if self._card_render_enabled() else None,
        )

    def _make_watch_monitor(self) -> SelectedWatchMonitor:
        return SelectedWatchMonitor(
            self._client,
            load_state=lambda key, default: self.get_kv_data(key, default),
            save_state=lambda key, value: self.put_kv_data(key, value),
            delete_state=lambda key: self.delete_kv_data(key),
            send=self._send_notification,
            logger=self.logger,
            show_links_for_target=self._show_links_for_target,
            max_chars_for_target=self._message_limit_for_target,
            render_cards=self._render_cards if self._card_render_enabled() else None,
        )

    async def _send_notification(self, target: str, page: str | RenderedPage) -> bool:
        chain = (
            MessageChain().message(page)
            if isinstance(page, str)
            else self._image_chain(page.image)
        )
        return await self.context.send_message(target, chain)

    # ----------------------------------------------------------------- push

    def _push_job_id_for(self, kind: str) -> str | None:
        if kind == "daily":
            return self._push_job_id
        if kind == "weekly":
            return self._weekly_push_job_id
        return self._monthly_push_job_id

    def _set_push_job_id_for(self, kind: str, job_id: str | None) -> None:
        if kind == "daily":
            self._push_job_id = job_id
        elif kind == "weekly":
            self._weekly_push_job_id = job_id
        else:
            self._monthly_push_job_id = job_id

    async def _schedule_push(self) -> bool:
        """Schedule the daily job through CronJobManager's public API."""

        return await self._schedule_push_kind("daily")

    async def _unschedule_push(self) -> bool:
        return await self._unschedule_push_kind("daily")

    async def _schedule_push_kind(self, kind: str) -> bool:
        """Schedule daily, weekly or monthly push via CronJobManager."""

        if self._push_job_id_for(kind) is not None:
            return True
        hh, mm, tz = self._push_schedule(kind)
        if kind == "daily":
            job_name = PUSH_JOB_ID
            expr = f"{mm} {hh} * * *"
            handler = self._run_push
            desc = "AI HOT experimental daily push"
        elif kind == "weekly":
            job_name = WEEKLY_PUSH_JOB_ID
            expr = f"{mm} {hh} * * mon"
            handler = self._run_weekly_push
            desc = "AI HOT weekly report push"
        else:
            job_name = MONTHLY_PUSH_JOB_ID
            expr = f"{mm} {hh} 1 * *"
            handler = self._run_monthly_push
            desc = "AI HOT monthly report push"
        cron = getattr(self.context, "cron_manager", None)
        add_basic_job = getattr(cron, "add_basic_job", None)
        if not callable(add_basic_job):
            self.logger.error("AI HOT push scheduling API is unavailable.")
            return False
        try:
            job_result = add_basic_job(
                name=job_name,
                cron_expression=expr,
                handler=handler,
                description=desc,
                timezone=tz,
                persistent=False,
            )
            job = await job_result if inspect.isawaitable(job_result) else job_result
        except Exception as exc:  # noqa: BLE001
            self.logger.error("AI HOT %s push scheduling failed: %s", kind, exc)
            return False
        new_job_id = getattr(job, "job_id", None)
        if not new_job_id:
            self.logger.error("AI HOT %s push scheduler returned no job id.", kind)
            return False

        self._set_push_job_id_for(kind, new_job_id)
        self.logger.info(
            "AI HOT scheduled %s push at %02d:%02d (%s).", kind, hh, mm, tz
        )
        return True

    async def _unschedule_push_kind(self, kind: str) -> bool:
        cron = getattr(self.context, "cron_manager", None)
        job_id = self._push_job_id_for(kind)
        if not job_id:
            return True
        delete_job = getattr(cron, "delete_job", None)
        if not callable(delete_job):
            self.logger.error("AI HOT push cleanup API is unavailable.")
            return False
        try:
            result = delete_job(job_id)
            if inspect.isawaitable(result):
                await result
        except Exception as exc:  # noqa: BLE001
            self.logger.error("AI HOT %s push cleanup failed: %s", kind, exc)
            return False
        self._set_push_job_id_for(kind, None)
        return True

    async def _run_push(self) -> None:
        if not self._push_targets:
            self.logger.warning("AI HOT push: no target session, skipped.")
            return
        daily, is_today, hot = await self._fetch_push_data()
        if daily is None and hot is None:
            self.logger.warning("AI HOT push: nothing to send, skipped.")
            return
        cards = []
        if self._card_render_enabled():
            if daily is not None:
                notice = "" if is_today else "今日日报暂未发布，以下为最近一期。"
                cards.append(build_daily_card(daily, notice=notice))
            if hot is not None:
                cards.append(build_hot_topics_card(hot))
        await self._send_report(
            "daily",
            cards,
            lambda links: self._format_push_text(
                daily, is_today, hot, show_links=links
            ),
            hot=hot,
        )

    async def _run_weekly_push(self) -> None:
        await self._run_period_push(
            schedule="weekly",
            fetcher=self._client.get_latest_weekly,
            kind="周报",
            period_key="week",
        )

    async def _run_monthly_push(self) -> None:
        await self._run_period_push(
            schedule="monthly",
            fetcher=self._client.get_latest_monthly,
            kind="月报",
            period_key="month",
        )

    async def _run_period_push(
        self,
        *,
        schedule: str,
        fetcher,
        kind: str,
        period_key: str,
    ) -> None:
        if not self._push_targets_for(schedule):
            return
        today = datetime.now(ZoneInfo(DAILY_TIMEZONE)).date()
        if period_key == "week":
            year, week, _ = (today - timedelta(weeks=1)).isocalendar()
            expected = f"{year}-W{week:02d}"
        else:
            expected = (today.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")
        for attempt in range(PUSH_DAILY_RETRIES + 1):
            try:
                data = await fetcher()
            except AihotError as exc:
                self.logger.warning("AI HOT %s push unavailable: %s", period_key, exc)
                return
            if data["report"][period_key] == expected:
                break
            if attempt < PUSH_DAILY_RETRIES:
                await self._sleep(PUSH_DAILY_RETRY_SECONDS)
        else:
            self.logger.warning(
                "AI HOT report %s not yet published; skipping push.", expected
            )
            return
        cards = []
        if self._card_render_enabled():
            cards.append(build_period_card(data, kind=kind, period_key=period_key))
        await self._send_report(
            schedule,
            cards,
            lambda links: format_period_report(
                data, kind=kind, period_key=period_key, show_links=links
            ),
        )

    async def _send_report(
        self, schedule: str, cards: list[dict], format_text, *, hot: dict | None = None
    ) -> None:
        """Share rendered pages and retry only the undelivered tail per session."""
        targets = {
            target: self._show_links_for_target(target)
            for target in self._push_targets_for(schedule)
        }
        # Render shared pages once. Only a page with a link hint needs two versions.
        pages = []
        order = {links: [] for links in targets.values()}
        for card in cards:
            for page in card_pages(card):
                if page.get("link_hint"):
                    for links, indices in order.items():
                        indices.append(len(pages))
                        pages.append(page if links else {**page, "link_hint": ""})
                else:
                    for indices in order.values():
                        indices.append(len(pages))
                    pages.append(page)
        rendered = await self._render_pages(pages) if pages else []
        images = (
            {links: [rendered[i] for i in indices] for links, indices in order.items()}
            if rendered
            else {}
        )

        pending = {}
        texts = {}
        for target, links in targets.items():
            if images:
                pending[target] = images[links]
            else:
                if links not in texts:
                    texts[links] = format_text(links)
                pending[target] = split_message(
                    texts[links], self._message_limit_for_target(target)
                )

        # Give every subscriber a first attempt before retrying failed pages.
        for attempt in range(2):
            retry = {}
            for target, pages in pending.items():
                for index, page in enumerate(pages):
                    if target not in self._push_targets_for(schedule):
                        break
                    try:
                        sent = await self._send_notification(target, page)
                        if sent is not False:
                            continue
                        self.logger.warning(
                            "AI HOT push: no running platform matches target %s.",
                            target,
                        )
                    except Exception as exc:  # noqa: BLE001 - isolate adapter failures
                        self.logger.error(
                            "AI HOT %s push to %s failed: %s", schedule, target, exc
                        )
                    if not attempt and len(pages) > 1:
                        retry[target] = pages[index:]
                    break
                else:
                    # The hot board is always last, including on a partial retry.
                    if hot:
                        self._remember_hot_board((target, None), hot["items"])
            if not retry:
                return
            pending = retry
            await self._sleep(5)

    async def _fetch_push_data(self) -> tuple[dict | None, bool, dict | None]:
        daily, is_today = await self._fetch_push_daily()
        hot: dict | None = None
        if self.config.get("push_include_hot", True):
            try:
                hot = await self._client.get_hot_topics()
            except AihotError as exc:
                self.logger.warning("AI HOT push: hot topics unavailable: %s", exc)
        return daily, is_today, hot

    @staticmethod
    def _format_push_text(
        daily: dict | None,
        is_today: bool,
        hot: dict | None,
        *,
        show_links: bool,
    ) -> str:
        parts: list[str] = []
        if daily is not None:
            text = format_daily(daily, show_links=show_links)
            if not is_today:
                text = "今日日报暂未发布，以下为最近一期。\n\n" + text
            parts.append(text)
        if hot is not None:
            parts.append(format_hot_topics(hot, show_links=show_links))
        return "\n\n".join(parts)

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
            "AI HOT push: could not fetch the dated daily (%s); checking latest.",
            today,
        )
        try:
            latest = await self._client.get_latest_daily()
            return latest, latest["report"]["date"] == today
        except AihotError as exc:
            self.logger.warning("AI HOT push: latest daily unavailable: %s", exc)
            return None, False

    async def _build_push_message(self) -> MessageChain | None:
        daily, is_today, hot = await self._fetch_push_data()
        text = self._format_push_text(
            daily, is_today, hot, show_links=self._show_links()
        )
        if not text:
            return None
        return MessageChain().message(text)

    # ----------------------------------------------------------------- utils

    def _card_render_enabled(self) -> bool:
        return bool(self.config.get("card_render", False))

    async def _render_cards(self, card: dict) -> list[RenderedPage]:
        # Share only identical in-flight cards, including the link visibility
        # and displayed time. AstrBot owns the resulting temporary files.
        key = json.dumps(card, ensure_ascii=False, sort_keys=True)
        task = self._rendering.get(key)
        if task is None:
            task = asyncio.create_task(self._render_pages(card_pages(card)))
            self._rendering[key] = task
            task.add_done_callback(lambda _: self._rendering.pop(key, None))
        return await asyncio.shield(task)

    async def _render_pages(self, pages: list[dict]) -> list[RenderedPage]:
        """Render pages in parallel, retaining order and whole-set text fallback."""

        def check_file(image: str) -> None:
            # AstrBot saves HTTP error bodies to .jpg paths as well.
            with Path(image).open("rb") as file:
                if not file.read(4).startswith((b"\xff\xd8\xff", b"\x89PNG")):
                    raise AihotError("Render service did not return an image")

        async def render(page: dict) -> RenderedPage:
            async with self._render_slots:
                image = await self.html_render(
                    CARD_TEMPLATE_HTML,
                    page,
                    return_url=False,
                    options=CARD_RENDER_OPTIONS,
                )
                if not image:
                    raise AihotError("Empty card render")
                if not image.startswith(("http://", "https://")):
                    await asyncio.to_thread(check_file, image)
                return RenderedPage(
                    image, sum(len(s["items"]) for s in page["sections"])
                )

        try:
            async with (
                asyncio.timeout(INTERACTIVE_TIMEOUT_SECONDS),
                asyncio.TaskGroup() as group,
            ):
                tasks = [group.create_task(render(page)) for page in pages]
            return [task.result() for task in tasks]
        except Exception as exc:  # noqa: BLE001 - fall back to text
            self.logger.warning(
                "AI HOT card render failed; falling back to text: %r", exc
            )
            return []

    @staticmethod
    def _image_chain(image_ref: str) -> MessageChain:
        if image_ref.startswith(("http://", "https://")):
            return MessageChain().url_image(image_ref)
        return MessageChain().file_image(image_ref)

    async def _run(
        self, event, coro_factory, formatter, *, card_builder=None, plain=False
    ):
        """Run an API call with shared user-facing error handling."""

        is_admin = getattr(event, "is_admin", None)
        reader = None if callable(is_admin) and is_admin() else _reader_key(event)
        data, err_text = await self._fetch_data(coro_factory, reader=reader)
        if err_text is not None:
            return event.plain_result(err_text)
        if card_builder is not None and self._card_render_enabled():
            plain = True
            try:
                card = card_builder(data)
            except Exception:
                self.logger.exception("AI HOT card data building failed.")
                card = None
            if card:
                if not self._show_links_for_event(event):
                    card.pop("link_hint", None)
                images = await self._render_cards(card)
                if images:
                    if card.get("link_hint"):
                        self._remember_card_links(event, card, data)
                    for page in images[:-1]:
                        await event.send(self._image_chain(page.image))
                    return event.image_result(images[-1].image)
        try:
            text = formatter(data)
        except Exception:
            # An unexpected payload shape must not break the command.
            self.logger.exception("AI HOT reply rendering failed.")
            return event.plain_result("AI HOT 返回的数据格式异常，暂时无法展示。")
        return await self._text_reply(event, text, plain=plain)

    def _remember_card_links(self, event, card: dict, data: dict) -> None:
        """Keep the displayed order even if the live feed or hot ranking changes."""
        if kind := card.get("feed"):
            replies = [
                format_links(item) for item in data["items"][: self._show_limit()]
            ]
        elif card["layout"] == "story":
            kind = "story"
            replies = [format_links(data["story"])]
        else:
            return
        key = (event.unified_msg_origin, event.get_sender_id(), kind)
        self._card_links[key] = replies
        self._card_links.move_to_end(key)
        if len(self._card_links) > MAX_CARD_REPLIES:
            self._card_links.popitem(last=False)

    async def _text_reply(self, event, text: str, *, plain: bool):
        if not plain and self.config.get("image_render", False):
            return event.plain_result(text).use_t2i(True)
        chunks = split_message(
            text, self._message_limit_for_platform(self._event_platform(event))
        )
        for chunk in chunks[:-1]:
            await event.send(MessageChain().message(chunk))
        result = event.plain_result(chunks[-1])
        return result.use_t2i(False) if plain else result

    async def _fetch_data(
        self, coro_factory, *, reader: tuple[str, str] | None = None
    ) -> tuple[object | None, str | None]:
        """Fetch raw payload; every failure becomes a short Chinese message."""

        started = self._clock()
        if reader is not None:
            wait = self._cooldown_remaining(reader, started)
            if wait > 0:
                return None, f"操作太频繁，请 {math.ceil(wait)} 秒后再试。"
        try:
            return (
                await asyncio.wait_for(coro_factory(), INTERACTIVE_TIMEOUT_SECONDS),
                None,
            )
        except TimeoutError:
            return None, self._busy_text()
        except ValueError as exc:
            # An older request must not cancel a newer cooldown.
            if reader is not None and self._last_query_at.get(reader) == started:
                del self._last_query_at[reader]
            return None, f"参数有误：{exc}"
        except AihotError as exc:
            return None, self._error_text(exc)
        except Exception:
            # Never surface a traceback to the chat.
            self.logger.exception("AI HOT request crashed.")
            return None, "AI HOT 暂时无法访问，请稍后再试。"

    async def _fetch_text(self, coro_factory, formatter) -> str:
        """Fetch and render; every failure becomes a short Chinese message."""

        data, err_text = await self._fetch_data(coro_factory)
        if err_text is not None:
            return err_text
        try:
            return formatter(data)
        except Exception:
            # An unexpected payload shape must not break the command.
            self.logger.exception("AI HOT reply rendering failed.")
            return "AI HOT 返回的数据格式异常，暂时无法展示。"

    def _cooldown_remaining(self, reader: tuple[str, str], now: float) -> float:
        """Reserve the cooldown before awaiting a query, or return the time left."""

        try:
            cooldown = max(0.0, float(self.config.get("user_cooldown_seconds", 5)))
        except (TypeError, ValueError):
            cooldown = 5.0
        if cooldown == 0:
            return 0.0
        last = self._last_query_at.get(reader)
        if last is not None and now - last < cooldown:
            return cooldown - (now - last)
        self._last_query_at[reader] = now
        if len(self._last_query_at) > MAX_COOLDOWN_ENTRIES:
            self._last_query_at = {
                key: at
                for key, at in self._last_query_at.items()
                if now - at < cooldown
            }
        return 0.0

    def _show_links(self) -> bool:
        return bool(self.config.get("show_links", True))

    @staticmethod
    def _event_platform(event) -> str:
        get_platform = getattr(event, "get_platform_name", None)
        return str(get_platform() or "") if callable(get_platform) else ""

    def _platform_for_target(self, target: str) -> str:
        platform_id = target.split(":", 1)[0] if ":" in target else ""
        if not platform_id:
            return ""
        get_inst = getattr(self.context, "get_platform_inst", None)
        if callable(get_inst):
            inst = get_inst(platform_id)
            meta = (
                inst.meta()
                if inst is not None and callable(getattr(inst, "meta", None))
                else None
            )
            name = getattr(meta, "name", "")
            if name:
                return str(name)
        manager = getattr(self.context, "platform_manager", None)
        for inst in getattr(manager, "platform_insts", ()) or ():
            meta = inst.meta() if callable(getattr(inst, "meta", None)) else None
            if getattr(meta, "id", None) == platform_id and getattr(meta, "name", None):
                return str(meta.name)
        if (
            platform_id in LINK_RESTRICTED_PLATFORMS
            or platform_id in PLATFORM_MESSAGE_LIMITS
        ):
            return platform_id
        return ""

    def _show_links_for_platform(self, platform: str) -> bool:
        if not self._show_links():
            return False
        return not (
            platform in LINK_RESTRICTED_PLATFORMS
            and bool(self.config.get("hide_links_on_qq_official", True))
        )

    def _show_links_for_event(self, event) -> bool:
        return self._show_links_for_platform(self._event_platform(event))

    def _show_links_for_target(self, target: str) -> bool:
        return self._show_links_for_platform(self._platform_for_target(target))

    @staticmethod
    def _message_limit_for_platform(platform: str) -> int:
        return PLATFORM_MESSAGE_LIMITS.get(platform, MAX_MESSAGE_CHARS)

    def _message_limit_for_target(self, target: str) -> int:
        return self._message_limit_for_platform(self._platform_for_target(target))

    def _renderer(self, func, *args, event=None, **kwargs):
        """Bind display options from config to one formatter."""

        resolved_links = self._show_links_for_event(event)
        return lambda data: func(data, *args, **kwargs, show_links=resolved_links)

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

    def _push_schedule(self, kind: str = "daily") -> tuple[int, int, str]:
        """Resolve push time and timezone from config with safe fallbacks."""

        # Period reports follow the publisher's Beijing calendar.
        if kind == "weekly":
            return 10, 5, DAILY_TIMEZONE
        if kind == "monthly":
            return 10, 35, DAILY_TIMEZONE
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
            elif exc.status in HOURLY_LIMIT_STATUSES:
                text = "AI HOT 已触发每小时访问频次限制，请约 1 小时后再试。"
            elif exc.status >= 500:
                text = "AI HOT 服务暂时不可用，请稍后再试。"
            else:
                text = f"AI HOT 未接受这次请求（{exc.code}），请检查参数。"
            return text + suffix
        if isinstance(exc, AihotDataError):
            return "AI HOT 返回的数据格式异常，暂时无法展示。"
        return "AI HOT 暂时无法访问，请稍后再试。"
