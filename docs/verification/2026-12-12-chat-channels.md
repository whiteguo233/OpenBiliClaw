# PR #150 多渠道研究回归

> 下表记录第一轮结果。字幕、转写、微博、Bangumi 和 Instagram 后续改动见[原作品阅读复验](2026-12-12-chat-documents.md)。

2026-12-12，本机独立 worktree、独立配置和 SQLite，正式 API 只监听回环地址。浏览器使用空白 Chromium 资料目录和当前分支构建的扩展，没有导入私人登录信息。关闭调度，按需启用来源，Reddit 使用扩展。记录见 [渠道探测、工具序列、选购回复和重载核验](results/2026-12-12-chat-channels.json)。

## 结论与边界

15 个来源族分别探测。对可用的搜索工具取首条作品做阅读请求。随后通过聊天接口执行 17 个真实回合，再用仓库脚本跑 2 个回合，共 203 次工具调用。19 个回合的 SSE 最终文本与持久化回复一致。每个回合有独立会话。记录覆盖修复过程，重复案例标为 `before` 的是早期运行，最后两项 smoke 在引用修复提示更新后执行。

完整研究质量仍受模型和站点连接影响。日常配置的模型名称在本次试请求中返回 HTTP 400，隔离环境改用同一服务列出的 `sensenova-6.8-flash-lite`。单次请求可返回 200，但多次发生 HTTP 429 和冷却。部分回合在汇总中断后由程序返回材料。最后一次全平台回合执行了两次汇总，引用核对后保留原文列表，仍未产出可靠综合对比。会话完成、资料可用和模型完成综合需要分别判断。未变更用户日常配置。

## 逐渠道实测

| 访客渠道 | 输入 | 观测和复核 |
| --- | --- | --- |
| GitHub | FastAPI | 搜到 3 个仓库，打开第一个取得 1500 字符 README。另一次只用两个指定 URL 的请求分别取得 FastAPI 和 Flask 的 README。 |
| V2EX | AI | 默认直连网络失败。显式启用 `[sources.v2ex] chat_use_network = true` 后通过系统网络取得 3 条，首条读取 72 字符正文。另一回合的 Python 和显示器查询在最新及热门主题中无匹配。覆盖仅限这两批主题。 |
| 公开网页 | FastAPI official documentation | 公开检索命中 3 条，首条取得 1500 字符网页正文。 |
| B 站 | Blender 入门 | 3 条命中，首条仅 183 字符简介。部分选购视频只有标题，未计作实测。 |
| Bangumi | 葬送的芙莉莲 | 3 个条目，按作品 ID 取得 130 字符简介。 |
| TikTok | coffee | 访客话题检索命中 3 条。通用页面读取失败，改为固定站点按作者与作品 ID 校验后，同一作品取得 145 字符简介。没有把简介计作字幕。 |
| YouTube | Blender Foundation | 3 条命中，oEmbed 取得标题、作者。 |
| 微博 | 故宫 | 3 条命中。独立打开及与 B 站联查时均未取得可核对的公开正文。仅保留搜索预览和缺口。 |
| 知乎 | 显示器推荐 | 扩展领取任务，页面要求登录。 |
| Reddit | Python | 单独测试要求登录。共用扩展并发时曾等待 30 秒超时，按扩展串行后同一全平台问题明确返回要求登录。 |
| 小红书 | 咖啡手冲 | 扩展未取得可核验笔记。全平台复查也识别到检索间隔和无可核验结果。 |
| 抖音 | Blender 教程 | 触发人工验证，另一次处于平台冷却状态。 |
| Linux.do | 开源 | 扩展收到站点限制访问。 |
| X | Python | 访客连接缺少站点登录。 |
| Instagram | coffee | 工具登记检查确认没有聊天关键词搜索能力，未发站内请求。现有话题及作者发现不计入本项。 |

## 端到端案例

- 全平台搜索「Python」在同一回合尝试 13 个关键词连接和公开网页。修复后共 28 次工具调用，14 个来源中 8 次检索有正常返回，包含 1 次限定范围内无匹配。14 次阅读得到 4 份原文、8 份概要和 2 次失败。检索与阅读约 80 秒，含模型收尾共 172.2 秒。三路并发依然会等待批内最慢的请求。
- 六个平台搜索「AI」时，GitHub README、V2EX 正文和 B 站标题或简介与知乎、X 的登录限制、Instagram 能力缺口一同返回。仅用微博和 B 站、仅用 B 站和知乎、TikTok 与 YouTube、GitHub 与公开网页及 V2EX 也分别跑过。
- 隔离数据库预置本次从 GitHub 取得的 FastAPI 公开 README 片段。与在线副本的前 1500 个字符一致。只用本地的请求只有本地检索与读取。同 URL 的两份快照不能算成两个独立公开来源。
- 普通问法“我现在想买一台显示器，预算一千到两千元，主要用来办公，推荐哪款？”最终用 18 次工具调用取得两个无附加条件的同币种报价及规格。相同缩放下优先显示空间时指向 [S2725QS](https://www.dell.com/zh-cn/shop/monitors/apd/dell-s-27-4k-%E6%98%BE%E7%A4%BA%E5%99%A8-s2725qs/s2725qs_monitor/-)，当次标价 1899 元，3840 × 2160。优先节约预算时指向 [P2426H](https://www.dell.com/zh-cn/shop/monitors/apd/dell-pro-p-24-%E6%98%BE%E7%A4%BA%E5%99%A8-p2426h/p2426h/-)，当次标价 1209 元，1920 × 1080。差价 690 元。保留了 [WIRED 的同款评测](https://www.wired.com/review/dell-27-plus-4k-monitor-s2725qs/)中关于刷新率的短摘。没有给出全市场最优结论。
- 同价位“全平台”选购的首批来源包括 B 站、知乎和公开网页。知乎要求登录后接续 V2EX，主题检索未匹配后接续 YouTube，最终有条件地比较标价。同一问题只允许 B 站与 V2EX 时未调用全网工具，也未虚构报价。选购按问题选择渠道，和明确的“全平台搜索「关键词」”不同。
- [桌面 1440 × 960](assets/2026-12-12-chat-channels/desktop-final.png) 及 [移动 390 × 844](assets/2026-12-12-chat-channels/mobile-final.png) 打开同一已保存回合，分别展示 14 项来源。列表实际宽度和滚动宽度分别为 738/738、356/356 像素。扩展完成构建、后台领单与共享组件回放测试。ACP 请求 `gemini-4-neon-high` 返回个人额度已满，本轮未获得该模型的页面复核。

## 回归入口

在隔离的本地实例上启用目标渠道并连接测试扩展。脚本会创建会话并使用真实模型和渠道配额。无需提供日常数据库或账号。输出中不含会话 ID、原始请求参数和回复正文。

```bash
python scripts/smoke_chat_research.py --port 18761 links scoped
# 示例：按隔离实例实际启用的关键词、话题及网页渠道填写完整清单
python scripts/smoke_chat_research.py --port 18761 --all-platforms github,v2ex,web all monitor
```

历史 JSON 中的 `checks_passed` 只检查回合保存、流式终态和对应场景的工具边界。另查 `model_interrupted`、`comparison_incomplete`、`primary_documents` 和 `cited_primary` 判断资料深度。旧记录使用脚本验证了第一行，另两个场景通过相同接口的详细记录程序执行。正式验收应复核判据及来源对结论的支持。

新版分别报告 `flow_passed`（回放及调用边界）、`quality_passed`（最低证据要求）和 `all_coverage_passed`（仅 all，指定关键词尝试的渠道是否与给定清单一致）。`checks_passed` 和退出码要求适用项全部通过；all 未提供清单时覆盖为 null、退出非零。尝试不代表成功或搜遍全站；限制与空结果仍须另查。跨平台要求至少两家来源的在线原文及完整引用，历史收录不计；links 要求两个指定链接，monitor 保守核对同一行的完整商品名、引用和结构化无条件预算内人民币标价。未匹配则人工核对。通过不证明语义、报价有效性或选购结论。

```bash
pytest -q --disable-warnings tests/test_chat*.py tests/test_agent*.py tests/test_purchase*.py tests/test_*v2ex*.py tests/test_tiktok*.py tests/test_*inspiration*.py tests/test_config.py
ruff check src/ tests/ scripts/smoke_chat_research.py
mypy src/
openbiliclaw config-show
node --test tests/js/*.test.mjs
cd extension
npm run build
node --test --experimental-strip-types tests/agent-chat.test.ts tests/popup-agent-chat.test.ts tests/chat-layout.test.ts
```

本轮相关 Python 回归通过 1580 项，Ruff 和 MyPy 通过，类型检查覆盖 429 个源文件。`config-show` 通过。Web 测试通过 216 项，扩展构建通过，列出的扩展测试通过 40 项。首轮扩大回归发现默认审批摘要丢失，恢复后 125 项审批和网页工具测试通过。材料标签细分后，原先只核对“仅标题”的断言改为逐类检查，同时断言这些材料不能计为正文。最终重新执行了上述相关回归，未重跑整个项目的所有测试。
