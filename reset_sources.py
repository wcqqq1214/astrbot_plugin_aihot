"""Shared AI HOT reset sources and event chronology."""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

RESET_PROVIDERS = {
    key: {
        "name": name,
        "source": source,
        "path": f"/api/v1/{slug}-resets",
        "calendar_url": f"https://aihot.news/{slug}-reset",
    }
    for key, name, source, slug in (
        ("codex", "Codex", "Tibo / Andrew", "codex"),
        ("claude", "Claude", "ClaudeDevs / Lydia", "claude"),
        ("antigravity", "Antigravity", "Varun", "antigravity"),
        ("grok", "Grok Bot", "@bot", "grok-bot"),
        ("minimax", "MiniMax", "Ronny / 葬AI", "minimax"),
    )
}


def reset_event_time(event: dict) -> datetime:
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
