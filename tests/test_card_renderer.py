from __future__ import annotations

import unittest

from card_renderer import (
    CARD_RENDER_OPTIONS,
    CARD_TEMPLATE_HTML,
    build_all_resets_card,
    build_daily_card,
    build_hot_topics_card,
    build_period_card,
    build_reset_card,
    build_watch_alert_card,
)


class CardRendererTests(unittest.TestCase):
    def test_template_and_options_are_safe_and_playwright_compatible(self) -> None:
        self.assertNotIn("| safe", CARD_TEMPLATE_HTML)
        self.assertEqual(CARD_RENDER_OPTIONS["type"], "jpeg")
        self.assertIn("quality", CARD_RENDER_OPTIONS)

    def test_all_card_builders_produce_bounded_sections(self) -> None:
        daily = build_daily_card(
            {
                "report": {
                    "date": "2026-12-15",
                    "lead": {"title": "今日头条", "leadParagraph": "导语"},
                    "sections": [
                        {
                            "label": "模型",
                            "items": [
                                {
                                    "title": f"Item {i}",
                                    "summary": "S" * 400,
                                    "category": "ai-models",
                                }
                                for i in range(15)
                            ],
                        }
                    ],
                    "flashes": [{"title": "快讯 1"}],
                }
            },
            notice="测试提示",
        )
        self.assertEqual(daily["notice"], "测试提示")
        self.assertEqual(len(daily["sections"]), 2)
        self.assertEqual(len(daily["sections"][0]["items"]), 10)

        period = build_period_card(
            {
                "report": {
                    "week": "2026-W50",
                    "periodStart": "2026-12-08",
                    "periodEnd": "2026-12-14",
                    "headline": "周报标题",
                    "overview": "周报概览",
                    "sections": [{"label": "论文", "summary": "总结", "items": []}],
                }
            },
            kind="周报",
            period_key="week",
        )
        self.assertIn("2026-W50", period["badge"])
        self.assertEqual(len(period["sections"]), 1)

        hot = build_hot_topics_card(
            {
                "count": 2,
                "items": [
                    {"rank": 1, "title": "Top 1", "sourceCount": 5, "signalCount": 9},
                    {"rank": 4, "title": "Top 4", "sourceCount": 2, "signalCount": 3},
                ],
            }
        )
        self.assertTrue(hot["sections"][0]["items"][0]["rank_top"])
        self.assertFalse(hot["sections"][0]["items"][1]["rank_top"])

        reset = build_reset_card(
            {
                "checkedAt": "2026-12-15T00:00:00Z",
                "events": [
                    {
                        "id": "r1",
                        "title": "Claude 重置",
                        "status": "confirmed",
                        "occurredOn": "2026-12-15",
                        "posts": [{"stage": "确认", "text": "已重置"}],
                    }
                ],
            },
            provider="claude",
            notification=True,
            latest_only=True,
        )
        self.assertEqual(reset["title"], "Claude 最新重置")
        self.assertEqual(reset["sections"][0]["items"][0]["tone"], "green")

        overview = build_all_resets_card(
            {"codex": {"events": []}, "claude": {"events": [{"title": "C"}]}},
            failed=["grok"],
        )
        self.assertIn("Grok Bot", overview["notice"])
        self.assertEqual(len(overview["sections"][0]["items"]), 2)

        alert = build_watch_alert_card(
            [({"title": "命中新闻", "summary": "摘要"}, ["DeepSeek", "论文"])]
        )
        self.assertIn("命中：DeepSeek、论文", alert["sections"][0]["items"][0]["pill"])

    def test_empty_or_malformed_payloads_never_crash(self) -> None:
        self.assertEqual(build_daily_card({})["sections"], [])
        self.assertEqual(
            build_period_card({"report": None}, kind="月报", period_key="month")[
                "sections"
            ],
            [],
        )
        self.assertEqual(build_hot_topics_card({})["sections"], [])
        self.assertEqual(build_reset_card({})["sections"], [])
        self.assertEqual(build_watch_alert_card([])["sections"], [])


if __name__ == "__main__":
    unittest.main()
