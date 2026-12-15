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
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body {
    width: 760px;
    background: #F4F6FA;
    color: #111827;
    font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", "Noto Sans CJK SC", sans-serif;
    padding: 24px;
    line-height: 1.55;
  }
  .card {
    background: #FFFFFF;
    border: 1px solid #E5E7EB;
    border-radius: 16px;
    overflow: hidden;
    box-shadow: 0 8px 24px rgba(15, 23, 42, 0.06);
  }
  .header {
    background: linear-gradient(135deg, #0F172A 0%, #1E293B 100%);
    color: #F8FAFC;
    padding: 24px 28px;
  }
  .badge {
    display: inline-block;
    font-size: 12px;
    font-weight: 600;
    letter-spacing: 0.04em;
    color: #93C5FD;
    background: rgba(59, 130, 246, 0.16);
    border: 1px solid rgba(147, 197, 253, 0.28);
    padding: 3px 10px;
    border-radius: 999px;
    margin-bottom: 10px;
  }
  .title {
    font-size: 22px;
    font-weight: 700;
    line-height: 1.35;
    color: #FFFFFF;
  }
  .subtitle {
    margin-top: 8px;
    font-size: 14px;
    color: #CBD5E1;
    line-height: 1.55;
  }
  .notice {
    background: #FFFBEB;
    border-bottom: 1px solid #FDE68A;
    color: #92400E;
    font-size: 13px;
    padding: 10px 28px;
  }
  .content {
    padding: 20px 28px 24px;
  }
  .section {
    margin-bottom: 22px;
  }
  .section:last-child {
    margin-bottom: 0;
  }
  .section-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    margin-bottom: 10px;
    padding-bottom: 6px;
    border-bottom: 2px solid #F1F5F9;
  }
  .section-title {
    font-size: 15px;
    font-weight: 700;
    color: #0F172A;
  }
  .section-summary {
    font-size: 13px;
    color: #475569;
    margin-bottom: 10px;
  }
  .item {
    background: #F8FAFC;
    border: 1px solid #E2E8F0;
    border-radius: 10px;
    padding: 12px 14px;
    margin-bottom: 10px;
  }
  .item:last-child {
    margin-bottom: 0;
  }
  .item-top {
    display: flex;
    align-items: flex-start;
    gap: 8px;
  }
  .rank {
    flex-shrink: 0;
    min-width: 24px;
    height: 24px;
    padding: 0 6px;
    border-radius: 6px;
    background: #E2E8F0;
    color: #334155;
    font-size: 12px;
    font-weight: 700;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    margin-top: 1px;
  }
  .rank.top {
    background: #DC2626;
    color: #FFFFFF;
  }
  .item-title-wrap {
    flex: 1;
    min-width: 0;
  }
  .item-title {
    font-size: 14px;
    font-weight: 600;
    color: #0F172A;
    word-break: break-word;
  }
  .pill {
    display: inline-block;
    font-size: 11px;
    font-weight: 600;
    padding: 2px 8px;
    border-radius: 999px;
    margin-bottom: 5px;
    margin-right: 6px;
  }
  .pill.blue { background: #DBEAFE; color: #1D4ED8; }
  .pill.green { background: #DCFCE7; color: #15803D; }
  .pill.amber { background: #FEF3C7; color: #B45309; }
  .pill.red { background: #FEE2E2; color: #B91C1C; }
  .pill.slate { background: #E2E8F0; color: #334155; }
  .item-desc {
    margin-top: 5px;
    font-size: 13px;
    color: #475569;
    word-break: break-word;
  }
  .item-lines {
    margin-top: 6px;
    font-size: 12.5px;
    color: #334155;
  }
  .item-line {
    margin-top: 3px;
    word-break: break-word;
  }
  .item-meta {
    margin-top: 6px;
    font-size: 12px;
    color: #64748B;
  }
  .empty {
    font-size: 14px;
    color: #64748B;
    text-align: center;
    padding: 24px 0;
  }
  .footer {
    background: #F8FAFC;
    border-top: 1px solid #E5E7EB;
    padding: 12px 28px;
    display: flex;
    justify-content: space-between;
    font-size: 12px;
    color: #64748B;
  }
</style>
</head>
<body>
  <div class="card">
    <div class="header">
      {% if badge %}<div class="badge">{{ badge }}</div>{% endif %}
      <div class="title">{{ title }}</div>
      {% if subtitle %}<div class="subtitle">{{ subtitle }}</div>{% endif %}
    </div>
    {% if notice %}
    <div class="notice">{{ notice }}</div>
    {% endif %}
    <div class="content">
      {% if not sections %}
      <div class="empty">暂无可展示的数据。</div>
      {% endif %}
      {% for section in sections %}
      <div class="section">
        {% if section.title %}
        <div class="section-head">
          <div class="section-title">{{ section.title }}</div>
        </div>
        {% endif %}
        {% if section.summary %}
        <div class="section-summary">{{ section.summary }}</div>
        {% endif %}
        {% for item in section["items"] %}
        <div class="item">
          <div class="item-top">
            {% if item.rank %}
            <span class="rank {{ 'top' if item.rank_top else '' }}">{{ item.rank }}</span>
            {% endif %}
            <div class="item-title-wrap">
              {% if item.pill %}
              <span class="pill {{ item.tone or 'slate' }}">{{ item.pill }}</span>
              {% endif %}
              <div class="item-title">{{ item.title }}</div>
            </div>
          </div>
          {% if item.desc %}
          <div class="item-desc">{{ item.desc }}</div>
          {% endif %}
          {% if item.lines %}
          <div class="item-lines">
            {% for line in item.lines %}
            <div class="item-line">{{ line }}</div>
            {% endfor %}
          </div>
          {% endif %}
          {% if item.meta %}
          <div class="item-meta">{{ item.meta }}</div>
          {% endif %}
        </div>
        {% endfor %}
      </div>
      {% endfor %}
    </div>
    <div class="footer">
      <span>{{ footer }}</span>
      <span>{{ generated_at }}</span>
    </div>
  </div>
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
    badge: str,
    title: str,
    subtitle: str = "",
    notice: str = "",
    sections: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "badge": _clip(badge, 80),
        "title": _clip(title, 180) or "AI HOT",
        "subtitle": _clip(subtitle, 420),
        "notice": _clip(notice, 240),
        "sections": sections or [],
        "footer": "数据来源：AI HOT（aihot.news）",
        "generated_at": _generated_clock(),
    }


def _item_meta(item: dict) -> str:
    parts: list[str] = []
    source = _source_name(item)
    if source:
        parts.append(f"来源：{_clip(source, 100)}")
    category = item.get("category")
    if category:
        parts.append(_CATEGORY_LABELS.get(category, _clip(category, 60)))
    published = item.get("publishedAt") or item.get("published_at") or item.get("date")
    if published:
        parts.append(_beijing_time(published))
    return "｜".join(parts)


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
    for section in _dicts(report.get("sections"))[:8]:
        raw_items = _dicts(section.get("items"))[:10]
        if not raw_items:
            continue
        sections.append(
            {
                "title": _clip(section.get("label"), 80) or "要闻",
                "summary": "",
                "items": [
                    {
                        "title": _clip(item.get("title"), 180) or "（无标题）",
                        "desc": _clip(item.get("summary"), 220),
                        "meta": _item_meta(item),
                    }
                    for item in raw_items
                ],
            }
        )
    flashes = _dicts(report.get("flashes"))[:10]
    if flashes:
        sections.append(
            {
                "title": "快讯",
                "summary": "",
                "items": [
                    {
                        "title": _clip(flash.get("title"), 180) or "（无标题）",
                        "desc": "",
                        "meta": _item_meta(flash),
                    }
                    for flash in flashes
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
    for section in _dicts(report.get("sections"))[:8]:
        raw_items = _dicts(section.get("items"))[:8]
        section_summary = _clip(section.get("summary"), 260)
        if not raw_items and not section_summary:
            continue
        sections.append(
            {
                "title": _clip(section.get("label"), 80) or "要闻",
                "summary": section_summary,
                "items": [
                    {
                        "title": _clip(item.get("title"), 180) or "（无标题）",
                        "desc": _clip(item.get("summary"), 180),
                        "meta": _item_meta(item),
                    }
                    for item in raw_items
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
    for index, topic in enumerate(items, 1):
        rank = topic.get("rank") or index
        source = _source_name(topic)
        meta_parts = []
        if source:
            meta_parts.append(f"来源：{_clip(source, 100)}")
        meta_parts.append(f"报道 {topic.get('sourceCount', 0)} 篇")
        meta_parts.append(f"信号 {topic.get('signalCount', 0)}")
        card_items.append(
            {
                "rank": str(rank),
                "rank_top": isinstance(rank, int) and rank <= 3,
                "title": _clip(topic.get("title"), 200) or "（无标题）",
                "meta": "｜".join(meta_parts),
            }
        )
    sections = [{"title": "", "summary": "", "items": card_items}] if card_items else []
    count = data.get("count") or len(items)
    return _base_card(
        badge="AI HOT 热点榜",
        title=f"全网 AI 热点事件 Top {count}" if count else "AI HOT 热点榜",
        subtitle="发送 /aihot story <名次> 可查看完整事件时间线",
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
    lines: list[str] = [f"适用范围：{_clip(scope) or '未明确'}"]
    if presentation.get("productsZh"):
        lines.append(f"适用产品：{_clip(presentation.get('productsZh'))}")
    if presentation.get("reportedAt"):
        lines.append(
            f"开始生效公告时间：{_beijing_time(presentation.get('reportedAt'))}"
        )
    schedule = _dict(event.get("schedule"))
    if schedule:
        sched_text = _clip(schedule.get("label")) or (
            f"{_beijing_time(schedule.get('from'))} 至 {_beijing_time(schedule.get('through'))}"
        )
        lines.append(f"原始预告（非实际执行时间）：{sched_text}")
    estimate = _dict(event.get("estimate"))
    if estimate:
        est_text = _clip(estimate.get("label")) or (
            f"{_beijing_time(estimate.get('from'))} 至 {_beijing_time(estimate.get('through'))}"
        )
        basis = _RESET_ESTIMATE_BASIS_LABELS.get(
            str(estimate.get("basis") or ""), "未知"
        )
        lines.append(f"预计生效（仅供参考）：{est_text}（{basis}）")
        if estimate.get("reason"):
            lines.append(f"预计说明：{_clip(estimate.get('reason'), 240)}")
    lines.append(f"已核实发生日期：{_clip(event.get('occurredOn'), 60) or '未知'}")
    if event.get("confirmedAt"):
        lines.append(f"确认帖时间：{_beijing_time(event.get('confirmedAt'))}")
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
                f"· {stage}（{_beijing_time(post.get('publishedAt'))}）：{text}"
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
    else:
        events = events[:10]
    card_items = [_format_reset_card_item(event) for event in events]
    badge = "重置监控：新增或更新" if notification else f"{source_label} · 额度重置"
    title = f"{display_name} 最新重置" if latest_only else f"{display_name} 重置记录"
    subtitle = f"上游最近核验：{_beijing_time(data.get('checkedAt'))}"
    sections = [{"title": "", "summary": "", "items": card_items}] if card_items else []
    return _base_card(badge=badge, title=title, subtitle=subtitle, sections=sections)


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
        badge="AI HOT 额度重置总览",
        title="全平台最新重置状态",
        subtitle="发送 /aihot reset <codex|claude|antigravity|grok> 查看完整原帖与详情",
        notice=notice,
        sections=sections,
    )


def build_watch_alert_card(
    matches: list[tuple[dict, list[str]]],
) -> dict[str, Any]:
    """Build card template data for selected-changes radar matches."""

    card_items: list[dict[str, Any]] = []
    for item, reasons in matches[:12]:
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
        badge="AI HOT 动态雷达",
        title=f"发现 {len(matches)} 条命中订阅的精选动态",
        subtitle="基于 AI HOT 精选增量变更流实时追踪",
        sections=sections,
    )
