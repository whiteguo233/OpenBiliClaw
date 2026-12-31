# 📖 OpenBiliClaw 文档导航

- [卡片反馈与多进程服务回归（2026-12-31）](testing/2026-12-31-issues-389-395.md) 涵盖 #389 至 #395 的本机验证及 Windows 复核步骤。

- [输入用量与结果校验回放（2026-12-27）](testing/2026-12-27-token-quality.md) 覆盖画像、聊天、搜索、推荐文案和部分失败恢复。

- [动态来源主线合并验证（2026-11-08）](testing/2026-11-08-dynamic-sources-main-merge.md)：后端／App 合并兼容修复、回归与工作区保护。

- [免费 Provider 合并验收（2026-11-07—08）](testing/2026-11-07-unified-providers-merge.md)：main 集成检查、Embedding 现有边界与安装包发布状态。

- [固定免费 Provider 实例验收（2026-11-07）](testing/2026-11-07-fixed-providers.md)：两 LLM 固定实例、独立 BGE-M3、只读保护与原有调用链切换。

Provider 统一验证：[2026-11-06 实例、Embedding 与 Rust 接入](testing/2026-11-06-unified-providers.md)。

- [纯 Jev 完整评估](modules/discovery.md) / [官方能力核实](plans/2026-10-02-jev-full-evaluator-research.md) / [验收记录](plans/2026-10-02-jev-full-evaluator-validation.md) / [早期三端复验](verification/2026-11-06-jev-all-surfaces-real-e2e.md) / [时效修复及当前三端真请求复验](verification/2026-11-07-jev-temporal-joint-evidence.md)：三端可配置并显式测试的文本、受控分类模式；当前代码默认预算下 11 次真请求通过，不隐式回退 LLM，有限样本通过不代表真实中文质量认证。

> 本页面是项目文档的一站式入口。用户看第一区块就够了；第二区块起面向开发者和贡献者。

## 👤 我是用户

- [原生动态来源与异常记录真实验收](testing/2026-11-07-real-native-source-e2e.md) — 全新 Ego 安装、冷启动竞争修复、真实网络故障与原生端到端复验
- [来源持续故障与异常事件流](testing/2026-11-06-source-failure-alerts.md) — 提醒阈值、来源设置、原生异常记录、跨进程历史与恢复验证

- [V2EX 验证与重复采集修复验收](testing/2026-11-06-verification-recovery.md) — 真实 Ego 验证恢复、原生聊天建源与重复列表选择器；哔哩轻小说直连阻断继续单独记录
- [多站 Discovery 阻断修复验收](testing/2026-11-06-remaining-sites-fixes.md) — 上轮 BBC、Planet Python 真实接入与原生网站验证接管记录


- [手机扫码连接](mobile-connection.md) — Web / 插件生成局域网、Tailscale、公网二维码，原生 App 扫码导入后端；[真实环境复测](verification/2026-11-05-mobile-qr-full-e2e.md)。
- [v0.3.239 发布记录](testing/2026-11-16-release-v0.3.239.md) — Windows 安装路径、免费画像完整性与界面收紧；含运行时重签与商店回执。
- [v0.3.237 发布记录](testing/2026-11-10-release-v0.3.237.md) — 首启免密、安装包验收与浏览器商店回执。
- [v0.3.235 发布记录](testing/2026-11-08-release-v0.3.235.md) — 固定免费 Provider、网站／RSS 来源与发布验证；安装包和商店状态以记录为准。
- [v0.3.232 发布记录](testing/2026-10-26-release-v0.3.232.md) — 抖音发现与后台静音、首屏体验、搜索灵感修复；仓库产物和浏览器商店状态分别记录。
- [技术合作伙伴](partners.md) — 硅基流动（SiliconFlow）为项目提供免费模型额度，「Powered by SiliconFlow」同时出现在 GitHub 项目首页、文档站与 README
- [项目主页](index.html) — GitHub Pages 首页，桌面安装包 / 一句话安装、插件下载和产品卖点概览
- [Instagram main 集成交付](testing/2026-10-06-instagram-delivery.md) — README / 首页、最新主线整合、测试与保留的真实验收限制
- [DSH 客户端插件](https://github.com/whiteguo233/dsh-openbiliclaw) — 把 OpenBiliClaw 装进 DeepSeek Harness：DSH 界面常驻第四栏（推荐 / 内容库 / 对话 / 画像 / 设置）+ 22 个 Agent Bridge 工具，Agent 也能读推荐、答探测、闭环学习
- [Flutter 移动客户端](https://github.com/whiteguo233/OpenBiliClaw-mobile) — 独立仓库的原生 App（Android / iOS / Web / 桌面），[Latest Release](https://github.com/whiteguo233/OpenBiliClaw-mobile/releases/latest) 提供 Android 签名 APK 与 iOS 自签名 IPA，连接同一本地后端
- [常见问题 FAQ](faq.md) — macOS 安全阻挡、插件连不上后端、embedding 配置、跨机器迁移、手机访问等高频问题
- [GitHub Releases](https://github.com/whiteguo233/OpenBiliClaw/releases/latest) — Latest Release 的 `openbiliclaw-v*` 聚合页，下载浏览器插件 zip / Safari dmg 和桌面安装包；维护者通道仍保留 `extension-v*` / `desktop-v*` / `backend-v*`
- [Gitee 源码镜像](https://gitee.com/whiteguo233/openbiliclaw/tree/main) — 国内源码入口。最新安装包见 [GitHub Release](https://github.com/whiteguo233/OpenBiliClaw/releases/latest)；[123 云盘](https://4001474255.share.123pan.cn/123pan/IxbZMh-90KO3)目前保留 v0.3.213 历史文件，最新版国内安装包镜像待更新
- [隐私权政策](privacy.md) — 插件数据收集披露、本地优先数据流与明文迁移包说明
- [变更日志](changelog.md) — 各版本交付记录
- [Docker 部署指南](docker-deployment.md) — 手动 Docker / docker compose 部署步骤
- [Safari Web Extension 构建](safari-extension-build.md) — macOS 上 `build:safari` / `package:safari`、`safari-web-extension-converter` 转 Xcode 工程、Developer ID 签名 + notarization、`extension-v*` 发版链与限制矩阵
- [可选 HTTPS 部署](https-deployment.md) — 公网域名 Caddy 自动证书，以及可信 LAN 的 TLS profile / 本地 CA 流程
- [应用内 Tailnet](modules/tailnet.md) — 电脑端内嵌 tsnet helper，与 `OpenBiliClaw-mobile` Android / iOS 原生 App 组成私网远程链路；不覆盖其 Web / 桌面 Flutter 构建，无需系统 Tailscale
- [OpenClaw 接入最短指南](openclaw-quickstart.md) — 把 OpenBiliClaw 接进 OpenClaw / AI 编码助手
- [Agent Bridge 能力契约](agent-integration.md) — `agent-bridge/v2` 能力协商、宿主别名与新功能同步清单

## 🛠️ 我是开发者 / 贡献者

- [「聊一聊」多平台内容研究规格](plans/2026-12-03-chat-content-research-spec.md) — 本地资料、按平台检索、原文复核与验收任务。[15 个来源与三端的真实请求记录](verification/2026-12-03-chat-content-research.md)。

- [#332 原模型完整链路复测](verification/2026-10-26-issue-332-full-pipeline.md) — 正式 producer 真实取回并评估 42 条、准入 6 条，实际 HTTP / DOM 热榜 2 张 + 搜索 2 张；保留画像过滤，修复跨客户端热词轮换。
- [#332 抖音多热词流式发现与失败退避验收](verification/2026-10-25-douyin-discovery-resilience.md) — 真实双词热榜 12 条、普通搜索 6 条、跨进程冷却、静音与官方资料边界；与原模型正向卡证据分开记录。
- [项目规格说明书 (SPEC)](spec.md) — 完整的项目设计与规划
- [架构设计](architecture.md) — 系统架构与模块关系
- [多语言（i18n）](modules/i18n.md) — 简体 / 繁體 / English 的 locale 契约、UI 目录、模型输出语言与新增语言清单
- [推荐导演三模式设计](plans/2026-09-26-director-jev-modes.md) / [实施进度](plans/2026-09-26-director-implementation-progress.md) / [Jev 官方研究](plans/2026-09-26-jev-provider-research.md) / [基础规格](plans/2026-08-31-recommendation-director-spec.md) — [独立决策 Provider](modules/decision.md)与[三策略运行时](modules/director.md)已接线，包含 Agent 草稿 / 局部修补、独立过滤、原子屏提交与实际曝光反馈；默认关闭，质量待实测
- [架构总览图](architecture-overview.md) / [English](architecture-overview.en.md) — 从 README 拆出的 ASCII 架构总览：runtime 并发闸门、Agent 编排层、多源适配与发现/推荐/保存链路
- [记忆系统设计](memory-design.md) — 多层网状记忆架构详解
- [v0.1 开发任务清单](v0.1-todolist.md) — 当前版本的开发主线
- [技术债清单](technical-debt.md) — 已确认技术债、风险解析、建议治理方向和待确认 TODO 线索
- [新平台来源接入指南](platform-source-integration.md) / [来源契约模板](platform-source-contract.example.toml) / [验收报告模板](platform-source-acceptance.example.md) / [本次 YouTube/知乎 native-save 验收账本](platform-source-acceptance.native-save-confirmation.md) / [历史失败教训索引](platform-source-history-lessons.md) — 从既有多平台首版与后续修复提炼的契约式接入流程，含 capability-aware audit、任务/增量状态机、双浏览器构建与真实 E2E 完成门禁
- [Bangumi 来源文档](modules/bangumi.md) / [接入 Spec](plans/2026-07-17-bangumi-source-spec.md) / [实施计划](plans/2026-07-17-bangumi-source-plan.md) — 官方只读 API、公开收藏初始化、统一 discover、三端体验与验收边界
- [GitHub 来源文档](modules/github.md) / [冻结契约](platform-source-contract.github.toml) / [验收记录](platform-source-acceptance.github.md) — 官方只读 REST API、公开 repository discovery、starred repositories 初始化与三端文字卡
- [Linux.do 来源文档](modules/linuxdo.md) — 扩展同源只读 GET、五路 discovery、三类个人 bootstrap、布尔登录态与隐私边界
- [Instagram 来源文档](modules/instagram.md) / [验收台账](platform-source-acceptance.instagram.md) — 可选登录发现、init-only 点赞 / 收藏 / 关注、手动恢复与封面安全边界；最新真实结果和未完成的账号/许可门禁分开记录
- [知乎来源文档](modules/zhihu.md) — 浏览器任务、布尔登录态、全局 `知乎收藏` 开关与新文档零点击确认边界
- [动态网站与兼容 Web 来源文档](modules/web.md) / [浏览器流程](modules/browser-workflows.md) — 独立来源份额、同站多版本 workflow、HTTP Feed / 原生 Ego Lite、人工登录接管、普通候选评估与三端管理；旧 recipe 与 Playwright 流程保留兼容
- [12 站真实 Discovery 验收](testing/2026-11-06-multisite-real-e2e.md) — 原生 App 聊天建源、RSS／Atom／JSON Feed、多轮采集、真实评估；Ego 安装文案、后台资源与卡片字段修复，以及未通过站点的边界
- [动态网站来源验收](platform-source-acceptance.dynamic-web.md) / [Ego Lite 本轮验收](testing/2026-10-22-ego-lite-discovery-e2e.md) — macOS 真实聊天建源、定时采集与 9 条入池，托管首次设置和按需启动；[部署自动准备](testing/2026-10-23-ego-deployment-preparation.md)与其他环境边界单列
- [Ego 自动部署与真实聊天复验](testing/2026-10-23-ego-live-deployment-e2e.md) — 官方联网下载、首次设置失败恢复、真实聊天审批、10 条发现 / 8 条入池及自然去重；Feed、设置与安装边界分列
- [Ego 安装恢复与采集上限修复](testing/2026-10-23-ego-reliability-fixes.md) — 同次安装有界恢复、聊天原话预算及 RSS / Ego 真实复验
- [Ego 真实页面建源复验](testing/2026-10-23-ego-real-ui-e2e.md) — 聊天输入、审批、正式 Discovery、模型入池与比例管理；列表刷新保护修复，原生连接瞬态失败及自动恢复如实记录
- [手机来源返回与聊天建源真实验收](testing/2026-10-24-mobile-source-live-e2e.md) — Ego 手机页面真实接管、试采、聊天审批和推荐展示；独立列明 Flutter 原生端与完整周期未验收
- [NGA Ego 聊天建源验收](testing/2026-10-23-nga-ego-e2e.md) — 访客自动跳转、列表结构观察及真实聊天建源；明确区分技术试采成功与语义筛选达标
- [动态网站完整服务复验](testing/2026-10-03-dynamic-source-live-e2e.md) — 真实聊天审批、连续定时发现、模型评估、重启与停用，以及桌面/移动/插件来源归属
- [动态网站来源契约](platform-source-contract.dynamic-web.toml) — 独立实例、逐 workflow 登录前置、只读能力及可执行排除项；注册审计不替代真实验收
- [网页工具与聊天笔记验收](testing/2026-09-26-chat-web-memory.md) — 搜索、公开链接阅读、笔记更正/审批删除与三端真实请求
- [聊天真实请求复验（9月28日）](testing/2026-09-28-chat-real-request-recheck.md) — 19 次真实模型请求、三端 UI、延迟样本与仍存在的限制
- [聊天完整复查（9月30日）](testing/2026-09-30-chat-comprehensive-e2e.md) — 最新 main 合并验收、三端草稿修复、审批冲突/任务恢复、真实限流与功能流程优化优先级
- [聊天三端逐项复验（9月30日）](testing/2026-09-30-chat-three-surfaces-e2e.md) — 插件/Web/移动端真实操作矩阵、4 项修复、限流与外网失败边界
- [聊天最新链路真实请求复验](testing/2026-10-02-chat-live-recheck.md) — 最新 main 整合、插件逐字与卡片布局修复、旧路径并发幂等
- [假设与疑惑 Luna 实测](testing/2026-10-01-chat-cards-codex-luna.md) — 三端卡片、真实 CLI 回复、疑惑数据库结算与提示遮挡修复
- [聊天风格模板验收](testing/2026-09-26-chat-personas.md) — 六种会话风格、三端真实请求与跨设备保存、移动布局和验证边界
- [手动端到端联调](manual-e2e.md) — CLI、插件与 SQLite 的真实联调步骤
- [Agent 机器契约 (短)](agent-install.md) — 给 AI 智能体读取的短部署契约,配合 README 的短粘贴语句
- [Agent 部署详细说明](agent-deployment.md) — 给人看的详细版本 + 所有 JSON 事件/错误码/排查表
- [后端自动更新 SPEC](specs/auto-update.md) — 后端源码自动应用、默认关闭的更新开关、git 安全边界与插件商店原生更新边界
- [Chrome Web Store 商店页文案](chrome-webstore-listing.md) — 可直接复制到商店后台的项目入口、安装使用说明和隐私引导
- [主页 SEO 维护指南](seo.md) — Search Console / Bing 提交清单、sitemap / OG / JSON-LD 长期维护要点

## 可视化架构图

- [Soul 模块架构与流程图](diagrams/soul-architecture.html) — Soul 真实写回口、pipeline 输入边界、完整 rebuild 与局部写回路径
- [Soul 更新变化流程图](diagrams/soul-update-flow.html) — 事件来源矩阵、分层路由、典型场景和专属名词注释
- [Recommendation 模块架构与流程图](diagrams/recommendation-architecture.html) — 候选池 readiness、serve 热路径、PoolCurator、MMR 和反馈回流
- [Web HTML 模块架构与流程图](diagrams/web-architecture.html) — `/web` 桌面端、`/m` 移动端、REST hydration、runtime-stream、配置页迁移和用户动作边界
- [Discovery 模块架构图](diagrams/discovery-architecture.html) — 多源发现、刷新调度、评估优化和模块协议边界

## 模块文档

| 模块 | 文档 | 对应代码 | 状态 |
|------|------|----------|------|
| 后端 API | [modules/api.md](modules/api.md) | `src/openbiliclaw/api/` | ✅ durable 对话 + 配置后台应用 + 本机-only 迁移四 API；GitHub 配置 / 状态 / init / repository 推荐 DTO 已记录 |
| LLM 多模型支持 | [modules/llm.md](modules/llm.md) | `src/openbiliclaw/llm/` | ✅ 统一结构化 JSON 容错 + Ollama embedding 空凭据静默；十四来源 planner 与 GitHub repository 查询约束已记录 |
| B 站接入层 | [modules/bilibili.md](modules/bilibili.md) | `src/openbiliclaw/bilibili/` | ✅ M3 完成 |
| 多源适配层 | [modules/discovery.md](modules/discovery.md#多源适配层) | `src/openbiliclaw/sources/` | ✅ 既有多源 discovery；GitHub repository 与 Instagram（正式可用、默认关闭），验收见专用 ledger |
| 动态网站 / Web 接入 | [modules/web.md](modules/web.md) | `sources/custom_sources.py` + `workflow_store.py` + `workflow_service.py` + `workflow_executors.py` + `runtime/custom_workflow_producer.py`；旧 `web_*` recipe 保留 | 独立 `source_id` 份额、多版本 workflow、HTTP Feed / 原生 Ego、人工登录接管与三端管理；macOS 部署自动准备，真实验收见专用 ledger |
| 浏览器发现工作流 | [modules/browser-workflows.md](modules/browser-workflows.md) | `sources/browser_workflow.py` + `ego_executor.py` + `ego_setup.py` | 声明式计划、原生 Ego 网页、HTTP Feed、macOS 托管准备与按需启动；旧 Playwright 流程兼容保留 |
| Bangumi 接入 | [modules/bangumi.md](modules/bangumi.md) | `src/openbiliclaw/sources/bangumi*.py` + `runtime/bangumi_producer.py` | ✅ 官方匿名只读 API + 公开收藏 init + search/ranked/latest discovery |
| GitHub 接入 | [modules/github.md](modules/github.md) | `src/openbiliclaw/sources/github*.py` + `runtime/github_producer.py` | 🧪 官方匿名/可选 PAT API + public starred init + repository search/ranked/latest 已接线；真实门禁以 [acceptance ledger](platform-source-acceptance.github.md) 为准 |
| Linux.do 接入 | [modules/linuxdo.md](modules/linuxdo.md) | `src/openbiliclaw/sources/linuxdo_tasks.py` + `runtime/linuxdo_producer.py` + `extension/src/**/linuxdo*` | ✅ 只读实现、fixture、双浏览器构建与真实已登录 Chrome E2E 已完成 |
| V2EX 接入 | [modules/v2ex.md](modules/v2ex.md) | `src/openbiliclaw/sources/v2ex*.py` + `runtime/v2ex_producer.py` + 扩展任务桥 | ✅ 匿名 API/Feed + 可选 PAT + 四个只读 bootstrap scope + Topic 回复聚合 |
| 微博接入 | [modules/weibo.md](modules/weibo.md) | `src/openbiliclaw/sources/weibo*.py` + `runtime/weibo_producer.py` + `extension/src/**/weibo*` | ✅ 匿名公开 search/hot/creator discovery + 登录态 init-only 收藏 / 关注 / mentions 任务桥；后端不接收 Cookie |
| Instagram 接入 | [modules/instagram.md](modules/instagram.md) | `src/openbiliclaw/sources/instagram*.py` + `runtime/instagram_producer.py` + `extension/src/**/instagram*` | 🧪 可选登录 topic/creator + 登录态 init-only liked/saved/following；默认关闭，生产需另行确认 Meta 授权 |
| 平台来源接入契约 | [modules/source-auth.md](modules/source-auth.md) | `src/openbiliclaw/api/source_auth/` | ✅ 十五来源族契约正交化 + `verify_method` 证据强度 + 一键验证；Instagram 为逐能力 readiness，GitHub 为匿名可用、可选 PAT，移动端凭据管理仍为有意排除 |
| YouTube 接入 | [modules/youtube.md](modules/youtube.md) | `src/openbiliclaw/youtube/` + `src/openbiliclaw/sources/yt_tasks.py` | ✅ init / fetch smoke / Google Takeout 导入 |
| TikTok 接入（正式可用） | [modules/tiktok.md](modules/tiktok.md) | `src/openbiliclaw/sources/tiktok.py` + `sources/tiktok_web.py` + `sources/tiktok_sign.py` + `src/openbiliclaw/discovery/strategies/tiktok.py` + `runtime/tiktok_producer.py` | ✅ Web API 访客身份（签名 + curl_cffi）feed / hashtag / creator discovery，yt-dlp 兜底（issue #88）；可选登录 Cookie（扩展同步）解锁关键词搜索 |
| 知乎接入 | [modules/zhihu.md](modules/zhihu.md) | `src/openbiliclaw/sources/zhihu_tasks.py` + `runtime/zhihu_producer.py` + `extension/src/**/zhihu*` | ✅ 登录态任务桥、五路 discovery、账号信号与原生保存确认 |
| 记忆系统 | [modules/memory.md](modules/memory.md) | `src/openbiliclaw/memory/` | ✅ 完成 |
| 灵魂引擎 | [modules/soul.md](modules/soul.md) | `src/openbiliclaw/soul/` | ✅ 完成 |
| 聊天 Agent Loop | [modules/agent.md](modules/agent.md) | `src/openbiliclaw/agent/` | 🧪 M1–M7 后端完成（工具注册表 / 原生 FC / 多跳 loop / SSE 真流式 / v1 工具集 / skill / 会话 / 任务中心 / 审批门）；M8/M9 三端前端已交付 |
| 桌面 Web | [modules/desktop-web.md](modules/desktop-web.md) | `src/openbiliclaw/web/desktop/` | 🧪 M8 聊一聊 agent loop 前端：流式过程折叠展示、会话侧栏、skill 切换、审批卡、任务中心 |
| 内容发现引擎 | [modules/discovery.md](modules/discovery.md) | `src/openbiliclaw/discovery/` | ✅ v0.3.x 多源 + 统一待评估池 + 跨源跨轮 topic 配额 |
| 独立决策 Provider | [modules/decision.md](modules/decision.md) | `src/openbiliclaw/decision/` | ✅ Jev typed 判断、独立配置、并发／熔断治理；默认关闭，供导演与独立过滤调用 |
| 推荐引擎 | [modules/recommendation.md](modules/recommendation.md) | `src/openbiliclaw/recommendation/` | ✅ v0.3.x 双轴 fatigue + per-group 候选窗口 + reshuffle 0.6s |
| 推荐导演 | [modules/director.md](modules/director.md) | `src/openbiliclaw/recommendation/director/` | ✅ 默认关闭：三策略、滚动草稿、局部修补、原子屏提交与实际反馈；效果待实测 |
| 存储层 | [modules/storage.md](modules/storage.md) | `src/openbiliclaw/storage/` | ✅ SQLite schema + discovery candidates / pool readiness + 去除 API auth 的 `.obcbackup` 快照、暂存 / 取消、重启应用与回滚 |
| 原生保存同步 | [modules/saved-sync.md](modules/saved-sync.md) | `src/openbiliclaw/saved_sync/` | ✅ canonical API + runtime + B 站 direct adapter + 六平台 extension adapter/executor + 三端后端状态驱动保存界面；GitHub repository 与微博保持 typed identity 的 local-only 保存 |
| 灵魂管线架构 | [modules/soul-pipeline-architecture.md](modules/soul-pipeline-architecture.md) | `src/openbiliclaw/soul/` | ✅ 完成 |
| 浏览器插件 | [modules/extension.md](modules/extension.md) | `extension/` | ✅ 支持既有来源任务桥与跨平台行为采集；GitHub 只新增 setup/status/config/repository 卡片 UI，明确不新增 host permission、content script、Cookie、任务或 native-save |
| 蓝鱼实验室 | [modules/fish.md](modules/fish.md) | `src/openbiliclaw/fish/` | 🧪 独立小号的评论区回复 + @：同时是 B 站发现面上的一条只读路线（评论 BV 号进评估、计划交给动作层执行）；复用主链路推荐池、反馈与画像隔离，默认关闭、默认只预览、账号隔离与配额硬闸 |
| CLI 命令参考 | [modules/cli.md](modules/cli.md) | `src/openbiliclaw/cli.py` | 🧪 已记录 GitHub `fetch-github`、三条 discover smoke 与正式 `discover --source github`；验收状态见 ledger |
| 配置参考 | [modules/config.md](modules/config.md) | `config.example.toml` | ✅ 持续更新（含 `[sources.github]`、固定 PAT 环境变量、三分支预算、节流、bootstrap 上限与来源占比） |
| 局域网密码门禁 | [modules/api-auth.md](modules/api-auth.md) | `src/openbiliclaw/auth_core.py` + `src/openbiliclaw/api/auth.py` | ✅ 可选 `[api.auth]` 密码门禁 + `/api/auth/*` + `set-password` |
| 应用内 Tailnet | [modules/tailnet.md](modules/tailnet.md) | `runtime/tailnet_supervisor.py` + `cmd/openbiliclaw-tailnet/` | ✅ 默认关闭的 Android / iOS tsnet 私网入口；桌面包内置，源码可构建，Docker 首版不内置；macOS helper 需 12+，不改变主应用 10.15+ 目标 |
| 公网 HTTPS 网关 | [HTTPS 部署](https-deployment.md) | `docker-compose.https.yml` | ✅ 默认关闭的 Caddy 自动证书 + shared-loopback upstream + REST/WebSocket |
| TLS 反向代理 | [modules/tls-proxy.md](modules/tls-proxy.md) | `src/openbiliclaw/tls_proxy.py` | ✅ 默认关闭的 LAN/self-managed HTTPS + 精确 Origin/Host + WebSocket + SAN 检测 |
| 集成适配层 | [modules/integrations.md](modules/integrations.md) · [agent-integration.md](agent-integration.md) | `src/openbiliclaw/integrations/` | ✅ Agent Bridge v2；OpenClaw 兼容，Hermes / WorkBuddy 共用能力清单 |
| 运行时服务 | [modules/runtime.md](modules/runtime.md) | `src/openbiliclaw/runtime/` | ✅ refresh / candidate pipeline / presence gate / autostart / Ollama preflight / degraded boot / runtime-stream / 扩展 E2E 控制事件 / backend tag auto-update |
| 原生保存授权 E2E | [native-save-e2e.md](native-save-e2e.md) | 手动验证 runbook | ⚠️ 仅在明确授权命名 BV 号 / 测试账号后执行平台写入 |
| 六平台原生保存安全 E2E | [testing/six-platform-native-save-e2e.md](testing/six-platform-native-save-e2e.md) | 精确授权、安全结果与手动验证矩阵 | ⚠️ 默认只做 local-only；六平台真实写入必须逐项获得当前授权 |
| 引导初始化 | [modules/init.md](modules/init.md) | `src/openbiliclaw/cli.py`（`run_guided_init`）+ `runtime/init_coordinator.py` + `runtime/init_prereqs.py` | ✅ v0.3.102 共享流水线 + `InitCoordinator` 状态机 + `/api/init*` + 写者门控 + 插件推荐 tab CTA |

## 开发指南

- [贡献指南](contributing.md) — 环境搭建、代码规范、文档更新要求
- [AGENTS.md](../AGENTS.md) — AI 代理开发规则（含文档更新强制要求）


### TikTok 来源验收补全（2026-10-04）

TikTok 已随 v0.3.229 发布，v0.3.231 起正式可用、默认关闭。公开发现与登录后搜索已有实测；非空账号画像、周期增量及 Firefox 登录态仍在验证，站内收藏暂缓。各能力的契约与最新证据分别见 [契约](platform-source-contract.tiktok.toml) 和 [验收记录](platform-source-acceptance.tiktok.md)。

- [桌面打包与 macOS 签名公证](modules/packaging.md) — 本机凭据、CI Secrets、正式与实验安装包及验收。

- [v0.3.231 发布与商店审核记录](testing/2026-10-22-release-v0.3.231.md) — Instagram / TikTok 转正式来源、大肥鱼通知人设化、各渠道回执。
- [v0.3.230 发布与商店审核记录](testing/2026-10-21-release-0.3.230.md) — 空候选池恢复、蓝鱼实验室、多语言、默认来源站点权限及各渠道回执。
- [v0.3.229 发布与商店审核记录](testing/2026-10-16-release-0.3.229.md) — TikTok 新来源、远程访问安全收紧、B 站登录失效横幅死锁修复与各渠道回执。
- [v0.3.228 发布与商店审核记录](testing/2026-10-13-release-0.3.228.md) — 画像门控降本、安装包信任修复与各渠道回执。
- [v0.3.227 发布与商店审核记录](testing/2026-10-06-release-0.3.227.md) — macOS 签名公证、Instagram 实验性来源与各渠道回执。

- [2026-11-08 动态来源真实环境复验](testing/2026-11-08-real-dynamic-sources-e2e.md)：Ego 后台、原生 App／PC 聊天、RSS、异常提醒及真实评估。


- [Sponsored 全项目 SDK](plans/2026-10-27-sponsored-all-tasks.md) · [验收](testing/2026-10-27-sponsored-all-tasks.md)
- [免费模型断线、互备与持久恢复验收](testing/2026-11-05-sponsored-resilience.md)
- [免费方案全面复测：四种配置、四端与真进程恢复](testing/2026-11-05-sponsored-comprehensive.md) — 56项基础业务通过，保留长文本、认知证据和本地高负载探测限制。
- [已申请模型经 Rust SDK 的实测](testing/2026-10-28-sponsored-granted-models.md) — Qwen3-8B / Qwen3.5-4B、BGE-M3 的真实签名 release 调用、延迟、失败及质量限制。
- [评测模块](modules/evaluation.md)


- [免费双模型用户流程与发行边界](plans/2026-11-04-sponsored-user-flow.md)
- [免费模型真实调用与四端验收](testing/2026-11-04-sponsored-user-flow.md)
- [免费凭据轮换通知与云端/本地向量切换](testing/2026-11-05-sponsored-renewal.md)

- [免费中继部署与抓包边界](sponsored-relay.md)
- [2026-11-06 中继与主应用验收](testing/2026-11-06-relay-delivery.md)
