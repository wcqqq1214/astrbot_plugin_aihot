<h1 align="center">astrbot_plugin_aihot</h1>

<p align="center">
  <a href="https://github.com/wcqqq1214/astrbot_plugin_aihot/releases/latest"><img src="https://img.shields.io/github/v/release/wcqqq1214/astrbot_plugin_aihot?style=flat-square&color=4b8bbe&label=version" alt="Latest release"></a>
  <a href="https://github.com/AstrBotDevs/AstrBot"><img src="https://img.shields.io/badge/AstrBot-%E2%89%A54.26.8-4b8bbe?style=flat-square" alt="AstrBot ≥ 4.26.8"></a>
  <img src="https://img.shields.io/badge/Python-%E2%89%A53.12-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python ≥ 3.12">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-AGPL--3.0--or--later-blue?style=flat-square" alt="License: AGPL-3.0-or-later"></a>
</p>

AstrBot 插件，接入 [AI HOT](https://aihot.news/) 只读公开 API（无需 Key），直接在聊天软件里查 AI 动态、热点榜和日报/周报/月报，也支持定时推送、关键词订阅和额度重置提醒。

## 安装

克隆到 AstrBot 的插件目录后在 WebUI 启用（会自动安装 `httpx`）：

```bash
cd AstrBot/data/plugins
git clone https://github.com/wcqqq1214/astrbot_plugin_aihot
```

## 指令

AstrBot 本身占用了 `/reset`，所以本插件全部挂在 `/aihot` 下（是否需要 `/` 前缀看你的 AstrBot 配置）。

| 指令 | 说明 |
| --- | --- |
| `/aihot` 或 `/aihot help` | 查看指令列表 |
| `/aihot items [分类] [24h\|7d] [数量]` | 精选动态（默认 10 条、7 天；分类支持 模型/产品/产业/论文/技巧/观点，顺序任意） |
| `/aihot search <关键词>` | 搜索近 7 天动态（2–200 字） |
| `/aihot hot` | 当前热点榜 Top 10 |
| `/aihot story <名次\|publicId\|链接>` | 事件时间线与 AI 综述；传 1–10 自动对应热榜名次 |
| `/aihot daily [YYYY-MM-DD]` | 最新或指定日期日报（`/aihot dailies [数量]` 看索引，1–180） |
| `/aihot weekly [YYYY-Www]` | 最新或指定周的周报，如 `2026-W43`（`/aihot weeklies [数量]` 看索引，1–60） |
| `/aihot monthly [YYYY-MM]` | 最新或指定月份的月报（`/aihot monthlies [数量]` 看索引，1–60） |
| `/aihot reset [codex\|claude\|antigravity\|grok\|all]` | 最新重置/发卡状态（默认 `codex`，`all` 汇总四个平台） |
| `/aihot resetwatch on/off [源...\|all] \| status \| clear` | 管理员在本会话开关指定源的重置监控（默认 `codex`） |
| `/aihot watch add/remove <关键词\|分类...> \| off \| status \| clear` | 管理员订阅精选动态雷达（如 `/aihot watch add DeepSeek 论文`） |
| `/aihot push on/off [daily\|weekly\|monthly\|all] \| status \| clear` | 管理员在本会话开关定时推送（默认 `daily`） |

插件还注册了 `aihot_search_news`、`aihot_latest_daily`、`aihot_hot_topics` 三个 LLM 工具，日常对话问到 AI 新闻时模型会自动调用，不需要的话可在 AstrBot WebUI 的函数工具管理里关闭。

## 推送与监控

- **定时推送**：在目标会话执行 `/aihot push on [daily|weekly|monthly|all]` 开启。日报按 `push_time` / `push_timezone` 推送（默认北京时间 `08:00`），周报固定每周一 `10:05`，月报固定每月 1 日 `10:35`（均为北京时间）。若当期报告还没发出来，会每 5 分钟重查一次、最多等 30 分钟；日报超时会推最近一期并注明，周报和月报超时则跳过本期。多个会话共用同一套任务，退订完自动停。1.0.x 的旧版单会话配置会自动迁移。
- **动态雷达**：用 `/aihot watch add <关键词|分类...>` 订阅精选更新。首次订阅或遇到 `409 snapshot_required` 时分页拉取快照对齐游标，不推历史；之后每 5 分钟按游标拉取增量并过滤已移出精选的条目。每个会话单独记录投递进度，某个会话发送失败只会在下一轮重试该会话。
- **额度重置监控**：支持 `codex`、`claude`、`antigravity`、`grok`。只轮询至少有一个订阅者的源，每 10 分钟查一次 `/recent`，每 6 小时和重启后做一次全量核对来清理已撤回记录。只对通知中可见字段的变化发提醒，不推历史；区分预告、AI HOT 预计窗口与确认状态，记录只反映公开动态，不代表个人账户到账情况。

遇到 AI HOT 2.0 小时级限流（`566`/`567`）时，插件会暂停联网 1 小时，期间优先返回有效期内的缓存。所有主动推送和提醒都依赖适配器支持 `send_message`；QQ 官方频道需要近期有消息互动才能送达。

## 配置

| 配置项 | 默认值 | 说明 |
| --- | --- | --- |
| `items_show_limit` | `10` | `items` 和 `search` 单次最多请求并展示的条数（最大 30） |
| `user_cooldown_seconds` | `5` | 同一用户在同一会话的查询冷却秒数，`0` 不限制，管理员豁免 |
| `push_enable` | `false` | 是否启用每日推送（无订阅会话时启动会自动回滚为 `false`） |
| `push_time` | `08:00` | 每日推送时间（`HH:MM`） |
| `push_timezone` | `Asia/Shanghai` | 每日推送的 IANA 时区 |
| `push_include_hot` | `true` | 每日推送是否顺带附带热点榜 |
| `show_links` | `true` | 回复和推送中是否附带详情与原文链接 |
| `hide_links_on_qq_official` | `true` | 在 QQ 官方平台自动隐藏链接，不影响 Telegram、OneBot 等其他平台 |
| `image_render` | `false` | 交给 AstrBot 全局文转图渲染（仅超过全局字数阈值时转图片，主动推送不走此项） |
| `card_render` | `false` | 用内置 HTML 模板渲染日报、周报、月报、热榜、重置与雷达卡片图（含推送），失败自动回退纯文本 |

未开启图片/卡片渲染时，Discord、Telegram、QQ 官方、企业微信、钉钉等有长度限制的平台会按各自上限沿换行自动分片发送。

## 隐私与条款

- **数据流**：只向 `https://aihot.news/api/v1` 发送查询必需的参数、仓库 User-Agent 和 `Accept-Encoding: gzip`，无 API Key，不发送用户 ID，也不会上传聊天记录。HTTP 缓存与冷却计数仅驻留内存；`data` 下的 KV 只存推送目标、订阅规则/游标与重置去重哈希，不持久化文章正文或原帖链接（重置状态自动从 v1–v3 迁移至 v4）。
- **使用条款**：依据《AI HOT 公开使用规则 1.0》（2026-08-10 生效），个人、公益非商业及组织内部使用免费；商业产品、客服、对外代理、公开镜像或批量公开再分发需先获得书面授权。请按实际部署场景自行合规，查看 [条款](https://aihot.news/terms)、[更新日志](https://aihot.news/changelog)、[Agent 说明](https://aihot.news/agent) 与 [OpenAPI](https://aihot.news/openapi-v1.json)。
- **许可证**：代码采用 `AGPL-3.0-or-later`（见 [LICENSE](LICENSE) 与 [NOTICE](NOTICE)），本插件与 AI HOT 无附属关系。
