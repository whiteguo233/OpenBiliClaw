# PR #150 字幕下载、接续转写与平台补查

2026-12-12 在独立 worktree 内使用临时配置和 SQLite 启动回环 API。关闭调度，使用全新 Chromium 资料目录和本分支构建的扩展。未复制用户的站点登录态。平台与模型发出真实请求。为了能判断是否读错平台，单独的回退测试库预先放入六条**合成历史正文**。没有把这些正文作为平台在线访问成功的样本。

[13 个回合与 83 次工具调用的计数](results/2026-12-12-chat-tracks.json)保留每个回合的结果类型和文件大小。通过 `POST /api/chat/turns` 建立回合，`POST /api/chat/agent/stream` 执行，`GET /api/chat/turns/{turn_id}` 回放。13 个回合的 `final` 均与保存的回复一致。部分模型请求返回 HTTP 429，以下能验证工具、证据处理和回放，完整模型综合仍待复验。

## 字幕和时间码

| 回合与输入 | 聊天结果 | 文件 |
| --- | --- | --- |
| yt · 请下载完整字幕 https://youtu.be/M7lc1UVf-VE | 发布字幕，英文，首批 1,500 字符 | 整轨 466 条 |
| zh · 完整字幕文件 https://www.youtube.com/watch?v=Y-rmzh0PI3c | 发布字幕，简体中文，首批 1,121 字符 | 整轨 60 条 |
| preview · 给我这个视频的字幕 https://www.bilibili.com/video/BV14u41147YH | 字幕服务要求登录，本机 Whisper 识别匿名可播放分集的 00:00–00:50，约 33 秒 | 12 条，标记片段 |
| resume · 同一会话回复“继续转写” | 解码区间 00:50–04:47，约 116 秒 | 120 条，以原视频时间保存，只含续写段 |
| bili · 请给我完整转写，附同一 B 站链接 | 从头解码 00:00–04:47，约 157 秒 | 145 条，标记本机整集转写 |

转写时长以解码结果为准。语音识别有错字，分段与从头识别的断句和条数会有差异。完整字幕轨指取到的那条轨道，发布者可能只在部分时段提供文字。缺少结束时间时不生成 SRT。单轮超出 20,000 条或 512 KiB 的行数据时，只允许导出已展示片段。转写受本机性能、首 128 MiB 媒体、30 分钟解码和 10 分钟用时限制。

用 Playwright 打开现有会话，展开工具过程与字幕。在桌面网页分别保存 yt、zh、resume、bili 的 TXT 和 SRT 共 8 个文件。逐条比较 791 条文字和 SRT 毫秒起止，检查 TXT 原链接。另在 390 px 手机网页和 410 px 扩展弹窗下载 zh 文件，逐字节与桌面下载对照，均相同，页面无横向溢出。

[桌面实测截图](results/2026-12-12-chat-webchat.png) · [移动网页](results/2026-12-12-chat-mobile.png) · [扩展弹窗](results/2026-12-12-chat-ext.png)

## 检索和证据

| 回合 | 输入或场景 | 观察 |
| --- | --- | --- |
| ext | 跨平台深度研究，在知乎、Reddit、X、小红书、抖音、Linux.do、Instagram 搜索「technology」并打开原文，附链接。 | Instagram 话题命中 3 条，打开 2 条，读到 201、1,032 字符的平台片段。知乎、Reddit、X 要求登录，小红书冷却，抖音需人工验证，Linux.do 限制访问。六个平台各补读一份同平台测试正文，均标记 `snapshot`。首次请求小红书、抖音超时并漏查历史，已修复，另用超时用例覆盖。 |
| bare / simple | 跨平台研究，在知乎和 Reddit 搜索 Blender。另测“请在知乎和 Reddit 搜索 Blender” | 不依赖引号或“深度研究”字样。两次都先发出两个在线搜索，再补查两个对应平台的测试正文。 |
| narrow / outside | 只在知乎和 Reddit 搜索「Blender」，跨平台研究。另测“跨平台研究，不要用本地资料，在知乎和 Reddit 搜索 Blender” | 各两次在线搜索，均提示需登录，未调用本地工具。 |
| anime | 微博与 Bangumi 搜索「星际牛仔」 | 各命中 3 条。微博打开两条正文，Bangumi 读到两份作品和分集资料。保留条目属性，不计两份不同平台原文。 |
| monitor | 国内办公，1,000 到 2,000 元，跨平台研究并核对报价与来源 | 29 次调用。读到 B 站作品数据、YouTube 字幕、厂商商品页和评测。该次 Dell 中国页面记录 P2426H 为 1,209 元、S2725QS 为 1,899 元。按省钱或更高分辨率给条件建议。只有后者取得独立评测，未作全面体验排名。知乎需登录，V2EX 直连失败，部分网页也未能打开。这是当次测试记录，价格会变化。 |
| v2ex | 只用 V2EX 和 GitHub 搜索 AI | 在隔离配置中启用 `[sources.v2ex] chat_use_network=true` 和系统网络后，两个平台各命中 3 条，读到两篇主题正文和两份 README。V2EX 仅覆盖最新和热门。未改动使用者配置。 |

已登录会话、验证码通过后的正文、用户真实个人资料未在本次验收范围内。[上一轮原作品验收](2026-12-12-chat-documents.md)含微博长文、具体分集等更多样本。

## 回归命令

开发虚拟环境以 `PYTHONPATH=src` 指向当前 worktree，以下测试集合有重叠。

- `pytest tests/test_chat*.py tests/test_agent*.py tests/test_purchase*.py tests/test_*youtube*.py tests/test_*bilibili*.py tests/test_*dialogue*.py tests/test_network_proxy_isolation.py` 在增加简短检索词处理前通过 1,260 项，跳过一个依赖登录 Cookie 的 B 站集成测试。
- `pytest tests/test_chat*.py tests/test_purchase*.py tests/test_install_contract_docs.py tests/test_installer_script.py tests/test_docker_runtime.py` 最终复测通过 239 项。
- `node --test tests/js/*chat*.test.mjs` 通过 100 项。扩展目录 `npm run build` 成功，`node --test --experimental-strip-types tests/agent-chat.test.ts tests/popup-agent-chat.test.ts tests/chat-layout.test.ts` 通过 40 项。
- `mypy src/`、`ruff check src/ tests/`、`bash -n scripts/install.sh` 和 `git diff --check` 通过。
