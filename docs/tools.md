# 工具参考

15 个工具、2 个资源、1 个提示词。签名以 [`freeze-manifest.json`](./freeze-manifest.json) 为准
（CI 会校验它和运行中的 server 一致）；本页讲"怎么用"。

约定：`*` = 必填。所有时间参数接受 ISO 8601，内部统一存成 `YYYY-MM-DDTHH:MM:SSZ` 并按字符串比较，
带时区偏移的写法会在入口归一化（`2026-11-02T07:00:00+08:00` → `2026-11-01T23:00:00Z`）。
列表类工具有 `limit` 上限（默认 20，最大 100，可由部署方收窄）。

## 订阅管理

| 工具 | 参数 |
|---|---|
| `add_subscription` * | `url*`, `title`, `tags`, `user_agent`, `headers`, `muted`, `include_keywords`, `exclude_keywords`, `fetch_interval` |
| `update_subscription` * | `subscription_id*`, `title`, `tags`, `user_agent`, `headers`, `disabled`, `muted`, `include_keywords`, `exclude_keywords`, `fetch_interval`, `url` |
| `remove_subscription` * | `subscription_id*` |
| `list_subscriptions` | `tag`, `failing_only` |
| `discover_feed` * | `url*` |

- `headers` 是字符串到字符串的映射，用于每源鉴权（`Authorization`、`Cookie` 等），只在抓取该源时使用。
- `include_keywords` / `exclude_keywords` 是大小写不敏感的包含匹配；被 `exclude_keywords` 命中的条目
  记为 `filtered=1`，在所有列表/摘要/搜索里都不出现（保留是为了让规则变了能重新判断）。
- `muted` 的源不参与聚合视图（digest、list_entries 不带 `subscription_id` 时），但按 id 查仍然可见。
- `fetch_interval` 是每源最短抓取间隔（秒），0/未设表示跟随全局；上限 2147483647。
- `failing_only=true` 返回 `last_error` 非空或已禁用的源，并附 `remediation`（先查 TLS，再按 401/403、404/410 给建议，其余归为瞬时错误）。
- `disabled` 的源不会被任何自动流程抓取（Temporal 轮次和进程内循环都会跳过），只有 `fetch_feed(subscription_id=…)`
  这种显式按 id 的调用会抓取并重新启用它 —— 这是刻意的恢复通道。

`rss://subscriptions` 资源返回与 `list_subscriptions` 相同的数据；任何订阅变更都会推送
`notifications/resources/updated`。

## 抓取

| 工具 | 参数 |
|---|---|
| `fetch_feed` | `subscription_id` |
| `server_status` | — |

- `fetch_feed()` 不带 id = 抓取全部（受 `disabled` / `fetch_interval` / `ttl` / `skipHours`/`skipDays` 门控，
  返回里 `skipped` 计数和每源 `reason` 说明为什么跳过）；带 id = 只抓那一个，忽略间隔门控。
- `server_status()` 返回 `database`（引擎与计数）、`feeds`（ok/failing/disabled/muted/never_fetched/empty）、
  `fetching`、`retention`（含上次 prune 与累计删除）、`reading`（pending/delivered_24h/by_tag）、
  `failing_feeds`、`warnings`。**`warnings` 为空才代表没有已知问题**。

## 阅读

| 工具 | 参数 |
|---|---|
| `list_entries` | `subscription_id`, `unread_only`, `limit`, `since`, `include_duplicates`, `tag`, `starred`, `exclude_tags`, `held_only` |
| `search_entries` * | `query*`, `subscription_id`, `unread_only`, `limit`, `include_duplicates`, `tag`, `since`, `exclude_tags`, `held_only` |
| `read_entry` * | `entry_id*`, `fetch_full`, `mark_read` |
| `get_digest` | `since`, `tag`, `max_entries`, `per_feed`, `include_delivered`, `replay_days`, `mark_read`, `exclude_tags` |
| `mark_entry` | `entry_ids`, `subscription_id`, `read`, `tag`, `before`, `all`, `exclude_tags` |
| `hold_entry` | `entry_ids`, `batch`, `reason` |
| `release_entry` * | `entry_ids*` |
| `star_entry` * | `entry_ids*`, `starred` |

- `list_entries` / `search_entries` 默认不含正文（`content=None`），正文只在 `read_entry` 返回。
- 列表类响应（`list_entries` / `search_entries` / `get_digest` / `rss://entries/unread`）里的 `summary` 最多保留约 1500 字符，超出以 `…` 结尾；完整的 `summary` 和 `content` 用 `read_entry` 取。
- 每个工具都带 MCP annotations：只读工具（`list_*` / `search_entries` / `server_status` / `export_opml` / `discover_feed`）标 `readOnlyHint`，`remove_subscription` 标 `destructiveHint`；`read_entry` 与 `get_digest` 会写状态（已读 / 投递游标），所以不标只读。
- 无效输入会得到带原因的错误：超出 64 位的 id 视为"不存在"，`replay_days` 上限 36500，header 名/值或 `user_agent` 含控制字符、`discover_feed` 的 URL 不合法都会被拒绝。订阅 URL 会规范化（scheme 与 host 小写、去掉 `#fragment`），所以大小写不同的同一地址不会重复订阅；标签会去空白、去重。
- `include_duplicates=false`（默认）隐藏跨源重复的副本；副本通过 `duplicate_of` 指向保留的那条。
- `get_digest` 是主入口：按源取 `per_feed` 条、组装时去重、默认跳过**之前已经投递过**的条目。
  - `include_delivered=true` 关掉投递过滤（重看全部）
  - `replay_days=N` 只重发"上次投递早于 N 天前"的条目
  - `mark_read=true` 把本次返回的标记已读（**星标条目不动**），并推送 unread 资源更新
  - 响应里的 `delivered` / `marked_read` / `pending` 分别是本次条数、本次标记数、剩余未投递未读数
- `mark_entry` 的批量清扫（`tag` / `before` / `all`）**不碰星标条目**；要改星标条目必须用 `entry_ids`。
- `read_entry(fetch_full=true)` 会在线抓原文并用 readability 抽正文；`mark_read=true` 顺手标记已读。

### 内容拦截：`exclude_tags` 与 hold

下游模型（如 DashScope 的输入审核）会因为一条敏感新闻拒绝整个请求，而且被拒的 digest 留在对话里，之后每一轮都会再被拒。两个杠杆：

- **按标签排除整个源**：给源打上标签（如 `sensitive`），`list_entries` / `search_entries` / `get_digest` / `mark_entry` 的 `exclude_tags` 就会跳过这些源。服务端用 `RSS_MCP_DEFAULT_EXCLUDE_TAGS=sensitive` 设默认值；调用方传 `exclude_tags=[]` 表示不排除，传别的列表表示覆盖默认值。指定 `subscription_id`，或 `tag` 恰好是被排除的标签，视为显式选择，不排除。`mark_entry` 的批量清扫同样跳过被排除的源，所以"全部标已读"不会悄悄吞掉没看过的敏感内容。
- **按条目 hold**：`hold_entry` 把条目隔离出所有列表、搜索、digest、未读数和资源（`read_entry` 仍可按 id 读，`held_only=true` 可列出）。传 `entry_ids`，或 `batch`（`get_digest` 响应里的 `batch`，或 `"last"` = 最近一次投递）把整次 digest 一起 hold。hold 在重新抓取后依然有效，`release_entry` 解除。
- `get_digest` 响应里的 `withheld` 只给计数（`held_entries`、`excluded_feeds`、`excluded_tags`），不含标题，所以 agent 能知道有内容被留下，又不会把它带回上下文。
- **`RSS_MCP_BLOCKED_TAGS` 是硬封锁**，和上面的软排除不同：带这个标签的源不会被 `fetch_feed`（含批量与按 id）抓取，指定它们的 `subscription_id` 时 `list_entries` / `search_entries` 返回空列表，`fetch_feed` / `mark_entry` 报"不存在"，`read_entry` / `star_entry` 对它们的条目一律当作不存在；聚合视图（`get_digest`、未读资源）同样不含它们，`list_subscriptions` 与 `rss://subscriptions` 不列出，`update_subscription` / `remove_subscription` 也无法改动它们（所以不能通过去掉标签来解封）。`exclude_tags=[]`、指定 `subscription_id` 或 `tag` 都无法绕过。Temporal worker 通过 `list_subscriptions` 取源，所以也不再抓取。
- 推荐的 agent 恢复流程：模型端返回审核错误（如 `data_inspection_failed`）→ 从对话里丢掉那次 `get_digest` 的结果 → `hold_entry(batch="last")` → 重试一次。

`rss://entries/unread` 返回未读列表；读状态变化（`read_entry` / `mark_entry` / `get_digest(mark_read=true)`）
会推送更新。

## 导入导出

| 工具 | 参数 |
|---|---|
| `import_opml` * | `opml*` |
| `export_opml` | — |

- `import_opml` 把 OPML 的 folder 名转成 tag，已存在的 URL 跳过。
- `export_opml` 输出可直接导入其他阅读器的 OPML。
- 整库（含已读/星标、投递状态、去重链接）用 CLI：`rss-mcp export-db` / `import-db`，
  见 [deployment.md](./deployment.md#备份与恢复)。

## 提示词

`daily-digest` —— 一段可直接喂给宿主的提示词，让模型调 `get_digest` 并总结当天内容。