# 「聊一聊」多平台研究实测

2026-12-03，在本机独立 worktree 启动正式 API、SQLite 和已构建的 Chromium 扩展。通过桌面 Web、390 像素宽的移动 Web 和扩展弹窗发消息。逐平台测试使用同一套聊天建会话、提交、SSE 和最终回合查询接口，保存真实模型的工具调用结果。网站操作使用独立访客浏览器。针对扩展投递失败，另用本机正常联网代理和仅绕过代理的回环后端重测；两次均未导入个人登录信息。收藏样本来自 GitHub 公开返回的 Pallets 项目。测试数据目录与日常使用的数据分开。

## 来源覆盖

覆盖仓库登记的 15 个来源族。对于每个来源分别记录平台返回、打开原链接后取得的材料，以及阻断位置。下表只代表当次环境。

| 来源 | 实际搜索和阅读结果 |
| --- | --- |
| 哔哩哔哩 | 搜到 Blender 教程，首轮结果含一条只在简介中推广教程的动画。调整排序后，手机聊天逐条打开三条相关课程，实际取得两份视频简介、一份课程网页正文。另一次查询取得两份简介和一个标题，样本分集未返回字幕。 |
| GitHub | 在 GitHub 搜到仓库，按该仓库的公开 README 解释 SQLite 命令行工具与 Python 库的用途。扩展弹窗也显示仓库引用。[sqlite-utils](https://github.com/simonw/sqlite-utils) |
| Bangumi | 搜索返回作品条目，按原链接的 subject ID 取得官方简介；回复引述了勇者旅程结束后的故事设定。[葬送的芙莉莲](https://bgm.tv/subject/305429) |
| YouTube | 搜到 Blender Foundation 的影片，从 oEmbed 核对标题和作者。最终回复写明“仅取得标题和作者”。[影片原页](https://www.youtube.com/watch?v=Y-rmzh0PI3c) |
| TikTok | 搜到带作者和视频 ID 的作品链接。复测按实际命中链接读取，网页超时，未取得原文。[命中的视频](https://www.tiktok.com/@denmarkus_cool/video/7705560870805343510) |
| 微博 | “故宫”有带状态 ID 的命中；打开原链接后公开页面没有可提取正文。一次复测中模型汇总失败；后续完整回合向用户说明了取得的预览和正文缺口。[首轮命中的微博](https://weibo.com/6597747054/Ru7IIdgGY) |
| V2EX | 产品通过直连获取最新及热门主题后筛选关键词。本机多次检索超时。相同公网 API 经本机代理可取得数据，直连探测超时，聊天流程按产品的直连配置记录失败。 |
| 小红书 | 首轮在关闭后台调度时无人领单而超时。修复后在同一配置复测，已安装扩展领取“咖啡手冲”任务并返回 `xhs_empty_result`，页面未提供可核验的笔记。未将此结果算作全站零命中。 |
| 抖音 | 扩展实际收到 `captcha_required`，未取得作品。 |
| 知乎 | 扩展实际收到 `zhihu_login_required`，未取得回答。 |
| Reddit | 初次扩展投递失败。切至系统代理后扩展返回 `reddit_login_required`，同一访客浏览器打开搜索页时显示 “Prove your humanity”。 |
| Linux.do | 初次扩展投递失败。系统代理下搜索页返回 HTTP 403，标题为 “Just a moment...”，扩展记录 `linuxdo_access_blocked`。 |
| X / Twitter | 搜索连接返回 `XMissingCookieError`。访客环境没有可用的站点登录连接。 |
| Instagram | 实际请求确认当前没有面向聊天的关键词搜索连接。现有创作者、标签等发现能力与此项分开验收。 |
| Web | 提交公开 URL 后成功读取页面标题和正文，回复给出同一网址。[Example Domain](https://example.com/) |

可核对每次回合的状态、检索来源、阅读工具、材料类型、首条命中和收藏原链接。机器记录筛除了网页查询中的临时跟踪参数。[脱敏工具记录](results/2026-12-03-chat-research.json)

## 跨平台与资料范围

- 在一个问题里让 GitHub 查 `sqlite-utils`，Bangumi 查《葬送的芙莉莲》。同一回合有两次独立的平台检索，阅读事件分别返回 `readme` 和 `description`，最终回复包含对应原链接和取自材料的说明。
- 同主题跨平台任务让新手先学 Blender，再看源码。B 站打开了入门作品；GitHub 最初把第三方项目当成目标。复测按项目名称核对，打开 `blender/blender` 的 README。该仓库在 GitHub 的公开说明中标为官方镜像。[GitHub 镜像](https://github.com/blender/blender)
- 对照已有资料与网络原文时，在本地 GitHub 收录中命中 `pallets/flask` 和 `pallets/flask-docs`。复测读取了目标仓库的本地简介和在线 README，回答附原链接和本地简介摘录。[Flask 仓库](https://github.com/pallets/flask)
- 隔离库有 11 个公开 Pallets 项目属于收藏，另有一个仅属于“稍后再看”的 `pallets/flask-docs`。早期模型在尚有下一页时提前合计为 10。修复后两批实际返回 10 和 1，逐个比对后，回复中的 11 个 URL 与预期清单及升序顺序完全一致，未混入反例。追问上一答第二条，实际按同一原 URL 在收藏范围内读取，回复逐字引用 “Shared actions for the pallets repositories”。[对应仓库](https://github.com/pallets/actions)
- 沿原链接读取时，工具分别标明标题、元数据、简介、README、正文或字幕。搜索预览、缺字幕、站点无法访问及模型在汇总阶段报错分别保留在工具轨迹和最终回合状态中。

## 页面与模型

- 桌面端刷新后重新打开联合任务，两条引用仍指向同一仓库及作品。手机端展开已完成的 YouTube 检索，看到本批 1 条和实际取得的元数据。[桌面联合检索](assets/2026-12-03-chat-research/desktop-final.png) · [手机工具明细](assets/2026-12-03-chat-research/mobile-tools.png) · [手机 B 站实测](assets/2026-12-03-chat-research/mobile-bilibili.png)
- Chrome 加载本分支的扩展构建，从聊天标签发送 GitHub 查询，并点击引用打开原仓库；通过系统代理访问目标页返回 HTTP 200。切换至没有后端监听的本机测试端口，确认离线提示、重连按钮与禁用发送，恢复端口后重新连接。[扩展回答](assets/2026-12-03-chat-research/extension-final.png) · [离线状态](assets/2026-12-03-chat-research/extension-offline.png)
- 真实模型请求使用现有商汤渠道的 Kimi K3，以及项目已签名硅基流动组件的 Qwen3-8B。测试期间出现过模型限流、免费组件暂不可用及本地模型等待超时。失败回合单独记录，验收以完成回合及其工具返回为准。
- 通过 ACP 把真实 Chromium 截图交给 Antigravity `gemini-4-neon-high`。按前两轮反馈修复了扩展断连可发送、手机重复进度和工具名裸露、只读到元数据时的提示，以及引用的站点可见性。链接实际跳转、收藏范围与内容层级另由浏览器和工具记录核验。

最终由同一模型通过 ACP 复核四项，桌面完成态、手机材料层级、手机与扩展目标域名、扩展离线外观均通过。离线发送按钮的实际禁用与连线恢复由浏览器操作确认。

## 复验入口

在开发环境使用隔离配置和数据目录启动 API，连接已启用的模型和平台。在 Chromium 中加载 `extension/` 的构建产物，将扩展后端指向同一 API。在「聊一聊」建立新会话，下列问题可复现三类证据。

1. “在 B 站找三个 Blender 入门教程，逐条打开，给每一条的原链接和适用理由，注明读到的是简介还是字幕。”展开执行过程，应能按每条作品核对实际取得的材料。
2. “先读本地收录中 pallets/flask 的记录，再打开 GitHub 仓库 README 对照，附原链接。”本地阅读应使用同仓库的 item_key，线上阅读应指向相同 owner/repo。
3. 在有多个收藏页的独立测试库运行“列出我收藏里所有 Pallets 项目，按项目名升序列出原链接”，再追问“只用收藏，逐字引用刚才第二条的说明”。核对游标末页、顺序、逐字说明与仅属于稍后再看的反例。

不同日期的搜索排序会变化。验收条件是用户指定的来源和身份、可打开的原链接、与原文一致的材料级别，以及遇到不可读时确切说明。

## 自动化检查

- Python 全量回归 `pytest -q --disable-warnings` 首轮通过 14,398 项、跳过 77 项。第二轮通过 14,402 项、跳过 77 项，1 项失败。后台刷新测试 `test_managed_refresh_leaves_all_durable_eval_claims_to_coordinator` 在等待 20 毫秒后仍检测到未完成的任务。该测试与刷新模块相对开发基线均无改动；随后整个刷新测试文件重跑 194 项全过，该用例再单独连续重跑 3 次均通过。
- Web 的 `node --test tests/js/*.test.mjs` 通过 214 项。
- 扩展构建通过。`cd extension && npm test` 通过 1,912 项，1 项既有失败。该用例检查 README 里旧版本的“原生保存 executor 已 6/6 接入”整句，两份基线 `61a28067` 和 `97d393f7` 都缺少该句。涉及本次修改的聊天发送、断连和恢复用例通过。
- 最终工作树的聊天研究、GitHub 客户端和小红书相关 Python 用例通过 162 项、跳过 14 项。`ruff check src/ tests/` 通过，`mypy src/` 检查 424 个源文件通过。
