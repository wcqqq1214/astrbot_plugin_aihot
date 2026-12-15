from __future__ import annotations

import unittest

from formatter import (
    ATTR_TEXT,
    MAX_MESSAGE_CHARS,
    format_all_latest_resets,
    format_codex_resets,
    format_dailies_index,
    format_daily,
    format_hot_topics,
    format_items,
    format_latest_codex_reset,
    format_latest_reset,
    format_period_index,
    format_period_report,
    format_story,
    format_watch_alert,
    iter_reset_notifications,
    split_message,
)


class FormatterBehaviorTests(unittest.TestCase):
    def test_oversized_reset_is_acknowledged_only_on_its_final_page(self):
        event = {
            "id": "large",
            "title": "t" * 800,
            "displayLabel": "l" * 800,
            "scope": "s" * 800,
            "presentation": {"scopeLabel": "s" * 800, "productsZh": "p" * 800},
            "schedule": {"label": "s" * 800},
            "estimate": {"label": "e" * 800, "reason": "r" * 800},
            "posts": [{"text": "x" * 800, "url": "u" * 1500} for _ in range(3)],
            "url": "FINAL-LINK-" + "z" * 1400,
        }
        pages = list(iter_reset_notifications({"events": [event]}))
        self.assertGreater(len(pages), 1)
        self.assertTrue(all(len(text) <= MAX_MESSAGE_CHARS for text, _ in pages))
        self.assertTrue(all(not ids for _, ids in pages[:-1]))
        self.assertEqual(pages[-1][1], ["large"])
        self.assertIn(event["url"], pages[-1][0])
        self.assertNotIn("因消息长度", "\n".join(text for text, _ in pages))

    def test_reset_uses_qualified_label_and_preserves_unknown_scope(self):
        event = {
            "type": "direct_reset",
            "status": "announced",
            "displayLabel": "重置（形式未明确）",
            "scope": "所有用户",
            "presentation": {"scopeKnown": False, "scopeLabel": None},
        }
        text = format_codex_resets({"events": [event]})
        self.assertIn("重置（形式未明确）｜预告", text)
        self.assertIn("适用范围：未明确", text)
        self.assertNotIn("全员", text)
        self.assertNotIn("所有用户", text)
        event.pop("displayLabel")
        event["presentation"] = None
        text = format_codex_resets({"events": [event]})
        self.assertNotIn("全员", text)
        self.assertIn("适用范围：所有用户", text)

    def test_reset_qualified_scope_keeps_conditions_separate_from_products(self):
        text = format_codex_resets(
            {
                "events": [
                    {
                        "type": "direct_reset",
                        "displayLabel": "额度重置",
                        "scope": "所有用户",
                        "presentation": {
                            "status": "in_progress",
                            "scopeKnown": True,
                            "scopeLabel": "所有付费用户（符合原帖条件）",
                            "audienceZh": "所有付费用户",
                            "productsZh": "Codex、ChatGPT Work",
                            "reportedAt": "2026-09-26T00:00:00Z",
                        },
                    }
                ]
            }
        )
        self.assertIn("额度重置｜进行中（尚未确认完成）", text)
        self.assertIn("适用范围：所有付费用户（符合原帖条件）", text)
        self.assertIn("适用产品：Codex、ChatGPT Work", text)
        self.assertIn("开始生效公告时间（非到账或完成时间）：2026-09-26 08:00", text)

    def test_reset_estimates_and_inferred_statuses_are_not_confirmations(self):
        for status, label in (
            ("expired_unconfirmed", "预计窗口已过（尚未确认）"),
            ("likely_completed", "推测已完成（非官方确认）"),
        ):
            with self.subTest(status=status):
                text = format_codex_resets(
                    {
                        "events": [
                            {
                                "status": "announced",
                                "presentation": {
                                    "status": status,
                                    "timeInferred": True,
                                },
                                "schedule": {"label": "下周"},
                                "estimate": {
                                    "from": "2026-09-29T19:00:00Z",
                                    "through": "2026-09-30T19:00:00Z",
                                    "basis": "model",
                                    "reason": "未给具体日期",
                                },
                            }
                        ]
                    }
                )
                self.assertIn(label, text)
                self.assertIn("原始预告（非实际执行时间）：下周", text)
                self.assertIn("预告时间换算含日期或时区推断", text)
                self.assertIn(
                    "预计生效（仅供参考，以实际到账为准）：2026-09-30 03:00 至 2026-10-01 03:00",
                    text,
                )
                self.assertIn("预计依据：模型推算", text)
                self.assertIn("预计说明：未给具体日期", text)
                self.assertIn("已核实发生日期：未知", text)
                self.assertNotIn("确认帖时间", text)
                self.assertNotIn("｜已确认", text)

    def test_reset_prefers_full_translation_with_excerpt_and_original_fallbacks(self):
        for post, expected in (
            ({"fullText": "完整译文", "text": "节选"}, "完整译文"),
            ({"fullText": None, "text": "节选"}, "节选"),
            ({"fullOriginalText": "Original post"}, "Original post"),
        ):
            with self.subTest(post=post):
                text = format_codex_resets({"events": [{"posts": [post]}]})
                self.assertIn(expected, text)
                if post.get("fullText"):
                    self.assertNotIn("节选", text)

    def test_latest_reset_ignores_recent_edits_to_old_events(self):
        text = format_latest_codex_reset(
            {
                "events": [
                    {
                        "title": "Old receipt",
                        "occurredOn": "2026-09-04",
                        "createdAt": "2026-09-04T00:00:00+08:00",
                        "updatedAt": "2026-09-13T00:00:00+08:00",
                    },
                    {
                        "title": "Latest reset",
                        "type": "direct_reset",
                        "status": "confirmed",
                        "confirmedAt": "2026-09-12T08:00:00Z",
                    },
                ]
            }
        )
        self.assertIn("Codex 最新重置", text)
        self.assertIn("Latest reset", text)
        self.assertNotIn("Old receipt", text)
        self.assertNotIn("未显示", text)

    def test_latest_reset_includes_new_announcement_without_future_schedule_ranking(
        self,
    ):
        text = format_latest_codex_reset(
            {
                "events": [
                    {
                        "title": "Old estimate",
                        "createdAt": "2026-09-01T00:00:00Z",
                        "schedule": {"from": "2026-10-01T00:00:00Z"},
                    },
                    {
                        "title": "New credit",
                        "type": "reset_credit",
                        "status": "announced",
                        "createdAt": "2026-09-14T00:00:00+08:00",
                    },
                    {"title": "Earlier reset", "confirmedAt": "2026-09-13T15:00:00Z"},
                ]
            }
        )
        self.assertIn("New credit", text)
        self.assertIn("发重置卡｜预告", text)
        self.assertNotIn("Old estimate", text)
        self.assertNotIn("Earlier reset", text)
        self.assertIn("暂无公开重置记录", format_latest_codex_reset({"events": []}))

    def test_reset_receipt_does_not_invent_confirmation_or_execution_time(self):
        text = format_codex_resets(
            {
                "checkedAt": None,
                "events": [
                    {
                        "type": "reset_credit",
                        "status": "confirmed",
                        "confirmationBasis": "receipt_review",
                        "confirmedAt": None,
                        "occurredOn": None,
                        "schedule": {"label": "预计 9月4日 10:12"},
                        "posts": [
                            {
                                "stage": "发卡预告",
                                "text": "稍后发放",
                                "publishedAt": "2026-09-04T00:00:00Z",
                                "url": "https://example.com/post",
                            }
                        ],
                    }
                ],
            }
        )
        self.assertIn("发重置卡｜已确认", text)
        self.assertIn("原始预告（非实际执行时间）", text)
        self.assertIn("回执核验；确认帖时间未知", text)
        self.assertIn("已核实发生日期：未知", text)
        self.assertIn("2026-09-04 08:00", text)
        self.assertIn("发卡预告", text)
        self.assertIn("https://example.com/post", text)

    def test_reset_order_limits_and_attribution_survive_large_notification(self):
        event = {
            "type": "direct_reset",
            "status": "confirmed",
            "title": "x" * 10000,
            "confirmedAt": "2026-09-12T08:09:17Z",
            "posts": [{"text": "y" * 10000, "url": "https://example.com/" + "a" * 2000}]
            * 10,
        }
        text = format_codex_resets({"events": [event] * 40}, 30, notification=True)
        self.assertLessEqual(len(text), MAX_MESSAGE_CHARS)
        self.assertTrue(text.endswith(ATTR_TEXT))
        self.assertIn("确认帖时间（非精确执行时间）：2026-09-12 16:09", text)
        self.assertIn("另有 7 条来源帖未显示", text)
        text = format_codex_resets(
            {"events": [{"title": "first"}, {"title": "second"}]}, 1
        )
        self.assertIn("first", text)
        self.assertNotIn("second", text)
        self.assertIn("另有 1 条未显示", text)
        self.assertIn(ATTR_TEXT, format_codex_resets({"events": []}))

    def test_daily_reports_omitted_sections_and_items_explicitly(self) -> None:
        data = {
            "report": {
                "date": "2026-08-08",
                "sections": [
                    {
                        "label": "要闻",
                        "items": [{"title": f"item-{i}"} for i in range(25)],
                    }
                ],
                "flashes": [{"title": f"flash-{i}"} for i in range(25)],
            }
        }
        text = format_daily(data)
        self.assertIn("item-0", text)
        self.assertIn("5 条省略", text)
        self.assertIn("快讯", text)
        self.assertIn("5 条省略", text)

    def test_dailies_index_displays_all_api_entries(self) -> None:
        data = {"items": [{"date": f"2026-08-{i:02d}"} for i in range(1, 26)]}
        text = format_dailies_index(data)
        self.assertIn("2026-08-25", text)
        self.assertNotIn("仅显示前 20", text)

    def test_daily_reports_omitted_sections_are_counted(self) -> None:
        data = {
            "report": {
                "sections": [{"label": f"section-{i}"} for i in range(12)],
            }
        }
        text = format_daily(data)
        self.assertIn("section-0", text)
        self.assertNotIn("section-11", text)
        self.assertIn("另有 2 条未显示", text)

    def test_story_shows_recent_reports_in_api_order_and_notes_remaining(self) -> None:
        reports = [
            {"title": f"report-{i}", "links": {"original": f"https://example/{i}"}}
            for i in range(12)
        ]
        text = format_story({"story": {"title": "Event", "reports": reports}})
        self.assertLess(
            text.index("https://example/0"), text.index("https://example/1")
        )
        self.assertIn("report-0", text)
        self.assertIn("另有 2 条省略", text)

    def test_items_label_every_published_category(self) -> None:
        import client

        for category in client.VALID_CATEGORIES:
            with self.subTest(category=category):
                text = format_items(
                    {"items": [{"title": "t", "category": category}]}, 5
                )
                self.assertNotIn(category, text)
        self.assertIn("观点", format_items({"items": [{"category": "opinion"}]}, 5))

    def test_malformed_payload_shapes_render_without_crashing(self) -> None:
        junk_values = [None, "text", 3, ["x", None], {"unexpected": True}]
        for junk in junk_values:
            with self.subTest(junk=junk):
                item = {"title": "t", "source": junk, "links": junk}
                format_items({"items": [item, junk]}, 5)
                format_hot_topics({"items": [item, junk]})
                format_daily(
                    {
                        "report": {
                            "lead": junk,
                            "sections": [{"items": junk}, junk],
                            "flashes": junk,
                        }
                    }
                )
                format_daily({"report": junk})
                format_dailies_index({"items": junk})
                format_story({"story": {"reports": [item, junk]}})
                format_story({"story": junk})
        self.assertIn(
            "来源：OpenAI", format_items({"items": [{"source": "OpenAI"}]}, 5)
        )

    def test_links_can_be_hidden_while_attribution_stays(self) -> None:
        from formatter import ATTR_TEXT_NO_LINK

        item = {
            "title": "t",
            "links": {"aihot": "https://aihot.news/i/1", "original": "https://o/1"},
        }
        rendered = [
            format_items({"items": [item]}, 5, show_links=False),
            format_hot_topics({"items": [item]}, show_links=False),
            format_daily(
                {"report": {"sections": [{"items": [item]}], "links": item["links"]}},
                show_links=False,
            ),
            format_story({"story": {**item, "reports": [item]}}, show_links=False),
            format_codex_resets(
                {
                    "events": [
                        {
                            "url": "https://aihot.news/codex-reset",
                            "posts": [{"text": "p", "url": "https://x.com/1"}],
                        }
                    ]
                },
                show_links=False,
            ),
        ]
        for text in rendered:
            with self.subTest(text=text[:20]):
                self.assertNotIn("https://", text)
                self.assertTrue(text.endswith(ATTR_TEXT_NO_LINK))
        self.assertIn("https://o/1", format_items({"items": [item]}, 5))

    def test_items_note_display_cap_and_custom_title(self) -> None:
        items = {"items": [{"title": f"item-{i}"} for i in range(10)]}
        text = format_items(items, 10, requested=50)
        self.assertIn("单条回复最多显示 10 条", text)
        self.assertNotIn("按请求", text)
        self.assertNotIn("单条回复最多", format_items(items, 10, requested=10))
        few = {"items": [{"title": "only"}]}
        self.assertNotIn("单条回复最多", format_items(few, 10, requested=50))
        self.assertTrue(format_items(few, 5, title="搜索“x”").startswith("搜索“x”"))
        self.assertIn("另有 5 条未显示", format_items(items, 5))

    def test_truncation_keeps_whole_lines_and_links(self) -> None:
        items = [
            {
                "title": f"item-{i}",
                "summary": "s" * 700,
                "links": {"aihot": f"https://aihot.news/items/{i:04d}" + "x" * 900},
            }
            for i in range(30)
        ]
        text = format_items({"items": items}, 30)
        self.assertLessEqual(len(text), MAX_MESSAGE_CHARS)
        self.assertIn("因消息长度限制", text)
        self.assertTrue(text.endswith(ATTR_TEXT))
        for line in text.split("\n"):
            if "https://aihot.news/items/" in line:
                self.assertTrue(line.endswith("x" * 900), line[-20:])

    def test_daily_and_story_times_use_beijing_time(self) -> None:
        item = {"title": "t", "publishedAt": "2026-10-27T23:15:00.000Z"}
        daily = format_daily({"report": {"sections": [{"items": [item]}]}})
        self.assertIn("时间：2026-10-28 07:15", daily)
        story = format_story({"story": {"title": "s", "reports": [item]}})
        self.assertIn("t（2026-10-28 07:15）", story)
        dated = format_daily({"report": {"flashes": [{"date": "2026-10-27"}]}})
        self.assertIn("时间：2026-10-27", dated)

    def test_weekly_report_and_index_render_api_shape(self) -> None:
        data = {
            "schemaVersion": 1,
            "report": {
                "week": "2026-W43",
                "periodStart": "2026-10-19",
                "periodEnd": "2026-10-25",
                "headline": "Headline",
                "overview": "Overview",
                "links": {"aihot": "https://aihot.news/weekly/2026-W43"},
                "sections": [
                    {
                        "label": "模型",
                        "summary": None,
                        "items": [
                            {
                                "title": "Item",
                                "summary": "Item summary",
                                "source": {"name": "OpenAI"},
                                "links": {
                                    "aihot": "https://aihot.news/items/1",
                                    "original": "https://openai.com/x",
                                },
                                "publishedAt": "2026-10-23T10:00:00.000Z",
                            }
                        ],
                    }
                ],
            },
        }
        text = format_period_report(data, kind="周报", period_key="week")
        lines = text.split("\n")
        self.assertEqual(lines[0], "AI HOT 周报 2026-W43（2026-10-19 至 2026-10-25）")
        self.assertEqual(lines[lines.index("- Item") + 1], "   Item summary")
        self.assertIn("时间：2026-10-23 18:00", text)
        self.assertIn("- 周报: https://aihot.news/weekly/2026-W43", text)
        self.assertIn(
            "AI HOT：暂无可用的月报。",
            format_period_report({}, kind="月报", period_key="month"),
        )
        index = format_period_index(
            {"items": [{"month": "2026-09", "headline": "September"}]},
            kind="月报",
            period_key="month",
        )
        self.assertIn("· 2026-09 September", index)

    def test_split_message_preserves_lines_and_respects_max_chars(self) -> None:
        text = "\n".join(f"line-{i}-" + "x" * 40 for i in range(10))
        chunks = split_message(text, 120)
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(len(chunk) <= 120 for chunk in chunks))
        self.assertEqual("\n".join(chunks), text)
        oversized = "a" * 250
        sliced = split_message(oversized, 100)
        self.assertEqual(sliced, ["a" * 100, "a" * 100, "a" * 50])

    def test_multi_provider_reset_formatters_and_pagination_limits(self) -> None:
        claude_text = format_latest_reset(
            {
                "events": [
                    {
                        "id": "c1",
                        "title": "Claude reset",
                        "status": "announced",
                        "posts": [{"text": "p" * 600} for _ in range(3)],
                    }
                ]
            },
            provider="claude",
        )
        self.assertIn("ClaudeDevs / Lydia / Claude 最新重置", claude_text)
        self.assertIn("https://aihot.news/claude-reset", claude_text)

        overview = format_all_latest_resets(
            {
                "codex": {"events": [{"title": "Codex event", "status": "confirmed"}]},
                "claude": {"events": []},
            },
            failed=["grok"],
            show_links=False,
        )
        self.assertIn("【Codex】", overview)
        self.assertIn("Codex event", overview)
        self.assertIn("【Claude】\n暂无公开重置记录", overview)
        self.assertIn("部分重置源暂时查询失败：Grok Bot", overview)
        self.assertNotIn("https://", overview)

        pages = list(
            iter_reset_notifications(
                {
                    "events": [
                        {
                            "id": "e1",
                            "title": "Claude big",
                            "posts": [{"text": "x" * 700} for _ in range(3)],
                        }
                    ]
                },
                provider="claude",
                max_chars=1200,
            )
        )
        self.assertGreater(len(pages), 1)
        self.assertTrue(all(len(text) <= 1200 for text, _ in pages))
        self.assertTrue(
            all("https://aihot.news/claude-reset" in text for text, _ in pages)
        )
        self.assertEqual(pages[-1][1], ["e1"])

    def test_format_watch_alert_shows_reasons_and_respects_show_links(self) -> None:
        item = {
            "id": "w1",
            "title": "DeepSeek 发布新论文",
            "summary": "要点摘要",
            "category": "paper",
            "source": {"name": "arXiv"},
            "publishedAt": "2026-12-15T00:00:00Z",
            "links": {
                "aihot": "https://aihot.news/items/w1",
                "original": "https://arxiv.org/abs/1",
            },
        }
        text = format_watch_alert([(item, ["论文", "DeepSeek"])])
        self.assertIn("【AI HOT 动态雷达：命中订阅】", text)
        self.assertIn("命中：论文、DeepSeek", text)
        self.assertIn("https://aihot.news/items/w1", text)
        no_link = format_watch_alert([(item, ["论文"])], show_links=False)
        self.assertNotIn("https://", no_link)
        self.assertIn("没有命中", format_watch_alert([]))


if __name__ == "__main__":
    unittest.main()
