"""Build the AI HOT card data passed to AstrBot’s Jinja renderer."""

from __future__ import annotations

import re
from base64 import b64encode
from datetime import UTC, datetime
from math import ceil
from pathlib import Path
from typing import Any, NamedTuple
from unicodedata import east_asian_width
from zoneinfo import ZoneInfo

if __package__:
    from . import formatter as fmt
else:
    import formatter as fmt

_ASSETS = Path(__file__).parent / "assets"
CARD_TEMPLATE_HTML = (_ASSETS / "card.html").read_text(encoding="utf-8")
CARD_RENDER_OPTIONS = {"full_page": True, "type": "jpeg", "quality": 93}
_BEIJING = ZoneInfo("Asia/Shanghai")
_ICONS = {
    icon.stem: f"data:image/{mime};base64," + b64encode(icon.read_bytes()).decode()
    for suffix, mime in (("svg", "svg+xml"), ("png", "png"))
    for icon in _ASSETS.glob(f"*/*.{suffix}")
}

_RESET_STATUS_TONES = {
    "announced": "blue",
    "in_progress": "amber",
    "confirmed": "green",
    "expired_unconfirmed": "amber",
    "likely_completed": "slate",
}
_RESET_CARD_STATUS_LABELS = {
    "announced": "预告",
    "in_progress": "进行中 · 待确认",
    "confirmed": "已确认",
    "expired_unconfirmed": "窗口已过 · 待确认",
    "likely_completed": "推测已完成 · 非官方",
}
_RESET_CARD_BASIS_LABELS = {
    **fmt._RESET_ESTIMATE_BASIS_LABELS,
    "assumed": "按半日估算",
}


def _short_time(value: Any) -> str:
    stamp = fmt._beijing_time(value)
    now = datetime.now(_BEIJING)
    if stamp.startswith(now.strftime("%Y-%m-%d ")):
        return stamp[11:]
    return stamp.removeprefix(now.strftime("%Y-"))


def _base_card(
    *,
    layout: str = "report",
    hint: str = "",
    badge: str,
    title: str,
    subtitle: str = "",
    notice: str = "",
    sections: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "layout": layout,
        "hint": hint,
        "badge": fmt._clip(badge.removeprefix("AI HOT "), 80),
        "title": fmt._clip(title, 180) or "AI HOT",
        "subtitle": fmt._clip(subtitle, 420),
        "notice": fmt._clip(notice, 240),
        "sections": sections or [],
        "footer": "AIHOT · aihot.news",
        "generated_at": datetime.now(_BEIJING).strftime("北京时间 %Y-%m-%d %H:%M"),
    }


class RenderedPage(NamedTuple):
    """One rendered image and the number of complete items it contains."""

    image: str
    count: int


def _rows(text: str, columns: int = 26) -> int:
    units = sum(2 if east_asian_width(c) in "WF" else 1.1 for c in text)
    return ceil(units / (2 * columns))


def card_pages(card: dict) -> list[dict]:
    """Pack whole stories into pages based on estimated Chinese text rows.

    The renderer accepts HTML but cannot report its measured layout. Reserve
    room for the first-page lead and repeat section labels after a page break.
    """
    if card["layout"] in ("hot", "overview") or not card["sections"]:
        return [card]
    # Each unit corresponds to roughly 40 pixels at 760 px width.
    first = 9 + 1.5 * _rows(card["title"], 17) + _rows(card["subtitle"])
    first += _rows(card["notice"]) + bool(card.get("lead_meta"))
    if card.get("latest"):
        first += 1 + _rows(card["latest"], 22)
    if card.get("digest"):
        first += 1.5 + sum(0.5 + _rows(p) for p in card["digest"])
    entries = []
    for section in card["sections"]:
        for index, item in enumerate(section["items"] or [None]):
            cost = _rows(section["summary"]) if not index else 0
            if item:
                desc_rows = _rows(item.get("desc", ""))
                if card.get("feed") == "search":
                    desc_rows = min(3, desc_rows)
                cost += 3 + _rows(item["title"], 22) + desc_rows
                if item.get("pill") and not card.get("feed"):
                    cost += max(1, _rows(item["pill"], 20)) + 0.5
                for _, value in item.get("facts", []):
                    cost += _rows(value, 16) + 0.3
                cost += _rows(item.get("reason", ""))
                for _, value in item.get("timeline", []):
                    cost += 1.4 + _rows(value, 22)
                for _, text in item.get("quotes", []):
                    cost += 1.5 + _rows(text, 22)
            entries.append((section, index, item, cost))

    def pack(limit):
        pages = [[]]
        used = first
        for section, index, item, cost in entries:
            heading = 3 if section["title"] else 0
            if pages[-1] and used + cost + (0 if index else heading) > limit:
                pages.append([])
                used = 6
            if not index or not pages[-1]:
                pages[-1].append(
                    {
                        "title": section["title"],
                        "offset": index,
                        "count": len(section["items"]),
                        "summary": "" if index else section["summary"],
                        "items": [],
                    }
                )
                used += heading
            if item:
                pages[-1][-1]["items"].append(item)
            used += cost
        return pages

    # Lower the height ceiling without increasing the number of messages.
    low, high = 1, 76
    pages = pack(high)
    while len(pages) > 1 and low < high:
        middle = (low + high) // 2
        candidate = pack(middle)
        if len(candidate) <= len(pages):
            high, pages = middle, candidate
        else:
            low = middle + 1
    result = []
    for i, sections in enumerate(pages, 1):
        page = {**card, "sections": sections, "page": i, "total": len(pages)}
        if i != len(pages) and not card.get("feed"):
            page.pop("link_hint", None)
        result.append(page)
    return result


def _source_label(name: str) -> str:
    name = re.sub(r"（[^（）]*(?:RSS|网页)）$", "", name)
    if name.startswith("X："):
        name = re.split(r"（| \(@", name.removeprefix("X："), maxsplit=1)[0]
        return "X · " + fmt._clip(name, 32)
    return fmt._clip(name, 48)


def _item_meta(item: dict, *, include_category: bool = True) -> str:
    parts = []
    if source := fmt._source_name(item):
        parts.append(_source_label(source))
    if include_category and (category := item.get("category")):
        parts.append(fmt.CATEGORY_LABELS.get(category, category))
    if (
        published := item.get("publishedAt")
        or item.get("published_at")
        or item.get("date")
    ):
        parts.append(_short_time(published))
    return "  ·  ".join(parts)


def _report_section(section: dict, *, flash: bool = False) -> dict:
    return {
        "title": fmt._clip(section.get("label"), 80) or "要闻",
        "summary": fmt._clip(section.get("summary"), 260),
        "items": [
            {
                "title": fmt._clip(item.get("title"), 180) or "（无标题）",
                "desc": "" if flash else fmt._clip(item.get("summary")),
                "meta": _item_meta(item),
            }
            for item in fmt._dicts(section.get("items"))
        ],
    }


def build_daily_card(data: dict, *, notice: str = "") -> dict[str, Any]:
    """Build a daily edition, showing the lead story once with its source."""
    report = fmt._dict(data.get("report"))
    if not report:
        return _base_card(badge="日报", title="暂无日报", notice=notice)
    lead = fmt._dict(report.get("lead"))
    date = fmt._clip(report.get("date"), 40)
    lead_item, body = fmt.daily_sections(report)
    sections = [_report_section(section) for section in body if section["items"]]
    count = sum(len(s["items"]) for s in sections) + bool(lead_item)
    flashes = fmt._dicts(report.get("flashes"))
    stats = [f"{count} 条要闻"] if count else []
    if flashes:
        sections.append(
            _report_section({"label": "快讯", "items": flashes}, flash=True)
        )
        stats.append(f"{len(flashes)} 条快讯")
    card = _base_card(
        layout="daily",
        badge=f"日报 · {date}" if date else "日报",
        title=lead.get("title") or f"AI HOT 日报 {date}".strip(),
        subtitle=lead.get("leadParagraph"),
        notice=notice,
        sections=sections,
    )
    card.update(lead_meta=_item_meta(lead_item), stats=stats)
    if fmt._link(report, "aihot"):
        card["link_hint"] = f"/aihot link daily {date}"
    return card


def build_period_card(
    data: dict, *, kind: str, period_key: str, notice: str = ""
) -> dict[str, Any]:
    """Build a weekly or monthly edition with the API's coverage dates."""
    report = fmt._dict(data.get("report"))
    if not report:
        return _base_card(badge=kind, title=f"暂无{kind}", notice=notice)
    period = fmt._clip(report.get(period_key), 40)
    start, end = report.get("periodStart"), report.get("periodEnd")
    sections = [
        _report_section(section)
        for section in fmt._dicts(report.get("sections"))
        if section.get("items") or section.get("summary")
    ]
    count = sum(len(s["items"]) for s in sections)
    card = _base_card(
        layout=period_key,
        badge=f"{kind} · {period}" if period else kind,
        title=report.get("headline") or f"AI HOT {kind} {period}".strip(),
        subtitle=report.get("overview"),
        notice=notice,
        sections=sections,
    )
    card.update(
        stats=[f"{len(sections)} 个栏目", f"{count} 条要闻"],
        span=f"{start} 至 {end}" if start and end else "",
    )
    if fmt._link(report, "aihot"):
        command = "weekly" if period_key == "week" else "monthly"
        card["link_hint"] = f"/aihot link {command} {period}"
    return card


def build_hot_topics_card(data: dict) -> dict[str, Any]:
    """Build card template data for the multi-source Top 10 hot-topic board."""

    items = fmt._dicts(data.get("items"))[:10]
    card_items = []
    peak = max((t.get("signalCount", 0) for t in items), default=0) or 1
    for index, topic in enumerate(items, 1):
        rank = topic.get("rank") or index
        source = fmt._source_name(topic)
        avatars = {}
        sources = topic.get("sourceCount", 0)
        for name in [source, *topic.get("sourceNames", [])]:
            if len(avatars) == min(3, sources):
                break
            if not name:
                continue
            brand = re.split(
                r"[：·（ ]", name.lower().removeprefix("the "), maxsplit=1
            )[0]
            if brand == "it之家":
                brand = "ithome"
            label = {"decoder": "TD", "404": "404", "ars": "Ars"}.get(
                brand, name[:2].upper()
            )
            avatars[brand] = {"icon": _ICONS.get(brand), "label": label, "brand": brand}
        signals = topic.get("signalCount", 0)
        meta = f"{sources} 个来源"
        if source:
            meta = f"{_source_label(source)}  ·  {meta}"
        card_items.append(
            {
                "rank": str(rank),
                "rank_top": isinstance(rank, int) and rank <= 3,
                "title": fmt._clip(topic.get("title"), 200) or "（无标题）",
                "meta": meta,
                "avatars": list(avatars.values()),
                "more_sources": max(0, sources - len(avatars)),
                "signals": signals,
                "percent": round(100 * signals / peak),
            }
        )
    sections = [{"title": "", "summary": "", "items": card_items}] if card_items else []
    count = len(items)
    card = _base_card(
        layout="hot",
        badge="热点榜",
        title=f"AI 热点 Top {count}" if count else "AI 热点",
        hint="查看详情　/aihot story <名次>"
        if any(t.get("storyPublicId") for t in items)
        else "",
        sections=sections,
    )
    if any(t.get("links") for t in items):
        card["link_hint"] = "/aihot link <名次>"
    return card


def build_story_card(data: dict) -> dict[str, Any]:
    """Show the AI digest and most recent coverage in the order provided."""
    story = fmt._dict(data.get("story"))
    if not story:
        return _base_card(badge="事件追踪", title="未找到该事件")
    reports = fmt._dicts(story.get("reports"))
    count = story.get("reportCount", len(reports))
    items = [
        {
            "title": fmt._clip(report.get("title"), 180) or "（无标题）",
            "source": _source_label(fmt._source_name(report)),
            "first_party": fmt._dict(report.get("source")).get("firstParty"),
            "published": _short_time(report["publishedAt"])
            if report.get("publishedAt")
            else "",
            "number": index,
        }
        for index, report in enumerate(reports[: fmt.MAX_STORY_REPORTS], 1)
    ]
    card = _base_card(
        layout="story",
        badge="事件追踪",
        title=story.get("title") or "事件详情",
        sections=[{"title": "最近报道", "summary": "", "items": items}]
        if items
        else [],
    )
    card.update(
        status=fmt._STATUS_LABELS.get(story.get("status"), "详情"),
        stats=[f"{count} 篇报道", f"{story.get('sourceCount', 0)} 个来源"],
        latest=fmt._clip(story.get("latest"), 180),
        latest_at=_short_time(story.get("latestAt")) if story.get("latestAt") else "",
        digest_at=_short_time(story.get("digestUpdatedAt"))
        if story.get("digestUpdatedAt")
        else "",
        digest=[
            fmt._clip(line)
            for line in (story.get("digest") or "").splitlines()
            if line.strip()
        ],
        report_count=count,
    )
    if fmt._link(story, "aihot"):
        card["link_hint"] = "/aihot link story"
    return card


def _format_reset_card_item(
    event: dict, provider: str, *, overview: bool = False
) -> dict:
    view = fmt.codex_reset_view(event)
    status = view["status"]
    label = view["label"] or fmt._RESET_TYPE_LABELS.get(view["type"], "重置")
    status_label = _RESET_CARD_STATUS_LABELS.get(status, "未知")
    display_name = fmt.RESET_PROVIDERS[provider]["name"]
    title = (view["title"] or label).removeprefix(display_name + " ")
    scope = view["audience"] or view["scope"]
    item = {
        "icon": _ICONS.get(provider),
        "provider": display_name,
        "pill": status_label,
        "tone": _RESET_STATUS_TONES.get(status, "slate"),
        "title": fmt._clip(title, 180),
    }

    schedule, estimate = view["schedule"], view["estimate"]
    occurred, confirmed = view["occurredOn"], view["confirmedAt"]
    if overview:
        facts = []
        if scope:
            facts.append(("适用范围", scope))
        if occurred:
            facts.append(("核实日期", _short_time(occurred)))
        elif confirmed:
            facts.append(("确认帖", _short_time(confirmed)))
        elif estimate:
            facts.append(("预计生效", fmt._time_range(estimate)))
        elif schedule:
            facts.append(("原始预告", fmt._time_range(schedule)))
        item["facts"] = facts
        return item

    facts = [("适用范围", scope or "未明确")]
    if view["products"]:
        facts.append(("适用产品", view["products"]))
    if view["confirmationNote"] == "receipt_review":
        facts.append(("确认依据", "到账回执核验"))
    timeline = []
    if view["reportedAt"]:
        timeline.append(("公告发布 · 非到账时间", _short_time(view["reportedAt"])))
    if schedule:
        timing = "含推断" if view["timeInferred"] else "非实际执行"
        timeline.append((f"预告窗口 · {timing}", fmt._time_range(schedule)))
    if estimate:
        basis = _RESET_CARD_BASIS_LABELS.get(estimate["basis"], "仅供参考")
        timeline.append((f"预计生效 · {basis}", fmt._time_range(estimate)))
    if occurred:
        timeline.append(("核实日期", _short_time(occurred)))
    if confirmed:
        timeline.append(("确认帖 · 非执行时间", _short_time(confirmed)))
    quotes = []
    for post in view["posts"]:
        if post["text"]:
            caption = post["stage"] or "来源帖"
            if post["publishedAt"] and post["publishedAt"] != confirmed:
                caption += " · " + _short_time(post["publishedAt"])
            quotes.append((caption, fmt._clip(post["text"], 240)))
    item.update(
        facts=facts,
        timeline=timeline,
        quotes=quotes,
        reason=fmt._clip(estimate.get("reason"), 240) if estimate else "",
    )
    return item


def build_reset_card(
    data: dict,
    *,
    provider: str = "codex",
    notification: bool = False,
    latest_only: bool = False,
) -> dict[str, Any]:
    """Build card template data for single-provider reset events."""

    display_name, source_label, _ = fmt._reset_provider_meta(provider)
    events = fmt._dicts(data.get("events"))
    if latest_only and events:
        events = [max(events, key=fmt.reset_event_time)]
    card_items = [_format_reset_card_item(event, provider) for event in events]
    badge = "额度重置更新" if notification else f"{source_label} · 额度重置"
    title = f"{display_name} 最新重置" if latest_only else f"{display_name} 重置记录"
    subtitle = (
        f"上游检查于 {_short_time(data['checkedAt'])}" if data.get("checkedAt") else ""
    )
    sections = [{"title": "", "summary": "", "items": card_items}] if card_items else []
    card = _base_card(
        layout="reset", badge=badge, title=title, subtitle=subtitle, sections=sections
    )
    if latest_only:
        card["link_hint"] = f"/aihot link {provider}"
    return card


def build_all_resets_card(
    snapshots: dict[str, dict], *, failed: list[str] | None = None
) -> dict[str, Any]:
    """Build card template data summarizing the latest reset per provider."""

    card_items: list[dict[str, Any]] = []
    for provider, latest in fmt.latest_resets(snapshots):
        if latest:
            card_items.append(_format_reset_card_item(latest, provider, overview=True))
        else:
            card_items.append(
                {
                    "provider": fmt.RESET_PROVIDERS[provider]["name"],
                    "icon": _ICONS[provider],
                    "pill": "暂无记录",
                    "tone": "slate",
                    "title": "近期无公开记录",
                }
            )
    notice = ""
    if failed:
        names = "、".join(fmt.RESET_PROVIDERS[p]["name"] for p in failed)
        notice = f"以下重置源暂时没查到：{names}"
    sections = [{"title": "", "summary": "", "items": card_items}] if card_items else []
    return _base_card(
        layout="overview",
        badge="重置总览",
        title="各平台最新重置",
        hint="发 /aihot reset codex 看详情，平台名可替换",
        notice=notice,
        sections=sections,
    )


def _feed_item(item: dict, pill: str, hits: list[str], *, query: bool = False) -> dict:
    title = fmt._clip(item.get("title"), 180) or "（无标题）"
    desc = fmt._clip(item.get("summary"))
    if query and _rows(title, 23) > 1:
        # Prefer a clause boundary when both sides fit on a line.
        for separator in ("，", "："):
            left, _, right = title.partition(separator)
            if (
                min(len(left), len(right)) >= 6
                and _rows(left, 22) == _rows(right, 22) == 1
            ):
                title = left + separator + "\n" + right
                break

    pattern = (
        re.compile("(" + "|".join(map(re.escape, hits)) + ")", re.IGNORECASE)
        if hits
        else None
    )
    # Highlight one occurrence per search result and all radar matches.
    maxsplit = 1 if query else 0
    title_parts = pattern.split(title, maxsplit=maxsplit) if pattern else [title]
    if query and len(title_parts) > 1:
        pattern = None
    if (
        query
        and pattern
        and (hit := pattern.search(desc))
        and _rows(desc[: hit.end()]) > 2
    ):
        start = max(desc.rfind("。", 0, hit.start()) + 1, hit.start() - 24)
        if start:
            desc = "…" + desc[start:].lstrip()
    desc = fmt._clip(desc, 300)
    return {
        "pill": pill,
        "tone": item.get("category") or "blue",
        "title": title,
        "desc": desc,
        "title_parts": title_parts,
        "desc_parts": pattern.split(desc, maxsplit=maxsplit) if pattern else [desc],
    }


def build_items_card(
    data: dict,
    show: int,
    *,
    category: str | None = None,
    window: str = "7d",
    requested: int | None = None,
    keyword: str = "",
) -> dict | None:
    """Build a selection or search card, leaving empty replies to the text formatter."""
    items = fmt._dicts(data.get("items"))[:show]
    if not items:
        return None
    hits = [keyword] if keyword else []
    rows = []
    for number, item in enumerate(items, 1):
        label = fmt.CATEGORY_LABELS.get(item.get("category"), "动态")
        row = _feed_item(item, label, hits, query=True)
        row["number"] = number
        row["source"] = _source_label(fmt._source_name(item))
        if published := item.get("publishedAt"):
            prefix = "发布 " if data.get("site_timeline") else ""
            row["time"] = prefix + _short_time(published)
        elif discovered := item.get("discoveredAt"):
            row["time"] = "收录 " + _short_time(discovered)
        rows.append(row)
    unit = {"m": "分钟", "h": "小时", "d": "天"}[window[-1]]
    period = f"近 {window[:-1]} {unit}"
    if data.get("site_timeline"):
        period = "官网" + period
    title = (
        f"搜索「{keyword}」"
        if keyword
        else (
            f"{fmt.CATEGORY_LABELS[category]} · 精选"
            if category in fmt.CATEGORY_LABELS
            else "精选动态"
        )
    )
    card = _base_card(
        layout="watch",
        badge=f"{period} · {len(rows)} 条",
        title=title,
        notice=f"本次最多展示 {show} 条"
        if requested and requested > show == len(rows)
        else "",
        sections=[{"title": "", "summary": "", "items": rows}],
    )
    card["feed"] = "search" if keyword else "items"
    card["link_hint"] = f"/aihot link {card['feed']} [序号]"
    return card


def build_watch_alert_card(
    matches: list[tuple[dict, list[str]]],
    *,
    keywords: tuple[str, ...] | list[str] = (),
) -> dict[str, Any]:
    """Build card template data for selected-changes radar matches."""

    card_items: list[dict[str, Any]] = []
    for item, reasons in matches:
        category = fmt.CATEGORY_LABELS.get(item.get("category"))
        category_hit = category in reasons and category not in keywords
        hits = sorted(
            (word for word in keywords if word in reasons), key=len, reverse=True
        )
        labels = []
        if category_hit:
            labels.append(f"分类 · {category}")
        if hits:
            labels.append("关键词 · " + "、".join(hits))
        pill = "　".join(labels) or "命中 · " + "、".join(reasons)
        row = _feed_item(item, pill, hits)
        row["meta"] = _item_meta(item, include_category=not category_hit)
        if published := item.get("publishedAt"):
            stamp = datetime.fromisoformat(published)
            minutes = int((datetime.now(UTC) - stamp).total_seconds() // 60)
            if 0 <= minutes < 60:
                row["time"] = f"{minutes} 分钟前" if minutes else "刚刚"
            elif minutes >= 60:
                row["time"] = (
                    f"{minutes // 60} 小时前"
                    if minutes < 1440
                    else f"{minutes // 1440} 天前"
                )
        card_items.append(row)
    sections = [{"title": "", "summary": "", "items": card_items}] if card_items else []
    return _base_card(
        layout="watch",
        badge="动态雷达",
        title=f"命中 {len(matches)} 条精选动态",
        sections=sections,
    )
