<h1 align="center">astrbot_plugin_aihot</h1>

<p align="center">
  <a href="https://github.com/wcqqq1214/astrbot_plugin_aihot/releases/latest"><img src="https://img.shields.io/github/v/release/wcqqq1214/astrbot_plugin_aihot?style=flat-square&color=4b8bbe&label=version" alt="Latest release"></a>
  <a href="https://github.com/AstrBotDevs/AstrBot"><img src="https://img.shields.io/badge/AstrBot-%E2%89%A54.26.8-4b8bbe?style=flat-square" alt="AstrBot ≥ 4.26.8"></a>
  <img src="https://img.shields.io/badge/Python-%E2%89%A53.12-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python ≥ 3.12">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-AGPL--3.0--or--later-blue?style=flat-square" alt="License: AGPL-3.0-or-later"></a>
</p>

一个面向 [AstrBot](https://github.com/AstrBotDevs/AstrBot) 的 AI HOT 客户端插件：通过 AI HOT 的匿名、只读 REST API v1 展示 AI 行业动态、热点榜、日报和事件详情。

## 功能

- 精选动态：`GET /api/v1/items`，支持命令数量、分类（模型/产品/产业/论文/技巧/观点）与时间窗口（`24h`/`7d`）筛选
- 关键词搜索：`GET /api/v1/items?q=...`
- 当前热点榜：`GET /api/v1/hot-topics`
- 最新/指定日期日报：`GET /api/v1/dailies/latest`、`GET /api/v1/dailies/{date}`
- 日报索引：`GET /api/v1/dailies?limit=...`
- 周报与月报：`GET /api/v1/weeklies/latest`、`/weeklies/{YYYY-Www}`、`/monthlies/latest`、`/monthlies/{YYYY-MM}`，以及对应索引
- 事件详情：`GET /api/v1/stories/{publicId}`，按 API 返回顺序展示最近时间线
- 最新额度重置：`GET /api/v1/codex-resets`、`claude-resets`、`antigravity-resets`、`grok-bot-resets`，按来源区分额度重置、发重置卡或形式未明确，展示适用范围、预计生效时间和当前状态，附北京时间、中文译文和原帖；支持 `all` 一览四平台
- 实验性重置监控：每 10 分钟按需检查各会话已订阅的重置源新增或实质更新（`/recent`），支持一个或多个会话分别勾选 `codex`、`claude`、`antigravity`、`grok` 或 `all`
- 精选增量动态雷达：`GET /api/v1/selected/snapshot` + `/api/v1/selected/changes`，每 5 分钟增量追踪关键词或分类并在命中时主动推送
- 定时周期推送：支持按会话分别开启/关闭**每日日报**、**每周周报**、**每月月报**定时推送
- 精美 HTML 卡片图渲染：可选将日报、周报、月报、热点榜、额度重置与雷达提醒渲染为定制卡片图（包含主动推送），渲染失败时自动回退纯文本
- LLM 工具：注册 `aihot_search_news`、`aihot_latest_daily`、`aihot_hot_topics`，机器人在自然对话中被问到 AI 新闻时可自行调用；可在 AstrBot WebUI 的函数工具管理中停用

插件界面仅承诺本 README 列出的精选动态和关键词搜索功能；其他底层参数按公开接口合同校验，但不作为额外浏览界面承诺。

## 指令

| 指令 | 说明 |
| --- | --- |
| `/aihot` | 查看指令树 |
| `/aihot help` | 指令帮助 |
| `/aihot items [分类] [24h\|7d] [数量]` | 最新精选动态（默认 10 条、7 天，分类支持 模型/产品/产业/论文/技巧/观点，参数顺序任意） |
| `/aihot hot` | 当前热点榜 |
| `/aihot daily [YYYY-MM-DD]` | 最新一期或指定日期日报 |
| `/aihot dailies [数量]` | 日报索引（1–180） |
| `/aihot weekly [YYYY-Www]` | 最新一期或指定周的周报，例如 `2026-W43` |
| `/aihot weeklies [数量]` | 周报索引（1–60） |
| `/aihot monthly [YYYY-MM]` | 最新一期或指定月份的月报 |
| `/aihot monthlies [数量]` | 月报索引（1–60） |
| `/aihot story <名次\|publicId\|链接>` | 事件详情与最近时间线；1–10 视为当前热点榜名次，也可直接粘贴事件页链接 |
| `/aihot search <关键词>` | 关键词搜索（2–200 字） |
| `/aihot reset [codex\|claude\|antigravity\|grok\|all]` | 最新一次重置/发卡事件及当前状态（默认 `codex`，`all` 汇总四平台） |
| `/aihot resetwatch on [源...\|all]` | 管理员为本会话开启指定重置源监控（默认 `codex`），首次不推送历史；可在多个会话分别开启 |
| `/aihot resetwatch off [源...\|all]` | 管理员关闭本会话的指定（或全部）重置监控并清除其去重状态 |
| `/aihot resetwatch status` | 管理员查看订阅会话数、活跃源、上次成功检查时间与最近错误 |
| `/aihot resetwatch clear` | 管理员关闭所有会话的重置监控 |
| `/aihot watch add <关键词\|分类...>` | 管理员为本会话添加精选动态雷达订阅规则（例如 `DeepSeek 论文`） |
| `/aihot watch remove <关键词\|分类...>` | 管理员从本会话移除指定雷达规则 |
| `/aihot watch off` | 管理员关闭本会话的动态雷达 |
| `/aihot watch status` | 管理员查看动态雷达状态与本会话规则 |
| `/aihot watch clear` | 管理员关闭所有会话的动态雷达 |
| `/aihot push on [daily\|weekly\|monthly\|all]` | 管理员为本会话开启每日/周报/月报推送（默认 `daily`），可在多个会话分别开启 |
| `/aihot push off [类型]` | 管理员关闭本会话对应的推送（不带参数时关闭本会话所有已订阅推送） |
| `/aihot push status` | 管理员查看各类推送的订阅会话数与本会话状态 |
| `/aihot push clear [类型]` | 管理员清空所有会话的对应推送并停止定时任务 |

在目标会话执行 `push on` 开启推送。周报固定在北京时间每周一 10:05 推送，月报固定在每月 1 日 10:35 推送。若上周或上月的报告尚未发布，每 5 分钟重查一次，最多等待 30 分钟，超时跳过本期。

可在多个会话分别开启，各类推送共用对应定时任务；最后一个会话 `push off` 或执行 `push clear` 时停止任务。从 1.0.x 升级时，旧版保存的单个目标会自动迁移。`push_enable=true` 但没有目标时会告警并自动回滚为 `false`。推送时先确认当天（北京时间）日报已发布：未发布则每 5 分钟重查一次，最多等待 30 分钟，仍未发布时推送最近一期并注明。推送依赖适配器支持主动发送，机器人重启或适配器不支持主动发送时可能无法投递，其他查询指令不受影响。

## 精选动态雷达

首次订阅或收到 `409 snapshot_required` 时，插件分页读取完整快照，以首屏游标为起点，不推送历史。每 5 分钟按游标合并增量，已移出精选的条目不再推送。相同进度的会话共用查询，分别记录投递进度。某个会话发送失败时，下一轮只对该会话重试未确认的增量；同一轮内已发出的部分消息可能重复。

## 多平台重置监控

输入 `/aihot reset [codex|claude|antigravity|grok|all]` 查看指定平台最新一条重置/发卡事件，或使用 `all` 一次查看全部四个平台的最新摘要。单源查询按已核实发生日期排序；未知时依次采用确认帖时间、预告创建时间，不使用记录编辑时间或未来预计时间，避免旧记录修正挤到最前面。AstrBot 已将 `/reset` 用作开启新会话，本插件保留 `aihot` 前缀避免命令冲突。命令是否需要 `/` 等唤醒前缀取决于 AstrBot 配置。

在目标会话执行 `/aihot resetwatch on [源...|all]`（默认 `codex`，也可同时传入多个源如 `codex claude` 或 `all`）。首次开启先读取完整快照建立基线，不推送已有历史；此后每 10 分钟**仅对至少有一个订阅会话的源**用 `/recent` 检查一次，并遵守服务端缓存与重试信号；AI HOT 规定重置接口每个客户端每 10 分钟最多读取一次，插件缓存会强制这一下限。遇到 AI HOT 2.0 小时级限流（`566`/`567`）时，插件所有接口暂停联网 1 小时，优先使用有效期内的缓存。可为多个会话分别开启不同源，每个会话及每个源各自保存去重基线：重复开启同一源不会重建基线，新会话开启时单独建立基线。同一轮检查发现的多条变化尽量合并发送，超长内容按所属平台安全上限自动分片；只有完整送达的事件才标记为已通知。某个会话发送失败只重试该会话尚未完整送达的事件；完整快照投递失败时，下一轮继续核对完整快照。退订后不再开始向该会话投递新消息，已经交给平台的消息可能仍会送达。监控与每日推送相互独立。

新增事件或通知中可见的状态、预计时间、适用范围、来源及内容变化会触发通知；仅核验时间、更新时间或未展示字段变化不通知。去重按通知中展示的字段值计算，与展示文案无关，插件调整措辞不会重新推送历史；升级时兼容旧版去重记录，内容未变的历史不会因去重算法升级而重新推送。来源帖分别保存内容哈希和发布时间，近期窗口省略旧来源帖不会被误判为内容变化，实际纠错仍会通知。近期窗口不包含更早的事件，因此插件每 6 小时及重启后读取一次完整快照，把接口撤回的记录从去重状态移除，不当成新重置推送。重启恢复订阅和去重状态，在下一轮检查中处理停机期间的变化。发送失败保留未确认状态以便重试；在发送成功与本地保存之间异常退出时，可能重复通知。

输出区分原始预告、AI HOT 预计生效窗口、已核实发生日期和确认帖时间；未知时间保留为未知，确认帖时间不代表精确执行时间。预计窗口及其推算依据仅供参考，以实际到账为准；“进行中”“预计窗口已过”“推测已完成”均不代表官方确认完成。重置形式或适用范围未明确时会直接标注，适用产品与用户范围分别展示。优先展示完整中文译文，无完整译文时使用来源节选或原文。`上游最近核验` 是服务端最近成功核验时间，可能滞后于当前时间。记录反映公开事件，不代表个人账户额度或实际到账情况。

主动通知需要适配器支持 AstrBot 的 `send_message`。QQ 官方 API 适配器（AstrBot ≥ 4.26.8）支持私聊和群聊主动发送，但受 QQ 平台的主动消息频次限制；频道场景需要近期有消息互动，否则 AstrBot 会跳过发送，开启时插件会提示这一限制。无法收到通知时可使用 `/aihot reset` 查询。功能默认关闭，安装或重载插件不会自动为未订阅的会话开启通知。

## 输出示例

```text
AI HOT 动态
1. 新模型发布……
   摘要……
   - 来源：Example
   - 详情: https://aihot.news/...

数据来源：AI HOT（https://aihot.news/）
```

日报、周报、月报、索引和时间线会尽量展示 API 返回的完整范围；达到单条消息安全上限时会明确提示省略数量。所有输出都保留产品级来源标注，链接字段按 API 实际返回展示，不假定每条记录同时提供 AI HOT 与第三方链接。

## 安装

将仓库克隆到 AstrBot 的插件目录：

```bash
cd AstrBot/data/plugins
git clone https://github.com/wcqqq1214/astrbot_plugin_aihot
```

启用插件后，AstrBot 会安装 `httpx`。插件运行时不要求 API Key，也不把 AstrBot 加入自身 runtime 依赖。

## 配置

- `items_show_limit`：动态和搜索单条回复最多展示条数（默认 10，最大 30）；插件只向 AI HOT 请求要展示的条数
- `user_cooldown_seconds`：同一用户在同一会话中两次查询指令的最短间隔秒数（默认 `5`，`0` 表示不限制，管理员不受限制）
- `push_enable`：是否启用每日推送（默认 `false`；必须同时存在目标会话）
- `push_time`：每日推送时间 `HH:MM`（默认 `08:00`）
- `push_timezone`：日报推送的 IANA 时区（默认 `Asia/Shanghai`）
- `push_include_hot`：推送是否附带热点榜（默认 `true`）
- `image_render`：长回复是否渲染为图片（默认 `false`，即跟随 AstrBot 全局文转图设置）；开启后超过 AstrBot 文转图字数阈值的指令回复会以图片发送，图片中的链接不可点击，主动推送不受影响
- `card_render`：是否启用定制 HTML 卡片图渲染（默认 `false`）；开启后日报、周报、月报、热点榜、额度重置与动态雷达提醒都会以结构化卡片图发送（包含主动推送），渲染失败时自动回退为纯文本
- `show_links`：回复中是否显示详情、原文和原帖链接（默认 `true`）；关闭后改为只显示不带链接的来源标注
- `hide_links_on_qq_official`：在 QQ 官方平台自动隐藏链接（默认 `true`）；开启后即使全局 `show_links` 为 `true`，仅在 QQ 官方机器人平台上自动脱链，不影响 Telegram/OneBot 等其他平台
- 对 Discord、Telegram、QQ 官方、企业微信、钉钉等有单条字数限制的平台，未开启 `image_render` 时会按平台上限沿换行边界自动分片发送

## 数据流与隐私

- 查询词 `q` 会发送到 `https://aihot.news/api/v1/items`；仅发送本次命令所需参数。LLM 调用 `aihot_search_news` 时，由模型生成的搜索词同样会发送到该接口。
- 请求带有标识本插件及仓库地址的 User-Agent 与 `Accept-Encoding: gzip`，不发送 actor ID 或其他用户标识。
- `push on` 保存当前会话的 `unified_msg_origin`，用于之后主动投递；`push off` 删除本会话，`push clear` 删除全部。
- `resetwatch on` 通过 AstrBot 插件 KV 存储在 `data` 下保存目标会话、已订阅重置源、事件 ID、内容哈希及来源帖发布时间；不持久化原帖文本、原帖链接或完整 API 响应。`resetwatch off` 删除本会话对应源的状态，`resetwatch clear` 删除全部。
- `watch add` 通过 AstrBot 插件 KV 仅保存同步游标 `cursor`、目标会话与用户设置的关键词/分类代码；不持久化 AI HOT 文章标题、摘要或链接。
- 重置监控状态会从 v1/v2/v3 自动迁移到 v4，按会话与重置源保存各自的去重基线。回退到不支持 v4 存储格式的旧插件版本后，需要在目标会话重新执行 `resetwatch on`。
- HTTP 响应和 ETag 只保存在插件进程内的有界内存缓存；指令冷却只在内存中记录会话与发送者 ID 和最近查询时间；不会上传聊天历史。
- 插件不要求、不保存 AI HOT API Key，也不会把聊天内容作为搜索词以外的数据上传。
- 日志可能记录请求错误和推送目标，部署者应按自己的日志保留策略管理日志。

## AI HOT 条款提示

AI HOT 更新日志显示，《AI HOT 公开使用规则 1.0》已于 **2026-08-10** 生效：个人非商业使用、公益非商业项目和组织内部使用仍可匿名免费接入；收费产品、客户服务、公开镜像、对外代理/转售、批量公开再分发以及向外部提供的模型应用等用途，需要事先取得书面授权。仅因 API 无需 Key、接口公开、未收费或已标注来源，并不自动获得这些用途的授权。

本仓库只提供 AstrBot 客户端代码，不包含 AI HOT 数据副本，也不代表任何具体部署场景已经获准。部署者应自行确认机器人所在会话、产品或服务符合最新规则，不要将插件部署为对外数据代理或镜像。当前实现仅保留有界内存缓存，回复保留 AI HOT 来源链接，并按 API 返回的缓存、条件请求和重试信号访问服务；原始来源的版权和事实准确性仍由相应来源负责。

本项目已经使用新版 `/api/v1` 接口和 `aihot.news` 域名，不使用旧 `/api/public` 接口和旧域名 `aihot.virxact.com`；根据 AI HOT 的接入说明，旧接口和旧域名于 **2026-10-31** 一起停用，因此不需要迁移代码。

条款与接口文档：

- <https://aihot.news/changelog>
- <https://aihot.news/terms>
- <https://aihot.news/agent>
- <https://aihot.news/openapi-v1.json>

## 许可证与声明

本项目代码采用 SPDX `AGPL-3.0-or-later`，完整文本见 [LICENSE](LICENSE)，版权声明见 [NOTICE](NOTICE)。本插件与 AI HOT 无附属关系；使用数据时请遵守 AI HOT 最新公开条款及原始来源要求。未使用未经授权的 AI HOT 品牌图片，logo 仅可由部署者按其许可自行添加。
