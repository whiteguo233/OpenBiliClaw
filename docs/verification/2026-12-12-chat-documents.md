# PR #150 原作品阅读复验

后续[字幕文件、接续与跨平台复测](2026-12-12-chat-tracks.md)补充了完整轨与历史收录。

2026-12-12。延续[第一轮多渠道回归](2026-12-12-chat-channels.md)，在独立 worktree、临时 SQLite 与配置上启动回环 API。关闭调度，海外出口使用 system。全新 Chromium 资料目录加载本分支构建的扩展，未导入用户浏览器的登录态。模型服务部分请求返回 429，保留可由工具证据直接验证的结论。

[10 个真实聊天回合的 60 项工具调用](results/2026-12-12-chat-documents.json)取自持久化记录。每个回合均完成，存储的最后一条 final 事件文字与回复一致。记录跨越修复过程，含调用失败和证据不完整的案例。没有保存站点凭据、签名链接、用户资料或原始响应。并发请求曾遇到对话通道忙，等待队列完成后单独复测。

## 真实请求

| 场景 | 结果与限制 |
| --- | --- |
| [YouTube 中字](https://www.youtube.com/watch?v=Y-rmzh0PI3c)、[英文短链](https://youtu.be/M7lc1UVf-VE) | 直接请求某字幕地址得到空文件。使用已有 yt-dlp 经系统网络读取同一作品的 JSON3。两条字幕解析后分别为 1,121 和 24,404 字符，聊天首批展示 1,121 和 1,500 字符。直连超时，用户网络配置保持不变。其他视频无可读轨时仍会报告缺口。 |
| [B 站 Blender 教程](https://www.bilibili.com/video/BV14u41147YH) | 播放器明确要求登录。普通阅读返回整部播放、点赞、收藏、评论、分集时长和简介。单独请求字幕时本机 FFmpeg 从匿名可播媒体开头 3 MiB 解出约 50 秒，Whisper tiny 返回 290 字符带时间点的识别结果。存在错字。无本地组件时跳过。 |
| [Bangumi 星际牛仔](https://bgm.tv/subject/253) | 取得条目日期、评分、人数、集数与首 25 个正篇分集，含分集名、播出日期和部分剧情介绍。聊天首批 1,500 字符。 |
| 微博「显示器」 | 第一次仅保留搜索字段时前两条均为折叠片段。接入长文读取后核对 4 条展开长文、1 条短帖。购买问题另读到 993 字符原帖。未尝试将帖子中的宣传语当成商品实时价格。 |
| Instagram | Blender 公开话题页返回不可用。technology 返回 3 项。初测第一条标题等于文案被跳过，修复后 3 条说明分别读到 201、1,032、1,056 字符。只证明本批话题内容，不能作为视频逐字稿或全站搜索结果。 |
| 知乎、Reddit、X、小红书、抖音、Linux.do | 前三者提示需登录。小红书没有返回可核验笔记，抖音需人工验证，Linux.do 限制访问。未绕过验证，未做已登录的真实正文验收。另以测试数据检查 Reddit selftext 和删除占位。 |
| 四平台「EVA」 | 微博、Bangumi、B 站、YouTube 各返回三条。该样本存在同名歧义，部分视频仅有概要。证据不足时没有输出跨站共识。 |
| 1,000 至 2,000 元选购显示器 | 搜索微博、B 站与公开网页，核对两款 Dell 中国商品页的标价及规格。当次报价相差 140 元，只给出优先省钱的条件比较。独立评测缺失，模型未完成后续核对。部分网页超时、超过读取上限或无正文。京东返回单个句点，修复后对同一地址复测返回 empty_page。 |

## 界面及复验方法

1. 启动本地后端，扩展目录运行 `npm ci`、`npm run build`，加载扩展根目录。确认已连接。选择启用的来源。
2. 在「聊一聊」发送「给我这个视频的字幕」加上方视频原链接。展开执行过程和「查看已读片段」，核对时间点和来源，保存 TXT。重新打开会话核对片段。没有可用轨时核对原因。转写需要[可选本地组件](../modules/bilibili.md)。
3. 在另一会话输入“深度研究，在微博搜索「显示器」并打开原文”。核对阅读后的正文与检索预览之间的区别。Instagram 改用话题词 technology。

使用持久化工具事件，在隔离的浏览器组件页加载共享渲染器和三端对应的资料栏 CSS。Playwright 分别以 375、1,080、350 像素宽检查 4 条记录、展开两份带时间点的文字，未出现横向越界。用浏览器实际保存字幕和转写文件，核对 TXT 内的原链接、来源与时间点。以下为窄屏回放组件截图。

![字幕片段展开和保存](results/2026-12-12-chat-caption.png)

## 自动回归

```sh
pytest -q --disable-warnings tests/test_chat*.py tests/test_agent*.py tests/test_purchase*.py tests/test_*v2ex*.py tests/test_tiktok*.py tests/test_*inspiration*.py tests/test_config.py tests/test_*youtube*.py tests/test_*bilibili*.py tests/test_*weibo*.py tests/test_*bangumi*.py tests/test_*instagram*.py tests/test_*reddit*.py tests/test_*linuxdo*.py tests/test_network_proxy_isolation.py
pytest -q --disable-warnings -rs tests/test_chat*.py tests/test_agent*.py tests/test_purchase*.py tests/test_install_contract_docs.py tests/test_installer_script.py tests/test_*weibo*.py tests/test_bangumi_client.py tests/test_*youtube*.py tests/test_instagram_tasks.py
ruff check src/ tests/
mypy src/
bash -n scripts/install.sh
node --test tests/js/*.test.mjs
cd extension
npm run build
node --test --experimental-strip-types tests/agent-chat.test.ts tests/popup-agent-chat.test.ts tests/chat-layout.test.ts
```

扩大范围的 Python 回归通过 2,339 项，跳过 1 项需要已登录 B 站 Cookie 的集成测试。新增三项渠道用例及京东占位页处理后，最后一轮相关回归通过 949 项。两轮范围有重叠。Ruff 和 MyPy 通过，类型检查覆盖 433 个源文件。Web 通过 217 项，扩展构建及 40 项测试通过，安装脚本语法检查通过。
