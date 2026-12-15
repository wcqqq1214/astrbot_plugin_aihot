# TODO

## 模型排行榜（待官方 API）

- [ ] 接入 AI HOT 模型排行榜（`/leaderboard`）
  - 现状：公开 API（`openapi-v1.json`）尚未提供排行榜端点，数据目前仅渲染在网页 HTML 中；`/api/v1/items?category=ai-models` 为模型新闻而非榜单。
  - 计划：等官方补充 API 后再接入，避免依赖容易变动的页面结构。
