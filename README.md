<h1 align="center">astrbot_plugin_aihot</h1>

<p align="center">
  <a href="https://github.com/wcqqq1214/astrbot_plugin_aihot/releases/latest"><img src="https://img.shields.io/github/v/release/wcqqq1214/astrbot_plugin_aihot?style=flat-square&color=4b8bbe&label=version" alt="Latest release"></a>
  <a href="https://github.com/AstrBotDevs/AstrBot"><img src="https://img.shields.io/badge/AstrBot-%E2%89%A54.26.8-4b8bbe?style=flat-square" alt="AstrBot ≥ 4.26.8"></a>
  <img src="https://img.shields.io/badge/Python-%E2%89%A53.12-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python ≥ 3.12">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-AGPL--3.0--or--later-blue?style=flat-square" alt="License: AGPL-3.0-or-later"></a>
</p>

AstrBot 插件，接入 [AI HOT](https://aihot.news/) 匿名只读 API（无需 Key），在聊天软件里查 AI 动态、热点榜、日报/周报/月报与事件时间线，也支持深色卡片渲染、按卡片取原文、定时推送、关键词雷达和额度重置提醒。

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
| `/aihot` 或 `/aihot help` | 前者显示常用示例，后者显示完整指令和管理员操作 |
| `/aihot items [分类] [时间窗口] [数量]` | 精选动态（默认 10 条、7 天，参数顺序任意）。分类支持模型、产品、产业、论文、技巧、观点 |
| `/aihot search [时间窗口] <关键词>` | 搜索全部动态（默认近 7 天，关键词 2–200 字）。例如 `/aihot search 5h Claude Code` |
| `/aihot hot` | 当前热点榜 Top 10 |
| `/aihot story <名次\|publicId\|链接>` | 事件时间线与 AI 综述；传 1–10 自动对应热榜名次 |
| `/aihot daily [YYYY-MM-DD]` | 最新或指定日期日报（`/aihot dailies [数量]` 看索引，1–180） |
| `/aihot weekly [YYYY-Www]` | 最新或指定周的周报，如 `2026-W43`（`/aihot weeklies [数量]` 看索引，1–60） |
| `/aihot monthly [YYYY-MM]` | 最新或指定月份的月报（`/aihot monthlies [数量]` 看索引，1–60） |
| `/aihot reset [codex\|claude\|antigravity\|grok\|minimax\|all]` | 最新重置/发卡状态（默认 `codex`，`all` 汇总五个平台） |
| `/aihot link <名次\|daily\|weekly\|monthly\|重置平台> [刊期]` | 获取热榜条目、对应原刊（省略刊期取最新）或重置日历的文字链接 |
| `/aihot link <items\|search> [序号]` 或 `/aihot link story [名次\|事件 ID]` | 取最近卡片对应条目的详情与原文（省略序号取第 1 条，跨页连续编号；`link story` 不传参按最近事件卡片顺序列出报道链接） |
| `/aihot resetwatch on/off [源...\|all] \| status \| clear all` | 管理员在本会话开关指定源的重置监控（默认 `codex`） |
| `/aihot watch add/remove <关键词\|分类...> \| off \| status \| clear all` | 管理员订阅精选动态雷达（如 `/aihot watch add DeepSeek 论文`） |
| `/aihot push on/off [daily\|weekly\|monthly\|all] \| status \| clear all` | 管理员在本会话开关定时推送（默认 `daily`） |

- **动态时间窗口**：`items` 和 `search` 仅支持正整数加小写单位 `m`（分钟）、`h`（小时）、`d`（天），范围为 `1m` 至 `7d`。`/aihot items 5h` 查看近 5 小时的精选动态，`/aihot items 论文 3d 5` 查看近 3 天最多 5 条论文。`search` 只识别放在关键词前的窗口，后续文字作为完整关键词。每次最多请求一页，条数受 `items_show_limit` 限制。相同筛选下，查过 10 条再查 3 条可以复用有效缓存。24 小时和 7 天沿用 AI HOT 官网时间线，可能包含较早发布、最近才被收录的内容。其他窗口按原文发布时间倒序筛选，缺失时按 AI HOT 收录时间计算。卡片和文字回复都显示北京时间，缺少发布时间时标明收录时间。
- **按热榜名次查询**：使用 `story 1`、`link 1` 或 `link story 1` 时，以你在本会话查过的热榜和成功推送到本会话的热榜中较新的一份为准。榜单保留 10 分钟，期间可立即用 `link 1` 取原文，不受查询冷却影响。没有记录或已过期时使用当前榜单。要长期定位同一事件，可用事件链接或 `publicId`。
- **按卡片取原文**：开启 `card_render` 后，精选、搜索、事件三类卡片会按会话和用户各自记住最近一次的链接，取原文无需联网（重启或缓存淘汰后重新查询即可）。`link` 始终回复可点击的文字，并遵守当前会话的链接显示设置。
- **LLM 工具**：注册了 `aihot_search_news`、`aihot_latest_daily`、`aihot_hot_topics` 三个工具，供模型在对话中调用。已接入 [AI HOT 官方 MCP](https://aihot.news/agent?tab=mcp) 时，可在 AstrBot WebUI 的函数工具管理里关闭重复的工具，不影响聊天指令和推送。

## 深色卡片与分片

- **深色卡片分页**：开启 `card_render` 后，精选动态、搜索结果、热榜、事件时间线、日报、周报、月报、重置与雷达会用 `assets/card.html` 和内置图标渲染为适配手机阅读的深色卡片。精选和搜索把分类、来源和时间放在同一行。搜索摘要最多三行，优先显示命中句，每条结果最多高亮一次关键词。相同内容的并发查询共用一次渲染。长内容按完整条目分页，每次最多并行渲染 3 页并按原顺序发送，任一页渲染失败时整组回退到分段文字。
- **推送复用与热榜比例**：定时推送中相同内容会复用已渲染的图片，只在混合订阅时为需要隐藏链接提示的平台另生成一版；热榜信号条形图表示该事件信号数占当前榜单最高信号数的比例，排序沿用 AI HOT 接口。
- **纯文本分片**：未开启卡片或图片渲染时，Discord、Telegram、QQ 官方、企业微信、钉钉等有长度限制的平台会按各自上限沿换行自动分片发送。

## 推送与监控

管理指令 `push`、`watch` 和 `resetwatch` 均支持 `status` 查看状态、`off` 关闭本会话。只有明确输入 `clear all` 才会清空该类订阅的所有会话。例如，`/aihot resetwatch off codex` 只取消本会话的 Codex 监控，`/aihot resetwatch clear all` 则取消所有会话的全部重置监控。

- **定时推送**：在目标会话执行 `/aihot push on [daily|weekly|monthly|all]` 开启。日报按 `push_time` / `push_timezone` 推送（默认北京时间 `08:00`），周报固定每周一 `10:05`，月报固定每月 1 日 `10:35`（均为北京时间）。当期报告未发布时每 5 分钟重查一次、最多等 30 分钟，日报超时回退最近一期并注明，周报和月报超时跳过本期。多页推送若在某个会话发送中断，会先发完其他会话，5 秒后从失败页起补发一次。多会话共用同一套任务，退订完自动停止；1.0.x 旧版单会话配置会自动迁移。
- **动态雷达**：用 `/aihot watch add <关键词|分类...>` 订阅精选更新。多个规则任一命中即提醒。含空格的短语用双引号包住，例如 `/aihot watch add "Claude Code" 论文`，可用 `/aihot watch remove "Claude Code"` 单独移除短语。`watch off` 只接受不带参数的形式，带关键词时会提示如何移除单条规则。首次订阅或遇到 `409 snapshot_required` 时分页拉取快照对齐游标，不推历史；之后每 5 分钟按游标拉取增量并过滤已移出精选的条目。
- **额度重置监控**：支持 `codex`、`claude`、`antigravity`、`grok`、`minimax`。例如 `/aihot reset minimax` 查最新状态，`/aihot link minimax` 取日历，`/aihot resetwatch on minimax` 订阅提醒。查询会复用监控缓存，近期记录无法判断最新事件时查询完整日历。只轮询至少有一个订阅者的源，每 10 分钟查一次 `/recent`，每 6 小时和重启后做一次全量核对来清理已撤回记录。只对通知中可见字段的变化发提醒，不推历史；区分预告、AI HOT 预计窗口与确认状态，记录只反映公开动态，不代表个人账户到账情况。
- **补发与限流**：雷达和重置监控按会话保存每页已送达的条目，发送中断后下一轮只补发未送达或已更新的内容。遇到 `429` 时按 `Retry-After` 等待并逐个重试。遇到 AI HOT 2.0 小时级限流（`566`/`567`）时，插件会暂停联网 1 小时，期间优先使用有效期内的缓存。所有主动推送和提醒都依赖适配器支持 `send_message`；QQ 官方频道需要近期有消息互动才能送达。

## 配置

| 配置项 | 默认值 | 说明 |
| --- | --- | --- |
| `items_show_limit` | `10` | `items` 和 `search` 单次最多请求并展示的条数（最大 30） |
| `user_cooldown_seconds` | `5` | 同一用户在同一会话的查询冷却秒数，参数有误可立即重试，`0` 不限制，管理员豁免 |
| `push_enable` | `false` | 是否启用每日推送（无订阅会话时启动会自动回滚为 `false`） |
| `push_time` | `08:00` | 每日推送时间（`HH:MM`） |
| `push_timezone` | `Asia/Shanghai` | 每日推送的 IANA 时区 |
| `push_include_hot` | `true` | 每日推送是否顺带附带热点榜 |
| `show_links` | `true` | 回复和推送中是否附带详情与原文链接 |
| `hide_links_on_qq_official` | `true` | 在 QQ 官方平台自动隐藏链接，不影响 Telegram、OneBot 等其他平台 |
| `image_render` | `false` | 交给 AstrBot 全局文转图渲染（仅超过全局字数阈值时转图片，主动推送不走此项） |
| `card_render` | `false` | 启用深色卡片渲染与按卡片取链接（支持推送与监控，失败时整组回退分段文字） |

## 隐私与条款

- **数据流**：只向 `https://aihot.news/api/v1` 发送查询必需的参数、仓库 User-Agent 和 `Accept-Encoding: gzip`，无 API Key，不发送用户 ID，也不会上传聊天记录。HTTP 缓存、冷却计数、热榜记录和卡片链接仅驻留内存。热榜和卡片按会话与用户区分，各最多保留 128 组；`data` 下的 KV 只存推送目标、订阅规则、游标、雷达未完成批次的已送达条目哈希与重置去重哈希（重置状态自动从 v1–v3 迁移至 v4），不持久化文章正文或原帖链接。
- **卡片渲染**：启用 `card_render` 后，AstrBot 会将 HTML 模板、卡片可见内容和内置图标提交给配置的渲染服务（搜索卡片包含搜索词，雷达卡片包含命中的订阅词）。
- **使用条款与许可**：依据《AI HOT 公开使用规则 1.0》（2026-08-10 生效），个人、公益非商业及组织内部使用免费；商业产品、客服、对外代理、公开镜像或批量公开再分发需先获得书面授权。请按实际部署场景自行合规，查看 [条款](https://aihot.news/terms)、[更新日志](https://aihot.news/changelog)、[Agent 说明](https://aihot.news/agent) 与 [OpenAPI](https://aihot.news/openapi-v1.json)。代码采用 `AGPL-3.0-or-later`（见 [LICENSE](LICENSE) 与 [NOTICE](NOTICE)，内置图标许可见 [assets/icons/LICENSE](assets/icons/LICENSE) 与 [assets/sources/LICENSE.md](assets/sources/LICENSE.md)），本插件与 AI HOT 无附属关系。
