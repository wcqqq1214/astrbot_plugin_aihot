<h1 align="center">astrbot_plugin_aihot</h1>

<p align="center">
  <a href="https://github.com/wcqqq1214/astrbot_plugin_aihot/releases/latest"><img src="https://img.shields.io/github/v/release/wcqqq1214/astrbot_plugin_aihot?style=flat-square&color=4b8bbe&label=version" alt="Latest release"></a>
  <a href="https://github.com/AstrBotDevs/AstrBot"><img src="https://img.shields.io/badge/AstrBot-%E2%89%A54.26.8-4b8bbe?style=flat-square" alt="AstrBot ≥ 4.26.8"></a>
  <img src="https://img.shields.io/badge/Python-%E2%89%A53.12-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python ≥ 3.12">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-AGPL--3.0--or--later-blue?style=flat-square" alt="License: AGPL-3.0-or-later"></a>
</p>

这是一个接入 [AI HOT](https://aihot.news/) 公开只读 API（不用填 Key）的 AstrBot 插件。

可以在聊天里直接查 AI 动态、热点榜、事件时间线和日报/周报/月报，也支持深色卡片渲染、按卡片取原文、定时推送、关键词订阅和额度重置提醒。

## 安装

克隆到 AstrBot 的插件目录，然后在 WebUI 启用（`httpx` 会自动安装）：

```bash
cd AstrBot/data/plugins
git clone https://github.com/wcqqq1214/astrbot_plugin_aihot
```

## 指令

因为 AstrBot 占用了 `/reset`，本插件的指令都挂在 `/aihot` 下（要不要加 `/` 前缀取决于你的 AstrBot 配置）。

| 指令 | 说明 |
| --- | --- |
| `/aihot` / `/aihot help` | 前者给常用示例，后者列出全部指令和管理员操作 |
| `/aihot items [分类] [时间窗口] [数量]` | 精选动态（默认 10 条、近 7 天，参数顺序不限）。分类：模型、产品、产业、论文、技巧、观点 |
| `/aihot search [时间窗口] <关键词>` | 搜全部动态（默认近 7 天，关键词 2–200 字），如 `/aihot search 5h Claude Code` |
| `/aihot hot` | 当前热点榜 Top 10 |
| `/aihot story <名次\|publicId\|链接>` | 事件时间线和 AI 综述；传 1–10 自动对应热榜名次 |
| `/aihot daily [YYYY-MM-DD]` | 最新或指定日期的日报（`/aihot dailies [数量]` 看索引，1–180） |
| `/aihot weekly [YYYY-Www]` | 最新或指定周的周报，如 `2026-W43`（`/aihot weeklies [数量]` 看索引，1–60） |
| `/aihot monthly [YYYY-MM]` | 最新或指定月份的月报（`/aihot monthlies [数量]` 看索引，1–60） |
| `/aihot reset [codex\|claude\|antigravity\|grok\|minimax\|all]` | 最新重置/发卡状态（默认 `codex`，`all` 一次看五个平台） |
| `/aihot link <名次\|daily\|weekly\|monthly\|重置平台> [刊期]` | 取热榜条目、对应原刊（不填刊期取最新）或重置日历的链接 |
| `/aihot link <items\|search> [序号]` | 取最近一次卡片里对应条目的详情和原文（默认第 1 条，跨页连续编号） |
| `/aihot link story [名次\|事件 ID]` | 取事件报道链接；不传参就按最近事件卡片里的顺序列出 |
| `/aihot push on/off [daily\|weekly\|monthly\|all] \| status \| clear all` | 管理员：开关本会话的定时推送（默认 `daily`） |
| `/aihot watch add/remove <关键词\|分类...> \| off \| status \| clear all` | 管理员：订阅精选动态雷达（如 `/aihot watch add DeepSeek 论文`） |
| `/aihot resetwatch on/off [源...\|all] \| status \| clear all` | 管理员：开关指定平台的重置监控（默认 `codex`） |

### 几个使用细节

- **时间窗口**：`items` 和 `search` 只认正整数加小写 `m`（分钟）、`h`（小时）、`d`（天），范围 `1m` 到 `7d`。
  - 例如 `/aihot items 5h` 看近 5 小时精选，`/aihot items 论文 3d 5` 看近 3 天最多 5 条论文。
  - `search` 只把写在关键词前面的部分当窗口，后面的文字整段作为关键词。
  - 每次最多拉一页，条数上限看 `items_show_limit`。筛选条件一样时，查过 10 条再查 3 条会直接复用有效缓存。
  - 24 小时和 7 天走 AI HOT 官网时间线，可能包含发布较早、刚被收录的内容；其他窗口按原文发布时间倒序筛（缺失时改按收录时间）。回复和卡片都用北京时间，没发布时间时会标明收录时间。
- **按热榜名次查**：`story 1`、`link 1`、`link story 1` 会优先用你在这个会话里查过或刚收到推送的热榜（两者取较新的一份）。榜单记 10 分钟，期间 `link 1` 可以直接取原文，不受查询冷却影响。没记录或过期了就拉当前榜单；想长期指向同一个事件，还是用事件链接或 `publicId`。
- **按卡片取原文**：开启 `card_render` 后，精选、搜索、事件三类卡片会按「会话 + 用户」各自记住最近一次的链接，查原文不用再联网（重启或缓存淘汰后重新查一次就行）。`link` 永远回可点击的文字，也会遵守当前会话的链接显示设置。
- **LLM 工具**：注册了 `aihot_search_news`、`aihot_latest_daily`、`aihot_hot_topics` 三个工具，方便对话时由模型调用。如果已经接了 [AI HOT 官方 MCP](https://aihot.news/agent?tab=mcp)，可以在 AstrBot WebUI 的函数工具管理里关掉重复的，不影响指令和推送。

## 深色卡片与分片

开启 `card_render` 后，精选动态、搜索、热榜、事件时间线、日报/周报/月报、重置和订阅提醒都会用 `assets/card.html` 和内置图标渲染成适合手机看的深色卡片：

- **排版**：精选和搜索把分类、来源、时间放在同一行；搜索摘要最多三行，优先截取命中句，每条只高亮一次关键词。
- **分页与回退**：长内容按完整条目分页，同时最多渲染 3 页，按原顺序发出；同一份内容的并发查询会共用一次渲染。只要有一页失败，整组都回退到分段文字。
- **推送复用与热榜条形图**：定时推送会复用同一张渲染图，只在混着不同链接策略的平台时，为需要隐藏链接提示的平台多出这一页的版本。热榜条形图表示该事件的信号数相对当前榜首的比例，排序保持和 AI HOT 接口一致。
- **纯文本分片**：没开卡片或图片渲染时，Discord、Telegram、QQ 官方、企业微信、钉钉等有字数限制的平台会自动按各自上限、尽量沿着换行分段发。

## 推送与监控

`push`、`watch`、`resetwatch` 都可以用 `status` 看状态、`off` 关掉本会话；只有写全 `clear all` 才会清空这类订阅的全部会话。比如 `/aihot resetwatch off codex` 只退订当前会话的 Codex，`/aihot resetwatch clear all` 才会把所有会话的重置监控全清掉。

- **定时推送**：在目标会话发 `/aihot push on [daily|weekly|monthly|all]`。
  - 日报按 `push_time` / `push_timezone` 走（默认北京时间 `08:00`）；周报固定每周一 `10:05`，月报固定每月 1 日 `10:35`（都是北京时间）。
  - 当期还没发出来时，每 5 分钟重查一次，最多等 30 分钟。超时后日报会退回发最近一期并说明，周报和月报跳过本期。
  - 多页推送在某个会话中断时，会先发完其他会话，等 5 秒再从失败的那一页补发一次。多个会话共用同一组任务，全部退订后自动停掉；1.0.x 的单会话旧配置会自动迁移。
- **动态雷达**：用 `/aihot watch add <关键词|分类...>` 订阅精选更新，命中任意一条规则就会提醒。
  - 带空格的短语用双引号包住，如 `/aihot watch add "Claude Code" 论文`，删单条用 `/aihot watch remove "Claude Code"`。
  - `watch off` 不接参数；带了参数会提示你改用 `remove`。
  - 第一次订阅或碰到 `409 snapshot_required` 时，会翻页拉快照对齐游标，不补推历史。之后每 5 分钟按游标拉增量，自动过滤掉已经移出精选的条目。
- **额度重置监控**：支持 `codex`、`claude`、`antigravity`、`grok`、`minimax`。比如 `/aihot reset minimax` 看最新状态，`/aihot link minimax` 拿日历链接，`/aihot resetwatch on minimax` 开提醒。
  - 手动查询会复用监控缓存；如果近期记录判断不出最新事件，会自动去查完整日历。
  - 只轮询有人订阅的平台，每 10 分钟查一次 `/recent`，每 6 小时以及重启后会做一次全量核对，清掉已撤回的记录。
  - 只在通知里可见的字段发生变化时才提醒，不推历史。内容里会区分预告、AI HOT 预计窗口和已确认状态——这些记录只反映公开动态，不代表你个人账户已经到账。
- **补发与限流**：
  - 雷达和重置监控会按会话记下每页已发出的条目，中途断了下一轮只补没送到或新更新的部分。
  - 碰到 `429` 会按 `Retry-After` 等待并逐个重试；遇到 AI HOT 2.0 小时级限流（`566` / `567`）会暂停联网 1 小时，期间尽量用有效期内的缓存顶着。
  - 所有主动推送和提醒都需要适配器支持 `send_message`；QQ 官方频道还得最近有消息互动才能发出去。

## 配置

| 配置项 | 默认值 | 说明 |
| --- | --- | --- |
| `items_show_limit` | `10` | `items` 和 `search` 单次最多请求并展示的条数（最大 30） |
| `user_cooldown_seconds` | `5` | 同一用户在同一会话的查询冷却秒数（参数写错不计冷却，填 `0` 不限制，管理员不受影响） |
| `push_enable` | `false` | 是否开启每日推送（没有订阅会话时启动会自动改回 `false`） |
| `push_time` | `08:00` | 每日推送时间（`HH:MM`） |
| `push_timezone` | `Asia/Shanghai` | 每日推送的 IANA 时区 |
| `push_include_hot` | `true` | 每日推送要不要顺便带上热点榜 |
| `show_links` | `true` | 回复和推送里是否附带详情和原文链接 |
| `hide_links_on_qq_official` | `true` | QQ 官方平台默认隐藏链接，不影响 Telegram、OneBot 等其他平台 |
| `image_render` | `false` | 长回复交给 AstrBot 全局文转图（超过字数阈值才转，主动推送不走这里） |
| `card_render` | `false` | 启用深色卡片和按卡片取链接（推送与监控也会用，失败时整组回退文字） |

## 隐私与条款

- **请求与存储**：插件只向 `https://aihot.news/api/v1` 发送查询必需的参数、仓库 User-Agent 和 `Accept-Encoding: gzip`。不需要 API Key，不发用户 ID，也不会上传聊天记录。HTTP 缓存、冷却记录、热榜和卡片链接只放在内存里（热榜和卡片按会话与用户区分，各最多存 128 组）。`data` 下的 KV 只存推送目标、订阅规则、游标、雷达未完成批次的已送达哈希和重置去重哈希（重置状态会自动从 v1–v3 迁到 v4），不存文章正文和原帖链接。
- **卡片渲染**：开了 `card_render` 后，AstrBot 会把 HTML 模板、卡片上能看到的内容和内置图标交给当前配置的渲染服务（搜索卡片带搜索词，雷达卡片带命中的订阅词）。
- **条款与许可**：按《AI HOT 公开使用规则 1.0》（2026-08-10 生效），个人、公益非商业和组织内部使用免费；商业产品、客服、对外代理、公开镜像或批量公开再分发需要先拿书面授权。部署时请按自己的使用场景留意条款要求：[条款](https://aihot.news/terms) · [更新日志](https://aihot.news/changelog) · [Agent 说明](https://aihot.news/agent) · [OpenAPI](https://aihot.news/openapi-v1.json)。代码采用 `AGPL-3.0-or-later`（见 [LICENSE](LICENSE) 与 [NOTICE](NOTICE)，内置图标许可见 [assets/icons/LICENSE](assets/icons/LICENSE) 和 [assets/sources/LICENSE.md](assets/sources/LICENSE.md)）。本插件与 AI HOT 没有附属关系。
