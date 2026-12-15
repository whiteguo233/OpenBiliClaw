# PR #150：跨平台访问、历史补查与回放（2026-12-13）

本轮在独立工作区接续 `b6488a73`。**通过的是针对性回归，不是六站登录后检索成功，也不是模型已完成综合。** 本轮未复制凭据、未请求付费模型、未把本地资料上传为评测集。

## 观察与证据边界

[前一轮在线验收](2026-12-12-chat-tracks.md)中的六条历史正文是专门植入的测试数据。13 个回合完成回放不代表 83 次调用全部成功。前一轮存在模型中断；完整跨站结论须按实际正文、出处和未完成项另验。

接手前的诊断记录如下，不能从凭据或心跳状态推断搜索已通过。只记录分类，不保存请求详情、正文或个人标识。

| 渠道 | 此前观察 | 还不能确认的事项 |
| --- | --- | --- |
| 知乎、小红书 | 扩展心跳有登录信号 | 真实搜索及原文能否返回 |
| Reddit | 本地凭据检查通过，原生搜索曾超时 | 当时的凭据是否仍被站点接受、是否可读正文 |
| X | 实际关键词请求曾返回 HTTP 404 | 无法确认是上游变化还是资源不可用。不能从 404 推断退出登录或零结果 |
| 抖音 | 活体验证不确定；旧桥接任务曾被领取但未在原时限内完成 | 新执行时限下的实际页面与结果 |
| Linux.do | 心跳未通过，普通站点访问受限 | 真实检索能否访问，不认定仅需登录 |

六站同时返回不同限制、随后取回历史快照的演练使用**模拟失败**。历史快照不是实时帖子；只有标题时不会自动打开；简介不能支持独立原文或当前报价。

## 自动化复现

从仓库根运行，开发环境依赖就绪且 `PYTHONPATH=src`。不同测试集合有重叠，数字不可相加。宽回归先在接手版本运行，后续新增用例与修复用聚焦集复测。

- `pytest -q tests/test_chat*.py tests/test_agent*.py tests/test_purchase*.py tests/test_*reddit*.py tests/test_*zhihu*.py tests/test_x_client.py tests/test_x_source_health.py tests/test_discovery_inspiration_provider.py tests/test_discovery_source_chat_routing.py tests/test_source_task_completion_protocol.py tests/test_source_task_queue_transactions.py tests/test_*youtube*.py tests/test_*bilibili*.py tests/test_*dialogue*.py tests/test_network_proxy_isolation.py tests/test_durable_chat_reply_api.py tests/test_legacy_chat_stream_idempotency.py`：1,543 通过；`test_nav_info_integration` 跳过。
- `pytest -q tests/test_chat*.py tests/test_x_client.py tests/test_discovery_inspiration_provider.py tests/test_api_reddit_tasks.py tests/test_api_zhihu_ingest.py tests/test_reddit_tasks.py tests/test_zhihu_tasks.py tests/test_source_task_queue_transactions.py`：353 通过。覆盖 X 404 / 410、原始响应脱敏、扩展领取及执行分段计时、Reddit 帖子或评论身份与站外链接分离、JSON 分页提示和异常响应。
- 新增两条历史回查用例，修复前均把第二份收录认成了 `body`；修复后，不管按条目标识还是按本地范围和 URL 偏移读取，正文仍为 `snapshot`，不能通过原文引用核对。
- `test_caption_track_survives_durable_api_replay_without_a_second_read` 使用固定 500 条合成英文字幕、真实 AgentLoop 和本地 SQLite。对比 `POST /api/chat/turns` → `POST /api/chat/agent/stream` → `GET /api/chat/turns/{turn_id}` → 重发同一 stream：附件逐条一致，来源、语言、链接与时间码保留，正文分页，两次 stream 只触发一次读取。
- `ruff check src/ tests/`、改动 Python 文件的 `ruff format --check`、`mypy src/`（434 个源文件）和 `git diff --check` 通过。
- `node --test tests/js/*chat*.test.mjs`：100 通过。扩展目录 `npm run typecheck` 通过，`node --test --experimental-strip-types tests/*reddit*.test.ts tests/*zhihu*.test.ts tests/*chat*.test.ts`：146 通过。
- 扩展目录 `npm test`：1,914 / 1,915 通过。唯一失败 `tests/native-save-shared.test.ts:352` 要求 README 包含旧版“6/6”原生保存文案。在未改动的 `b6488a73` 目录下只跑 `node --test --experimental-strip-types --test-name-pattern='README prose reports all six' tests/native-save-shared.test.ts` 可复现。未改动该断言或补回过时文案。

## 登录后手动复验

1. 使用获准的登录态和当前构建的扩展，确认后端与扩展来自同一版本。分别观察各站搜索与阅读，不用心跳替代阅读。
2. 在「聊一聊」输入“跨平台研究，在知乎和 Reddit 搜索 Blender”。检查搜索命中后打开的是原站链接；登录、验证、限流或 403 必须显示各自限制。若需用户确认或验证，停止该渠道，不反复尝试。
3. 展开工具过程并重载历史。允许历史补充时，历史正文、历史简介与标题应分开；换成“不要用本地资料”后不得查询本地历史。
4. 核对原文内容与答案逐项对应。模型中断、缺少跨站原文或引用时保留已读材料和缺口，不作为完整比较通过。
