"""AstrBot-independent, bounded renderers for AI HOT API responses."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

ATTR_TEXT = "数据来源：AI HOT（https://aihot.news/）"
# Attribution without a URL, for platforms that reject unregistered links.
ATTR_TEXT_NO_LINK = "数据来源：AI HOT（aihot.news）"
MAX_MESSAGE_CHARS = 12_000
MAX_ITEMS_PER_REPLY = 30
MAX_DAILY_SECTIONS = 10
MAX_DAILY_ITEMS_PER_SECTION = 20
MAX_DAILY_FLASHES = 20
MAX_DAILIES_INDEX_ENTRIES = 180
MAX_STORY_REPORTS = 10
MAX_FIELD_CHARS = 800
MAX_PERIOD_SUMMARY_CHARS = 200
MAX_LINK_CHARS = 1_500
MAX_RESET_EVENTS = 30
MAX_RESET_POSTS = 3

CATEGORY_LABELS = {
    "ai-models": "模型",
    "ai-products": "产品",
    "industry": "产业",
    "paper": "论文",
    "tip": "技巧",
    "opinion": "观点",
}
_STATUS_LABELS = {"active": "进行中", "settled": "已完结"}
# (display_name, source_label, calendar_url) kept standalone without client.py imports.
RESET_PROVIDER_META: dict[str, tuple[str, str, str]] = {
    "codex": ("Codex", "Tibo / Andrew", "https://aihot.news/codex-reset"),
    "claude": ("Claude", "ClaudeDevs / Lydia", "https://aihot.news/claude-reset"),
    "antigravity": ("Antigravity", "Varun", "https://aihot.news/antigravity-reset"),
    "grok": ("Grok Bot", "@bot", "https://aihot.news/grok-bot-reset"),
}


def _reset_provider_meta(provider: str) -> tuple[str, str, str]:
    return RESET_PROVIDER_META.get(provider, RESET_PROVIDER_META["codex"])


def split_message(text: str, max_chars: int) -> list[str]:
    """Split ``text`` into chunks <= ``max_chars`` along line boundaries."""

    if max_chars <= 0 or len(text) <= max_chars:
        return [text]
    chunks: list[str] = []
    current = ""
    for line in text.split("\n"):
        if len(line) > max_chars:
            if current:
                chunks.append(current)
                current = ""
            for start in range(0, len(line), max_chars):
                segment = line[start : start + max_chars]
                if len(segment) == max_chars:
                    chunks.append(segment)
                else:
                    current = segment
            continue
        candidate = f"{current}\n{line}" if current else line
        if len(candidate) <= max_chars:
            current = candidate
        else:
            chunks.append(current)
            current = line
    if current:
        chunks.append(current)
    return chunks or [text[:max_chars]]


def _clip(text: Any, limit: int | None = MAX_FIELD_CHARS) -> str:
    """Collapse whitespace and cap one user-visible field."""

    if not text:
        return ""
    flat = " ".join(str(text).split())
    if limit is None or len(flat) <= limit:
        return flat
    return flat[:limit].rstrip() + "…"


def _dict(value: Any) -> dict:
    """Treat anything but a JSON object as empty."""

    return value if isinstance(value, dict) else {}


def _dicts(value: Any) -> list[dict]:
    """Keep only object entries of a JSON array; anything else is empty."""

    if not isinstance(value, list):
        return []
    return [entry for entry in value if isinstance(entry, dict)]


def _source_name(obj: dict | None) -> str:
    source = _dict(obj).get("source")
    if isinstance(source, str):
        return source
    return str(_dict(source).get("name") or "")


def _link(obj: dict | None, *keys: str) -> str | None:
    links = _dict(_dict(obj).get("links"))
    for key in keys:
        if links.get(key):
            return _clip(links[key], MAX_LINK_CHARS)
    return None


def _append_links(
    lines: list[str],
    obj: dict | None,
    *,
    indent: str = "   ",
    primary_keys: tuple[str, ...] = ("aihot",),
    primary_label: str = "详情",
    show_links: bool = True,
) -> None:
    if not show_links:
        return
    primary = _link(obj, *primary_keys)
    original = _link(obj, "original")
    if primary:
        lines.append(f"{indent}- {primary_label}: {primary}")
    if original and original != primary:
        lines.append(f"{indent}- 原文: {original}")


def _append_daily_item(
    lines: list[str],
    item: dict,
    *,
    show_links: bool,
    summary_chars: int | None = None,
    include_title: bool = True,
) -> None:
    if include_title:
        lines.append(f"- {_clip(item.get('title')) or '（无标题）'}")
    if summary_chars:
        summary = _clip(item.get("summary"), summary_chars)
        if summary:
            lines.append(f"   {summary}")
    meta: list[str] = []
    source = _source_name(item)
    if source:
        meta.append(f"来源：{_clip(source, 200)}")
    published = item.get("publishedAt") or item.get("published_at") or item.get("date")
    if published:
        meta.append(f"时间：{_beijing_time(published)}")
    if meta:
        lines.append("   - " + "｜".join(meta))
    _append_links(lines, item, show_links=show_links)


def _finish(lines: list[str], *, omitted: int = 0, show_links: bool = True) -> str:
    attribution = ATTR_TEXT if show_links else ATTR_TEXT_NO_LINK
    if omitted > 0:
        lines.append(f"…（因消息长度/显示范围限制，另有 {omitted} 条未显示）")
    lines.append("\n" + attribution)
    result = "\n".join(lines)
    if len(result) <= MAX_MESSAGE_CHARS:
        return result
    notice = "\n…（因消息长度限制，部分内容未显示）\n\n" + attribution
    budget = MAX_MESSAGE_CHARS - len(notice)
    # Cut at a line boundary so a URL or field is never left half-printed.
    kept: list[str] = []
    used = 0
    for line in result.split("\n"):
        cost = len(line) + (1 if kept else 0)
        if used + cost > budget:
            break
        kept.append(line)
        used += cost
    head = "\n".join(kept).rstrip() if kept else result[:budget].rstrip()
    return head + notice


def format_items(
    data: dict,
    show: int,
    *,
    requested: int | None = None,
    title: str = "AI HOT 动态",
    show_links: bool = True,
) -> str:
    """Render a v1 ``items`` response without silently dropping entries.

    ``requested`` is the count the user asked for; when it exceeds what one
    reply may show, the reply says so instead of implying fewer exist.
    """

    items = _dicts(data.get("items"))
    if not items:
        return "AI HOT：当前没有符合条件的动态。"
    try:
        limit = max(1, int(show))
    except (TypeError, ValueError):
        limit = 10
    limit = min(limit, MAX_ITEMS_PER_REPLY)
    visible = min(limit, len(items))
    lines = [title]
    for i, item in enumerate(items[:visible], 1):
        lines.append(f"{i}. {_clip(item.get('title')) or '（无标题）'}")
        summary = _clip(item.get("summary"))
        if summary:
            lines.append(f"   {summary}")
        meta: list[str] = []
        source = _source_name(item)
        if source:
            meta.append(f"来源：{_clip(source, 200)}")
        category = item.get("category")
        if category:
            meta.append(CATEGORY_LABELS.get(category, _clip(category, 100)))
        if meta:
            lines.append("   - " + "｜".join(meta))
        _append_links(lines, item, primary_label="详情", show_links=show_links)
    if requested is not None and requested > visible == limit:
        lines.append(f"…（单条回复最多显示 {limit} 条）")
    return _finish(lines, omitted=len(items) - visible, show_links=show_links)


def iter_watch_notifications(
    matches: list[tuple[dict, list[str]]], *, show_links: bool, max_chars: int
) -> Iterator[tuple[str, int]]:
    """Yield text pages and how many matching stories finish on each page."""

    header = "【AI HOT 动态雷达：命中订阅】\n"
    footer = "\n\n" + (ATTR_TEXT if show_links else ATTR_TEXT_NO_LINK)
    budget = max_chars - len(header) - len(footer)
    body = ""
    count = 0
    for i, (item, reasons) in enumerate(matches, 1):
        lines = []
        lines.append(f"{i}. {_clip(item.get('title')) or '（无标题）'}")
        summary = _clip(item.get("summary"), 300)
        if summary:
            lines.append(f"   {summary}")
        meta: list[str] = []
        source = _source_name(item)
        if source:
            meta.append(f"来源：{_clip(source, 200)}")
        category = item.get("category")
        if category:
            meta.append(CATEGORY_LABELS.get(category, _clip(category, 100)))
        published = (
            item.get("publishedAt")
            or item.get("published_at")
            or item.get("discoveredAt")
        )
        if published:
            meta.append(f"时间：{_beijing_time(published)}")
        if reasons:
            meta.append(f"命中：{'、'.join(_clip(r, 80) for r in reasons)}")
        if meta:
            lines.append("   - " + "｜".join(meta))
        _append_links(lines, item, primary_label="详情", show_links=show_links)
        block = "\n".join(lines)
        if body and len(body) + 1 + len(block) > budget:
            yield header + body + footer, count
            body, count = "", 0
        parts = split_message(block, budget)
        for part in parts[:-1]:
            yield header + part + footer, 0
        body += ("\n" if body else "") + parts[-1]
        count += 1
    if body:
        yield header + body + footer, count


def format_watch_alert(
    matches: list[tuple[dict, list[str]]], *, show_links: bool = True
) -> str:
    """Format a complete watch alert for non-paginated callers."""
    if not matches:
        return "AI HOT：当前没有命中订阅规则的新动态。"
    return "\n".join(
        text
        for text, _ in iter_watch_notifications(
            matches, show_links=show_links, max_chars=MAX_MESSAGE_CHARS
        )
    )


def format_links(entry: dict) -> str:
    """Return clickable API links for a report, a hot topic or its coverage."""
    title = (
        entry.get("title")
        or entry.get("headline")
        or _dict(entry.get("lead")).get("title")
    )
    lines = [f"AI HOT · {_clip(title, 180) or '原刊'}"]
    _append_links(
        lines, entry, indent="", primary_keys=("story", "aihot"), primary_label="AIHOT"
    )
    for index, report in enumerate(_dicts(entry.get("reports"))[:MAX_STORY_REPORTS], 1):
        if url := _link(report, "original", "aihot"):
            source = _source_name(report) or report.get("title")
            lines.append(f"{index}. {_clip(source, 80)}  {url}")
    return "\n".join(lines) if len(lines) > 1 else "AI HOT：暂无可用链接。"


def format_hot_topics(data: dict, *, show_links: bool = True) -> str:
    """Render the current hot-topic board."""

    items = _dicts(data.get("items"))
    if not items:
        return "AI HOT：当前没有热点话题。"
    visible = min(10, len(items))
    lines = [f"AI HOT 热点榜（{data.get('count') or len(items)}）"]
    for topic in items[:visible]:
        title = _clip(topic.get("title")) or "（无标题）"
        lines.append(f"{topic.get('rank', '?')}. {title}")
        meta: list[str] = []
        source = _source_name(topic)
        if source:
            meta.append(f"来源：{_clip(source, 200)}")
        meta.append(f"{topic.get('sourceCount', 0)} 个来源")
        if topic.get("participantCount") is not None:
            meta.append(f"{topic['participantCount']} 位参与者")
        meta.append(f"信号 {topic.get('signalCount', 0)}")
        lines.append("   - " + "｜".join(meta))
        _append_links(
            lines,
            topic,
            primary_keys=("story", "aihot"),
            primary_label="事件",
            show_links=show_links,
        )
    if len(items) > visible:
        lines.append(f"…（榜单另有 {len(items) - visible} 条未显示）")
    if any(topic.get("storyPublicId") for topic in items[:visible]):
        lines.append("\n发送 /aihot story <名次> 查看事件详情")
    return _finish(lines, show_links=show_links)


def daily_sections(report: dict) -> tuple[dict, list[dict]]:
    """Move a repeated lead out of the body, retaining its source and links."""
    lead = _dict(report.get("lead"))
    lead_item = {}
    sections = []
    for section in _dicts(report.get("sections")):
        items = []
        for item in _dicts(section.get("items")):
            if (
                not lead_item
                and lead.get("title")
                and item.get("title") == lead["title"]
                and (
                    not item.get("summary")
                    or item["summary"] == lead.get("leadParagraph")
                )
            ):
                lead_item = item
            else:
                items.append(item)
        if items or not section.get("items"):
            sections.append({**section, "items": items})
    return lead_item, sections


def format_daily(data: dict, *, show_links: bool = True) -> str:
    """Render a daily report with bounded, explicitly counted sections."""

    report = _dict(data.get("report"))
    if not report:
        return "AI HOT：暂无可用的日报。"
    lines = [f"AI HOT 日报 {report.get('date', '')}".rstrip()]
    lead = _dict(report.get("lead"))
    title = _clip(lead.get("title"))
    paragraph = _clip(lead.get("leadParagraph"))
    if title:
        lines.append(title)
    if paragraph:
        lines.append(paragraph)

    lead_item, sections = daily_sections(report)
    if lead_item:
        _append_daily_item(lines, lead_item, show_links=show_links, include_title=False)
    section_visible = min(MAX_DAILY_SECTIONS, len(sections))
    omitted = max(0, len(sections) - section_visible)
    for section in sections[:section_visible]:
        lines.append("")
        lines.append(f"【{_clip(section.get('label'), 100) or '要闻'}】")
        section_items = _dicts(section.get("items"))
        item_visible = min(MAX_DAILY_ITEMS_PER_SECTION, len(section_items))
        for item in section_items[:item_visible]:
            _append_daily_item(lines, item, show_links=show_links)
        if len(section_items) > item_visible:
            lines.append(f"…（本节另有 {len(section_items) - item_visible} 条省略）")

    flashes = _dicts(report.get("flashes"))
    if flashes:
        lines.append("")
        lines.append("【快讯】")
        flash_visible = min(MAX_DAILY_FLASHES, len(flashes))
        for flash in flashes[:flash_visible]:
            _append_daily_item(lines, flash, show_links=show_links)
        if len(flashes) > flash_visible:
            lines.append(f"…（快讯另有 {len(flashes) - flash_visible} 条省略）")
    lines.append("")
    _append_links(lines, report, indent="", primary_label="日报", show_links=show_links)
    return _finish(lines, omitted=omitted, show_links=show_links)


def format_dailies_index(data: dict, *, show_links: bool = True) -> str:
    """Render exactly the API-returned date range, subject to a hard bound."""

    entries = _dicts(data.get("items"))
    if not entries:
        return "AI HOT：暂无日报索引。"
    visible = min(MAX_DAILIES_INDEX_ENTRIES, len(entries))
    lines = ["AI HOT 日报索引"]
    for entry in entries[:visible]:
        date = _clip(entry.get("date"), 80)
        lead = _clip(entry.get("leadTitle"))
        lines.append(f"· {date} {lead}".rstrip())
    return _finish(lines, omitted=max(0, len(entries) - visible), show_links=show_links)


def format_period_report(
    data: dict, *, kind: str, period_key: str, show_links: bool = True
) -> str:
    """Render a weekly or monthly report (headline, overview, sections)."""

    report = _dict(data.get("report"))
    if not report:
        return f"AI HOT：暂无可用的{kind}。"
    period = _clip(report.get(period_key), 40)
    start = _clip(report.get("periodStart"), 40)
    end = _clip(report.get("periodEnd"), 40)
    span = f"（{start} 至 {end}）" if start and end else ""
    lines = [f"AI HOT {kind} {period}{span}".rstrip()]
    for value in (report.get("headline"), report.get("overview")):
        text = _clip(value)
        if text:
            lines.append(text)
    sections = _dicts(report.get("sections"))
    section_visible = min(MAX_DAILY_SECTIONS, len(sections))
    for section in sections[:section_visible]:
        lines.append("")
        lines.append(f"【{_clip(section.get('label'), 100) or '要闻'}】")
        summary = _clip(section.get("summary"))
        if summary:
            lines.append(summary)
        section_items = _dicts(section.get("items"))
        item_visible = min(MAX_DAILY_ITEMS_PER_SECTION, len(section_items))
        for item in section_items[:item_visible]:
            _append_daily_item(
                lines,
                item,
                show_links=show_links,
                summary_chars=MAX_PERIOD_SUMMARY_CHARS,
            )
        if len(section_items) > item_visible:
            lines.append(f"…（本节另有 {len(section_items) - item_visible} 条省略）")
    lines.append("")
    _append_links(lines, report, indent="", primary_label=kind, show_links=show_links)
    return _finish(
        lines, omitted=len(sections) - section_visible, show_links=show_links
    )


def format_period_index(
    data: dict, *, kind: str, period_key: str, show_links: bool = True
) -> str:
    """Render a weekly or monthly index, newest first."""

    entries = _dicts(data.get("items"))
    if not entries:
        return f"AI HOT：暂无{kind}索引。"
    visible = min(MAX_DAILIES_INDEX_ENTRIES, len(entries))
    lines = [f"AI HOT {kind}索引"]
    for entry in entries[:visible]:
        period = _clip(entry.get(period_key), 40)
        lines.append(f"· {period} {_clip(entry.get('headline'))}".rstrip())
    return _finish(lines, omitted=len(entries) - visible, show_links=show_links)


def format_story(data: dict, *, show_links: bool = True) -> str:
    """Render the newest story reports first, matching the API order."""

    story = _dict(data.get("story"))
    if not story:
        return "AI HOT：未找到该事件。"
    title = _clip(story.get("title")) or "（无标题）"
    status = _STATUS_LABELS.get(story.get("status", ""), _clip(story.get("status", "")))
    lines = [f"{title}（{status}）" if status else title]
    digest = _clip(story.get("digest"))
    if digest:
        lines.append(digest)
    latest = _clip(story.get("latest"))
    if latest:
        lines.append(f"最新进展：{latest}")
    lines.append(
        f"· 报道 {story.get('reportCount', 0)} 篇｜来源 {story.get('sourceCount', 0)} 个"
    )
    _append_links(lines, story, indent="", primary_label="详情", show_links=show_links)

    reports = _dicts(story.get("reports"))
    visible = min(MAX_STORY_REPORTS, len(reports))
    if reports:
        lines.append("")
        lines.append("【最近报道时间线】")
    for report in reports[:visible]:
        report_title = _clip(report.get("title")) or "（无标题）"
        timestamp = (
            report.get("publishedAt")
            or report.get("published_at")
            or report.get("date")
        )
        if timestamp:
            report_title += f"（{_beijing_time(timestamp)}）"
        lines.append(f"- {report_title}")
        source = _source_name(report)
        if source:
            lines.append(f"   - 来源：{_clip(source, 200)}")
        _append_links(lines, report, show_links=show_links)
    if len(reports) > visible:
        lines.append(
            f"…（时间线仅显示最近 {visible} 条，另有 {len(reports) - visible} 条省略）"
        )
    return _finish(lines, show_links=show_links)


def _beijing_time(value: Any) -> str:
    """Keep unknown times unknown and convert offset timestamps to Beijing."""

    if not value:
        return "未知"
    try:
        parsed = datetime.fromisoformat(str(value))
        if parsed.tzinfo is None:
            return _clip(value, 80)
        return parsed.astimezone(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return _clip(value, 80)


def _reset_event_time(event: dict) -> datetime:
    """Rank by occurrence, confirmation or announcement, never editorial updates."""

    for value in (
        event.get("occurredOn"),
        event.get("confirmedAt"),
        event.get("createdAt"),
    ):
        if not value:
            continue
        try:
            parsed = datetime.fromisoformat(str(value))
        except ValueError:
            continue
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=ZoneInfo("Asia/Shanghai"))
        return parsed.astimezone(UTC)
    return datetime.min.replace(tzinfo=UTC)


def format_latest_reset(
    data: dict, *, provider: str = "codex", show_links: bool = True
) -> str:
    """Show only the latest event; snapshot update order can include old corrections."""

    display_name, _, _ = _reset_provider_meta(provider)
    events = _dicts(data.get("events"))
    latest = max(events, key=_reset_event_time) if events else None
    return format_codex_resets(
        {**data, "events": [latest] if latest else []},
        1,
        title=f"{display_name} 最新重置",
        provider=provider,
        show_links=show_links,
    )


def format_latest_codex_reset(data: dict, *, show_links: bool = True) -> str:
    """Backward-compatible wrapper for Codex latest reset rendering."""

    return format_latest_reset(data, provider="codex", show_links=show_links)


_RESET_TYPE_LABELS = {
    "direct_reset": "重置（形式未明确）",
    "reset_credit": "发重置卡",
}
_RESET_STATUS_LABELS = {
    "announced": "预告",
    "in_progress": "进行中（尚未确认完成）",
    "confirmed": "已确认",
    "expired_unconfirmed": "预计窗口已过（尚未确认）",
    "likely_completed": "推测已完成（非官方确认）",
}
_RESET_ESTIMATE_BASIS_LABELS = {
    "model": "模型推算",
    "source": "来源时间",
    "source_day": "来源日期推算",
    "history": "历史规律推算",
    "assumed": "默认半日窗口",
}
_RESET_POST_TEXT_KEYS = ("fullText", "text", "fullOriginalText", "originalText")


def _pick(obj: dict, keys: tuple[str, ...]) -> dict:
    return {key: obj.get(key) for key in keys}


def codex_reset_post_view(post: dict) -> dict:
    """Resolve the bounded fields displayed for one source post."""

    return {
        "stage": _clip(post.get("stage"), 80),
        "publishedAt": post.get("publishedAt") or None,
        "text": _clip(
            next(
                (post.get(key) for key in _RESET_POST_TEXT_KEYS if post.get(key)), None
            )
        ),
        "url": _clip(post.get("url"), MAX_LINK_CHARS),
    }


def codex_reset_view(event: dict) -> dict:
    """Resolve exactly the source values one reset entry displays.

    The view contains API values and codes, never rendered labels, so wording
    changes in this module cannot change deduplication fingerprints.  Text is
    normalised with the same clipping the renderer applies.
    """

    presentation = event.get("presentation") or {}
    # A qualified but unknown scope must not fall back to a legacy claim.
    scope = presentation.get("scopeLabel") if presentation else event.get("scope")
    if presentation.get("scopeKnown") is False:
        scope = None
    # Keep conditional scopes that the shorter audience wording would omit.
    audience = ""
    if scope and scope.isascii():
        zh = _clip(presentation.get("audienceZh"))
        names = scope.removeprefix("all ").removesuffix(" users").split(", ")
        if zh.startswith(("所有", "全球")) or all(name in zh for name in names):
            audience = zh
    schedule = event.get("schedule") or {}
    estimate = event.get("estimate") or {}
    confirmation_note = None
    if not event.get("confirmedAt") and event.get("status") == "confirmed":
        confirmation_note = (
            "receipt_review"
            if event.get("confirmationBasis") == "receipt_review"
            else "confirmed"
        )
    posts = event.get("posts") or []
    label = _clip(event.get("displayLabel"))
    return {
        "label": label,
        "type": None if label else event.get("type"),
        "status": presentation.get("status") or event.get("status"),
        "title": _clip(event.get("title")),
        "scope": _clip(scope),
        "audience": audience,
        "products": _clip(presentation.get("productsZh")),
        "reportedAt": presentation.get("reportedAt") or None,
        "schedule": (
            {
                **_pick(schedule, ("from", "through")),
                "label": _clip(schedule.get("label")),
            }
            if schedule
            else None
        ),
        "timeInferred": bool(schedule and presentation.get("timeInferred")),
        "estimate": (
            {
                **_pick(estimate, ("from", "through", "basis")),
                "label": _clip(estimate.get("label")),
                "reason": _clip(estimate.get("reason")),
            }
            if estimate
            else None
        ),
        "occurredOn": _clip(event.get("occurredOn"), 80),
        "confirmedAt": event.get("confirmedAt") or None,
        "confirmationNote": confirmation_note,
        "posts": [codex_reset_post_view(post) for post in posts[:MAX_RESET_POSTS]],
        "postCount": len(posts),
        "url": _clip(event.get("url"), MAX_LINK_CHARS),
    }


def _time_range(part: dict) -> str:
    return part["label"] or (
        f"{_beijing_time(part.get('from'))} 至 {_beijing_time(part.get('through'))}"
    )


def _append_reset_event(lines: list[str], view: dict, *, show_links: bool) -> None:
    label = view["label"] or _RESET_TYPE_LABELS.get(
        view["type"], _RESET_TYPE_LABELS["direct_reset"]
    )
    status = _RESET_STATUS_LABELS.get(view["status"], "未知")
    lines.append(f"\n【{label}｜{status}】{view['title']}")
    lines.append(f"适用范围：{view['audience'] or view['scope'] or '未明确'}")
    if view["products"]:
        lines.append(f"适用产品：{view['products']}")
    if view["reportedAt"]:
        lines.append(
            "开始生效公告时间（非到账或完成时间）：" + _beijing_time(view["reportedAt"])
        )
    if view["schedule"]:
        lines.append(f"原始预告（非实际执行时间）：{_time_range(view['schedule'])}")
        if view["timeInferred"]:
            lines.append("预告时间换算含日期或时区推断。")
    estimate = view["estimate"]
    if estimate:
        lines.append(f"预计生效（仅供参考，以实际到账为准）：{_time_range(estimate)}")
        basis = _RESET_ESTIMATE_BASIS_LABELS.get(estimate["basis"], "未知")
        lines.append(f"预计依据：{basis}")
        if estimate["reason"]:
            lines.append(f"预计说明：{estimate['reason']}")
    lines.append(f"已核实发生日期：{view['occurredOn'] or '未知'}")
    if view["confirmedAt"]:
        lines.append(
            "确认帖时间（非精确执行时间）：" + _beijing_time(view["confirmedAt"])
        )
    elif view["confirmationNote"]:
        basis = "回执核验" if view["confirmationNote"] == "receipt_review" else "已确认"
        lines.append(f"确认依据：{basis}；确认帖时间未知。")
    for post in view["posts"]:
        lines.append(
            f"· {post['stage'] or '来源帖'}（{_beijing_time(post['publishedAt'])}）"
        )
        lines.append("  " + post["text"])
        if post["url"] and show_links:
            lines.append(f"  原帖：{post['url']}")
    if view["postCount"] > MAX_RESET_POSTS:
        lines.append(f"…（另有 {view['postCount'] - MAX_RESET_POSTS} 条来源帖未显示）")
    if view["url"] and show_links:
        lines.append(f"详情：{view['url']}")


def format_codex_resets(
    data: dict,
    show: int = 5,
    *,
    notification: bool = False,
    title: str | None = None,
    provider: str = "codex",
    show_links: bool = True,
) -> str:
    """Render reset events in snapshot order, preserving timing semantics."""

    display_name, source_label, calendar_url = _reset_provider_meta(provider)
    resolved_title = title or f"{display_name} 重置记录"
    events = data.get("events") or []
    visible = min(max(1, show), MAX_RESET_EVENTS, len(events))
    lines = [
        f"AI HOT · {source_label} / {resolved_title}（北京时间）",
        f"上游最近核验：{_beijing_time(data.get('checkedAt'))}",
    ]
    if notification:
        lines.insert(0, "【重置监控：新增或更新】")
    if not events:
        lines.append("暂无公开重置记录。")
    for event in events[:visible]:
        _append_reset_event(lines, codex_reset_view(event), show_links=show_links)
    if show_links:
        lines.append(f"\n日历：{calendar_url}")
    return _finish(lines, omitted=len(events) - visible, show_links=show_links)


def latest_resets(snapshots: dict[str, dict]) -> list[tuple[str, dict]]:
    """List current rollouts and announcements first, then recent confirmations."""
    latest = [
        (provider, max(_dicts(data.get("events")), key=_reset_event_time, default={}))
        for provider, data in snapshots.items()
    ]

    def priority(entry):
        event = entry[1]
        status = _dict(event.get("presentation")).get("status") or event.get("status")
        return status in ("in_progress", "announced"), _reset_event_time(event)

    return sorted(latest, key=priority, reverse=True)


def format_all_latest_resets(
    snapshots: dict[str, dict],
    *,
    failed: list[str] | None = None,
    show_links: bool = True,
) -> str:
    """Render a compact overview of the latest reset event per provider."""

    lines = ["AI HOT · 全平台最新重置状态（北京时间）"]
    for provider, latest in latest_resets(snapshots):
        display_name, _, calendar_url = _reset_provider_meta(provider)
        lines.append(f"\n【{display_name}】")
        if not latest:
            lines.append("暂无公开重置记录。")
            if show_links:
                lines.append(f"日历：{calendar_url}")
            continue
        view = codex_reset_view(latest)
        label = view["label"] or _RESET_TYPE_LABELS.get(
            view["type"], _RESET_TYPE_LABELS["direct_reset"]
        )
        status = _RESET_STATUS_LABELS.get(view["status"], "未知")
        lines.append(f"{label}｜{status}：{view['title'] or '（无标题）'}")
        lines.append(f"适用范围：{view['audience'] or view['scope'] or '未明确'}")
        if view["estimate"]:
            lines.append(f"预计生效：{_time_range(view['estimate'])}")
        elif view["schedule"]:
            lines.append(f"原始预告：{_time_range(view['schedule'])}")
        if view["occurredOn"]:
            lines.append(f"已核实发生日期：{view['occurredOn']}")
        elif view["confirmedAt"]:
            lines.append(f"确认帖时间：{_beijing_time(view['confirmedAt'])}")
        if show_links:
            lines.append(f"详情：{view['url'] or calendar_url}")
    if failed:
        failed_names = "、".join(_reset_provider_meta(p)[0] for p in failed)
        lines.append(f"\n部分重置源暂时查询失败：{failed_names}")
    lines.append(
        "\n发送 /aihot reset <codex|claude|antigravity|grok> 查看完整原帖与详情"
    )
    return _finish(lines, show_links=show_links)


def iter_reset_notifications(
    data: dict,
    *,
    provider: str = "codex",
    show_links: bool = True,
    max_chars: int = MAX_MESSAGE_CHARS,
) -> Iterator[tuple[str, list[str]]]:
    """Paginate notifications without discarding event content.

    Each page carries the IDs whose final lines it contains. An event larger
    than one page is acknowledged only after its last page succeeds.
    """

    _, source_label, calendar_url = _reset_provider_meta(provider)
    display_name = _reset_provider_meta(provider)[0]
    header = (
        "【重置监控：新增或更新】\n"
        f"AI HOT · {source_label} / {display_name} 重置记录（北京时间）\n"
        f"上游最近核验：{_beijing_time(data.get('checkedAt'))}\n"
    )
    footer = "\n\n" + (ATTR_TEXT if show_links else ATTR_TEXT_NO_LINK)
    if show_links:
        footer = f"\n日历：{calendar_url}" + footer
    budget = max(200, max_chars - len(header) - len(footer))
    body = ""
    completed: list[str] = []
    for event in data.get("events", []):
        lines: list[str] = []
        _append_reset_event(lines, codex_reset_view(event), show_links=show_links)
        for raw_line in "\n".join(lines).split("\n"):
            segments = (
                [
                    raw_line[start : start + budget]
                    for start in range(0, len(raw_line), budget)
                ]
                if len(raw_line) > budget
                else [raw_line]
            )
            for line in segments:
                addition = ("\n" if body else "") + line
                if len(body) + len(addition) > budget:
                    yield header + body + footer, completed
                    body, completed = "", []
                    addition = line
                body += addition
        completed.append(event["id"])
    if body or completed:
        yield header + body + footer, completed
