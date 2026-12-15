"""Standalone HTML card template and bounded view-model builders.

Kept free of AstrBot and relative imports so it can be unit-tested in the
plugin's isolated virtualenv.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

CARD_RENDER_OPTIONS = {"full_page": True, "type": "jpeg", "quality": 85}

_CATEGORY_LABELS = {
    "ai-models": "模型",
    "ai-products": "产品",
    "industry": "产业",
    "paper": "论文",
    "tip": "技巧",
    "opinion": "观点",
}
_RESET_PROVIDER_META: dict[str, tuple[str, str]] = {
    "codex": ("Codex", "Tibo / Andrew"),
    "claude": ("Claude", "ClaudeDevs / Lydia"),
    "antigravity": ("Antigravity", "Varun"),
    "grok": ("Grok Bot", "@bot"),
}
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
_RESET_STATUS_TONES = {
    "announced": "blue",
    "in_progress": "amber",
    "confirmed": "green",
    "expired_unconfirmed": "amber",
    "likely_completed": "slate",
}
_RESET_ESTIMATE_BASIS_LABELS = {
    "model": "模型推算",
    "source": "来源时间",
    "source_day": "来源日期推算",
    "history": "历史规律推算",
}
_RESET_POST_TEXT_KEYS = ("fullText", "text", "fullOriginalText", "originalText")

CARD_TEMPLATE_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
* { box-sizing: border-box; margin: 0; }
html { background: #13191c; color: #f2f6f6; font-size: 3.36vw; }
body {
  --mint: #4ce1d1;
  --muted: #a0b1b6;
  --rule: #334045;
  padding: 4.7vw 5.2vw 4vw;
  font: 1rem/1.55 -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", "Noto Sans CJK SC", sans-serif;
  font-variant-numeric: tabular-nums;
  overflow-wrap: anywhere;
}
header, footer, .heading, .label, .status, .row, .stat, .brand { display: flex; align-items: center; }
header, footer, .label, .stat { justify-content: space-between; }
header { padding-bottom: .93rem; border-bottom: 1px solid var(--rule); }
.brand { width: 5.75rem; flex: none; }
.edition { text-align: right; color: #c3d0d3; font-size: .83rem; margin-left: 1rem; }
.heading { gap: .48rem; margin-top: 1.05rem; }
.icon { flex: none; width: 1.44rem; height: 1.44rem; color: var(--mint); }
h1 { font-size: 1.62rem; line-height: 1.32; font-weight: 700; text-wrap: pretty; }
.report h1 { font-size: 1.52rem; }
.lead, .summary, .desc { color: #c4d0d3; margin-top: .45rem; text-align: justify; }
.lead { margin-top: .62rem; }
.reset .lead { font-size: .82rem; color: var(--muted); }
.notice { color: #ffcc83; margin-top: .7rem; }
.label { margin-top: 1.35rem; padding: .48rem 0; color: var(--mint); border-block: 1px solid #355153; }
h2 { font-size: 1.12rem; font-weight: 650; }
.count { font-size: .8rem; color: #9cb7b7; }
article { padding: .86rem 0; }
article + article, .columns { border-top: 1px solid var(--rule); }
h3 { font-size: 1.12rem; font-weight: 650; line-height: 1.42; }
.meta, .columns, footer, .hint { font-size: .8rem; color: var(--muted); }
.meta { margin-top: .35rem; }
.columns { display: flex; padding-top: .56rem; margin-top: .94rem; }
.columns span:last-child { margin-left: auto; }
.rank { flex: 0 0 1.9rem; font: 600 1.04rem/1.4 ui-monospace, monospace; color: #90a0a6; }
.ranked { padding: .76rem 0; }
.ranked .top { color: #ff815b; }
.ranked:nth-of-type(2) .top { color: #ffad69; }
.ranked:nth-of-type(3) .top { color: #efcf83; }
.ranked h3 { font-size: 1.06rem; text-wrap: balance; }
.ranked .meta { font-size: .88rem; }
.ranked .meta { margin-top: .2rem; }
.copy { flex: 1; min-width: 0; }
.signal { flex: 0 0 2.7rem; margin-left: .65rem; text-align: right; font-weight: 600; color: var(--mint); }
.track { margin-top: .24rem; height: .16rem; background: #314144; border-radius: 1rem; }
.track i { display: block; height: 100%; background: currentColor; border-radius: inherit; }
.status { gap: .42rem; margin-bottom: .45rem; font-weight: 600; font-size: .9rem; color: var(--muted); }
.status::before { content: ""; width: .36rem; height: .36rem; border-radius: 50%; background: currentColor; flex: none; }
.green { color: #65e6ad; }
.amber { color: #ffcb7c; }
.blue { color: var(--mint); }
.reset article { margin-top: .85rem; border: none; background: #1e282c; padding: .9rem 1rem; border-radius: .65rem; }
.stat { gap: .7rem; align-items: baseline; padding-top: .44rem; font-size: .94rem; }
.stat:first-of-type { margin-top: .7rem; border-top: 1px solid var(--rule); padding-top: .7rem; }
.stat dt { color: var(--muted); max-width: 48%; flex: none; }
.stat dd { text-align: right; }
.quote { margin-top: .8rem; padding-left: .65rem; color: #cadae0; border-left: .12rem solid #54777b; font-size: .92rem; }
.hint { padding: .65rem 0; color: #b8d4d3; }
footer { margin-top: .5rem; padding-top: .8rem; border-top: 1px solid var(--rule); font-size: .75rem; }
</style>
</head>
<body class="{{ layout }}">
<header>
  <svg class="brand" viewBox="0 0 138 26" fill="none" stroke="currentColor" stroke-width="4.5" aria-label="AIHOT">
    <path d="M3 24 13 2.5h1L24 24 M35 2v22 M48 2v22 M68 2v22 M48 13h20 M113 4h24 M125 4v20"/>
    <path stroke="#30dfcd" d="M103 10a10.5 10.5 0 1 1-7-7"/>
    <circle cx="101.5" cy="4" r="2.6" stroke="none" fill="#30dfcd"/>
  </svg>
  <div class="edition">{{ badge }}</div>
</header>
<div class="heading">
  {% if layout != "report" %}
  <svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
    {% if layout == "hot" %}
    <path fill="#ff895c" stroke="none" d="M12 23C3 23 1 13 7 7c0 2 1 3 2 3 3-3 3-6 2-10 9 5 13 15 7 21-1 1-3 2-6 2Z"/>
    <path fill="#ffdf9b" stroke="none" d="M12 22c-5-1-4-6-1-8 0 1 1 2 1 2 2-2 2-3 2-5 5 6 2 11-2 11Z"/>
    {% elif layout == "watch" %}
    <circle cx="12" cy="12" r="2"/><path d="M21 10a9.2 9.2 0 1 1-7-7M17 11a5.1 5.1 0 1 1-4-4m1 3 7-7"/>
    {% else %}
    <path d="M3 10a9 9 0 1 1 2 8M3 4v6h6m3-3v5l3 2"/>
    {% endif %}
  </svg>
  {% endif %}
  <h1>{{ title }}</h1>
</div>
{% if subtitle %}<p class="lead">{{ subtitle }}</p>{% endif %}
{% if notice %}<p class="notice">{{ notice }}</p>{% endif %}
{% if layout == "hot" and sections %}
<div class="columns"><span class="rank"></span><span>事件 / 报道来源</span><span>信号数</span></div>
{% endif %}
{% for section in sections %}
<section>
  {% if section.title %}
  <div class="label"><h2>{{ section.title }}</h2><span class="count">{{ section["items"]|length }} 条</span></div>
  {% endif %}
  {% if section.summary %}<p class="summary">{{ section.summary }}</p>{% endif %}
  {% for item in section["items"] %}
  <article{% if item.rank %} class="ranked row"{% endif %}>
    {% if item.rank %}<span class="rank{% if item.rank_top %} top{% endif %}">{{ item.rank }}</span>{% endif %}
    <div class="copy">
      {% if item.pill %}<div class="status {{ item.tone }}">{{ item.pill }}</div>{% endif %}
      <h3>{{ item.title }}</h3>
      {% if item.desc %}<p class="desc">{{ item.desc }}</p>{% endif %}
      {% for label, value in item.lines %}
        {% if label %}<dl class="stat"><dt>{{ label }}</dt><dd>{{ value }}</dd></dl>
        {% else %}<p class="quote">{{ value }}</p>{% endif %}
      {% endfor %}
      {% if item.meta %}<p class="meta">{{ item.meta }}</p>{% endif %}
    </div>
    {% if item.rank %}
    <div class="signal">{{ item.signals }}<div class="track"><i style="width: {{ item.percent }}%"></i></div></div>
    {% endif %}
  </article>
  {% endfor %}
  {% if section.omitted %}<p class="meta">另有 {{ section.omitted }} 条未展示</p>{% endif %}
</section>
{% else %}
<p class="lead">暂无可展示的数据。</p>
{% endfor %}
{% if hint %}<div class="hint">{{ hint }}</div>{% endif %}
<footer><span>{{ footer }}</span><span>{{ generated_at }}</span></footer>
</body>
</html>
"""


def _clip(text: Any, limit: int | None = 360) -> str:
    if not text:
        return ""
    flat = " ".join(str(text).split())
    if limit is None or len(flat) <= limit:
        return flat
    return flat[:limit].rstrip() + "…"


def _dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _dicts(value: Any) -> list[dict]:
    if not isinstance(value, list):
        return []
    return [entry for entry in value if isinstance(entry, dict)]


def _source_name(obj: dict | None) -> str:
    source = _dict(obj).get("source")
    if isinstance(source, str):
        return source
    return str(_dict(source).get("name") or "")


def _beijing_time(value: Any) -> str:
    if not value:
        return "未知"
    try:
        parsed = datetime.fromisoformat(str(value))
        if parsed.tzinfo is None:
            return _clip(value, 60)
        return parsed.astimezone(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return _clip(value, 60)


def _generated_clock() -> str:
    return (
        datetime.now(UTC)
        .astimezone(ZoneInfo("Asia/Shanghai"))
        .strftime("北京时间 %Y-%m-%d %H:%M")
    )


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
        "badge": _clip(badge.removeprefix("AI HOT "), 80),
        "title": _clip(title, 180) or "AI HOT",
        "subtitle": _clip(subtitle, 420),
        "notice": _clip(notice, 240),
        "sections": sections or [],
        "footer": "AIHOT · aihot.news",
        "generated_at": _generated_clock(),
    }


def _item_meta(item: dict) -> str:
    parts: list[str] = []
    source = _source_name(item)
    if source:
        parts.append(_clip(source, 100))
    category = item.get("category")
    if category:
        parts.append(_CATEGORY_LABELS.get(category, _clip(category, 60)))
    published = item.get("publishedAt") or item.get("published_at") or item.get("date")
    if published:
        parts.append(_beijing_time(published))
    return "  ·  ".join(parts)


def build_daily_card(data: dict, *, notice: str = "") -> dict[str, Any]:
    """Build card template data for an AI HOT daily report."""

    report = _dict(data.get("report"))
    if not report:
        return _base_card(badge="AI HOT 日报", title="暂无可用的日报", notice=notice)
    lead = _dict(report.get("lead"))
    date = _clip(report.get("date"), 40)
    title = _clip(lead.get("title"), 160) or f"AI HOT 日报 {date}".strip()
    subtitle = _clip(lead.get("leadParagraph"), 400)
    sections: list[dict[str, Any]] = []
    for section in _dicts(report.get("sections")):
        raw_items = _dicts(section.get("items"))
        if not raw_items:
            continue
        sections.append(
            {
                "title": _clip(section.get("label"), 80) or "要闻",
                "summary": "",
                "omitted": max(0, len(raw_items) - 10),
                "items": [
                    {
                        "title": _clip(item.get("title"), 180) or "（无标题）",
                        "desc": _clip(item.get("summary"), 220),
                        "meta": _item_meta(item),
                    }
                    for item in raw_items[:10]
                ],
            }
        )
    flashes = _dicts(report.get("flashes"))
    if flashes:
        sections.append(
            {
                "title": "快讯",
                "omitted": max(0, len(flashes) - 10),
                "summary": "",
                "items": [
                    {
                        "title": _clip(flash.get("title"), 180) or "（无标题）",
                        "desc": "",
                        "meta": _item_meta(flash),
                    }
                    for flash in flashes[:10]
                ],
            }
        )
    badge = f"AI HOT 日报 · {date}" if date else "AI HOT 日报"
    return _base_card(
        badge=badge,
        title=title,
        subtitle=subtitle,
        notice=notice,
        sections=sections,
    )


def build_period_card(
    data: dict, *, kind: str, period_key: str, notice: str = ""
) -> dict[str, Any]:
    """Build card template data for a weekly or monthly report."""

    report = _dict(data.get("report"))
    if not report:
        return _base_card(badge=f"AI HOT {kind}", title=f"暂无可用的{kind}")
    period = _clip(report.get(period_key), 40)
    start = _clip(report.get("periodStart"), 40)
    end = _clip(report.get("periodEnd"), 40)
    span = f"{start} 至 {end}" if start and end else ""
    badge = f"AI HOT {kind}" + (f" · {period}" if period else "")
    if span:
        badge += f"（{span}）"
    title = _clip(report.get("headline"), 180) or f"AI HOT {kind} {period}".strip()
    subtitle = _clip(report.get("overview"), 420)
    sections: list[dict[str, Any]] = []
    for section in _dicts(report.get("sections")):
        raw_items = _dicts(section.get("items"))
        section_summary = _clip(section.get("summary"), 260)
        if not raw_items and not section_summary:
            continue
        sections.append(
            {
                "title": _clip(section.get("label"), 80) or "要闻",
                "summary": section_summary,
                "omitted": max(0, len(raw_items) - 8),
                "items": [
                    {
                        "title": _clip(item.get("title"), 180) or "（无标题）",
                        "desc": _clip(item.get("summary"), 180),
                        "meta": _item_meta(item),
                    }
                    for item in raw_items[:8]
                ],
            }
        )
    return _base_card(
        badge=badge,
        title=title,
        subtitle=subtitle,
        notice=notice,
        sections=sections,
    )


def build_hot_topics_card(data: dict) -> dict[str, Any]:
    """Build card template data for the multi-source Top 10 hot-topic board."""

    items = _dicts(data.get("items"))[:10]
    card_items = []
    peak = max((t.get("signalCount", 0) for t in items), default=0) or 1
    for index, topic in enumerate(items, 1):
        rank = topic.get("rank") or index
        source = _source_name(topic)
        signals = topic.get("signalCount", 0)
        meta = f"报道 {topic.get('sourceCount', 0)} 篇"
        if source:
            meta = f"{_clip(source, 100)}  ·  {meta}"
        card_items.append(
            {
                "rank": str(rank),
                "rank_top": isinstance(rank, int) and rank <= 3,
                "title": _clip(topic.get("title"), 200) or "（无标题）",
                "meta": meta,
                "signals": signals,
                "percent": round(100 * signals / peak),
            }
        )
    sections = [{"title": "", "summary": "", "items": card_items}] if card_items else []
    count = len(items)
    return _base_card(
        layout="hot",
        badge="热点榜",
        title=f"全网热点 Top {count}" if count else "全网热点",
        hint="发送 /aihot story <名次> 查看事件时间线",
        sections=sections,
    )


def _reset_event_time(event: dict) -> datetime:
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


def _format_reset_card_item(event: dict) -> dict[str, Any]:
    presentation = _dict(event.get("presentation"))
    scope = presentation.get("scopeLabel") if presentation else event.get("scope")
    if presentation.get("scopeKnown") is False:
        scope = None
    status_code = str(presentation.get("status") or event.get("status") or "")
    status_label = _RESET_STATUS_LABELS.get(status_code, "未知")
    tone = _RESET_STATUS_TONES.get(status_code, "slate")
    type_label = _clip(event.get("displayLabel")) or _RESET_TYPE_LABELS.get(
        str(event.get("type") or ""), _RESET_TYPE_LABELS["direct_reset"]
    )
    lines = [("适用范围", _clip(scope) or "未明确")]
    if presentation.get("productsZh"):
        lines.append(("适用产品", _clip(presentation.get("productsZh"))))
    if presentation.get("reportedAt"):
        lines.append(
            ("开始生效公告时间", _beijing_time(presentation.get("reportedAt")))
        )
    schedule = _dict(event.get("schedule"))
    if schedule:
        sched_text = _clip(schedule.get("label")) or (
            f"{_beijing_time(schedule.get('from'))} 至 {_beijing_time(schedule.get('through'))}"
        )
        lines.append(("原始预告（非实际执行时间）", sched_text))
    estimate = _dict(event.get("estimate"))
    if estimate:
        est_text = _clip(estimate.get("label")) or (
            f"{_beijing_time(estimate.get('from'))} 至 {_beijing_time(estimate.get('through'))}"
        )
        basis = _RESET_ESTIMATE_BASIS_LABELS.get(
            str(estimate.get("basis") or ""), "未知"
        )
        lines.append(("预计生效（仅供参考）", f"{est_text}（{basis}）"))
        if estimate.get("reason"):
            lines.append(("预计说明", _clip(estimate.get("reason"), 240)))
    lines.append(("已核实发生日期", _clip(event.get("occurredOn"), 60) or "未知"))
    if event.get("confirmedAt"):
        lines.append(("确认帖时间", _beijing_time(event.get("confirmedAt"))))
    for post in _dicts(event.get("posts"))[:3]:
        stage = _clip(post.get("stage"), 40) or "来源帖"
        text = _clip(
            next(
                (post.get(key) for key in _RESET_POST_TEXT_KEYS if post.get(key)),
                None,
            ),
            240,
        )
        if text:
            lines.append(
                ("", f"{stage}（{_beijing_time(post.get('publishedAt'))}）：{text}")
            )
    return {
        "pill": f"{type_label}｜{status_label}",
        "tone": tone,
        "title": _clip(event.get("title"), 180) or "（无标题）",
        "lines": lines,
    }


def build_reset_card(
    data: dict,
    *,
    provider: str = "codex",
    notification: bool = False,
    latest_only: bool = False,
) -> dict[str, Any]:
    """Build card template data for single-provider reset events."""

    display_name, source_label = _RESET_PROVIDER_META.get(
        provider, _RESET_PROVIDER_META["codex"]
    )
    events = _dicts(data.get("events"))
    if latest_only and events:
        events = [max(events, key=_reset_event_time)]
    card_items = [_format_reset_card_item(event) for event in events]
    badge = "重置监控：新增或更新" if notification else f"{source_label} · 额度重置"
    title = f"{display_name} 最新重置" if latest_only else f"{display_name} 重置记录"
    subtitle = f"上游最近核验：{_beijing_time(data.get('checkedAt'))}"
    sections = [{"title": "", "summary": "", "items": card_items}] if card_items else []
    return _base_card(
        layout="reset", badge=badge, title=title, subtitle=subtitle, sections=sections
    )


def build_all_resets_card(
    snapshots: dict[str, dict], *, failed: list[str] | None = None
) -> dict[str, Any]:
    """Build card template data summarizing the latest reset per provider."""

    card_items: list[dict[str, Any]] = []
    for provider, data in snapshots.items():
        display_name, source_label = _RESET_PROVIDER_META.get(
            provider, _RESET_PROVIDER_META["codex"]
        )
        events = _dicts(data.get("events"))
        if not events:
            card_items.append(
                {
                    "pill": f"{display_name} · {source_label}",
                    "tone": "slate",
                    "title": "暂无公开重置记录",
                    "lines": [],
                }
            )
            continue
        latest = max(events, key=_reset_event_time)
        rendered = _format_reset_card_item(latest)
        rendered["pill"] = f"{display_name} · {rendered['pill']}"
        rendered["lines"] = rendered["lines"][:4]
        card_items.append(rendered)
    notice = ""
    if failed:
        names = "、".join(_RESET_PROVIDER_META.get(p, (p, ""))[0] for p in failed)
        notice = f"部分重置源暂时查询失败：{names}"
    sections = [{"title": "", "summary": "", "items": card_items}] if card_items else []
    return _base_card(
        layout="reset",
        badge="额度重置总览",
        title="全平台最新重置状态",
        hint="发送 /aihot reset <平台> 查看详情",
        notice=notice,
        sections=sections,
    )


def build_watch_alert_card(
    matches: list[tuple[dict, list[str]]],
) -> dict[str, Any]:
    """Build card template data for selected-changes radar matches."""

    card_items: list[dict[str, Any]] = []
    for item, reasons in matches:
        meta = _item_meta(item)
        card_items.append(
            {
                "pill": "命中：" + "、".join(_clip(r, 40) for r in reasons)
                if reasons
                else "命中订阅",
                "tone": "blue",
                "title": _clip(item.get("title"), 180) or "（无标题）",
                "desc": _clip(item.get("summary"), 220),
                "meta": meta,
            }
        )
    sections = [{"title": "", "summary": "", "items": card_items}] if card_items else []
    return _base_card(
        layout="watch",
        badge="动态雷达",
        title=f"订阅命中 {len(matches)} 条精选动态",
        sections=sections,
    )
