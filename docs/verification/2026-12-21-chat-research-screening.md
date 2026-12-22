# 聊一聊：深度研究的互动筛选与推广线索（#282）

直接在原来的「聊一聊」发一句话，不用切换入口。例如：

> 深度研究：仅在 B 站搜索「手冲咖啡」，显示互动量，播放至少 1 万、收藏至少 100，按收藏排序，并标注疑似软广。

也支持「排除疑似软广」或「只看疑似推广」。这些都是**本轮实际拿到的候选**，不是全站排行榜。数字取自对应平台检索数据或本轮读到的作品详情；按平台分组，组内排序，没返回的字段不补零。比如 B 站弹幕不按评论算，V2EX 回复不会标成点赞，Reddit 净分不会标成赞同数。缺字段的候选不参与该字段的门槛筛选；普通排序时放在有数值的条目之后。

推广分三种：作者直接披露、疑似推广（如明确的折扣码、返佣或赠样文字）、证据不足。有线索的结果保留原始链接及简短出处。热度、自称「自费」、评论区言论、转述、教程举例都不能单独证明是否商单；「证据不足」不等于真实分享。仅搜索片段不会被当成作者明确披露。已识别线索不等于鉴定作者动机，平台未开放指标也不会另找渠道补取。

代码复用已有来源限制、队列、冷却及阅读预算。已有足够证据后由程序生成筛选列表，避免模型改写计数或推广结论。仅看或排除推广内容时，最终研究来源卡片也遵守本轮筛选；已执行过的读取仍在审计过程里。

## 验收范围

- 单测与回归：原生字段、真实零、未知/近似数据、平台内排序、叠加门槛、来源域名限制、正负向披露、引语和广告规则误判；不会把高播放当成广告。
- 桌面 Web 和移动 Web Chromium 回归连实际 FastAPI SSE 和隔离的 SQLite；模型和平台样本受控。验证发送、隐藏被筛掉的候选、原页链接、重载回放。
- White 匿名真实上游验证：B 站原词 Python 取到 3 条、其中 2 条拿到作品详情的投币和评论；V2EX 原词 AI 取到 3 条、能区分已观察的回复 0 与未知，报告标明只查最新和热门。不是对所有平台或隐性商单召回率的验收。
- 另跑了两条无拦截的真实浏览器链路（Chromium → FastAPI SSE → 匿名上游 → 隔离 SQLite）：桌面 B 站「手冲咖啡」显示三条，验证详情投币和搜索零值；移动 V2EX 指定帖子显示真实回复数。两次刷新均回放，均无需模型调用。
- 免费模型：White 独立的签名硅基流动组件探测报 `UNAVAILABLE`，没有模型回复，也没有付费回退。定向筛选这些路径不需要模型生成数值或结论。

## 扩展真实浏览器回归

再次用 White 上的 Chromium 启动新浏览器配置，连接候选代码的实际 FastAPI/SSE 和一次性 SQLite。外部站点通过项目原生匿名读取器访问，未修改平台账户、未替换 HTTP 响应。聊天筛选可直接汇总结构化结果；另有两条使用签名免费组件做真实模型回复或工具规划。

| 场景 | 观察结果 |
| --- | --- |
| B 站原词、排序、组合下限和空结果 | 「手冲咖啡」按播放排序 3 → 3；播放/收藏两个门槛 3 → 3，极高门槛 3 → 0。另一次模型规划取到 5 条，显示原作者链接、作品详情投币和原生 0 值。 |
| V2EX 搜索、精确链接和混合 | 「AI」3 → 3，注明仅查最新和热门；已取得的回复 0 如实显示；B 站与 V2EX 同轮分组，未把回复与播放混排。 |
| 有证据与反例 | [句首赞助](https://www.bilibili.com/video/BV1D94y1A7yt) 与 [括号内赞助](https://www.bilibili.com/video/BV1tN4y1g7v5) 都显示明确披露；[作者优惠码](https://www.v2ex.com/t/1235768) 只标疑似；[自费声明](https://www.bilibili.com/video/BV1aMbNzWEcb) 不误标为商单。排除已披露样本后 1 → 0。 |
| 范围和刷新 | 「只用以下链接：B 站 A。不要打开以下链接：V2EX B。」只读 A，B 零请求。「不要联网」场景零内容平台请求，模型仅回答无法核实。所有刷新零重复 SSE 或研究平台请求。 |
| 外部限制 | 仅用「只允许打开」的自然句式不会强制排定该 URL，搭配禁止另一链接时离线测试规划器不会自动打开任一；规范「只用以下链接」可稳定执行，无范围扩张。匿名 GitHub README API 两次 403，展示到达请求限额，无值或标签。 |
| 真实免费模型 | 最后一次移动端请求使用实际 Qwen3-8B 原生工具调用，4,981 输入 / 37 输出 token，一次模型规划、一次 B 站检索工具和实际作品读取，5 条有出处结果。桌面无网页访问请求用同一模型返回「无法核实互动量」，4,455 输入 / 5 输出 token，零内容平台请求。未使用付费回退。 |

去掉测试脚本初始调试，包含修复前后的 24 条记录，共 51 次任务相关公开 HTTP（49 次 200、2 次 GitHub 403；不含页面无关的 Star 徽章获取，不含模型签名组件自身 IPC）。其中一次回合的真实模型返回无工具时测试日志包装器误把 `None` 当列表，重跑后通过；不是产品故障。括号内自披露是首轮发现、已修复并复测的产品漏判，另补引语跨句、否定和转述回归。不代表其他未连接的平台或所有隐性赞助均可识别。

## 后续修复

- 「大家的点赞、投币赞助」不等于商业合作；另起一句的真实商业披露仍保留。否定、引语和转述规则不变。
- 支持整数上、下限、等于及区间；矛盾或不能识别的条件不会放行结果。明确 0 与未知保持区分。
- 同时要求内容比较和互动筛选，先走原文、引用校验，再补上确定性的结果表。未取得足够原文时明确说不能核验比较。
- 同一会话明确要求重排上一轮、不另指定来源时，使用最近已完成回合内持久化的类型化数据。保留旧条件和来源证据，不调用模型或网络；上一轮无快照明确提示，不从别的会话或更早的旧结果借用。

### Evidence and V2EX relevance follow-up

A metric request with a blanket network ban now returns a deterministic unknown
before passing prior messages to the model. Explicit same-conversation typed
re-sorting remains available; raw conversation text is not accepted as evidence.
Named local collection routing and an explicit ban on supplemental searches
are distinct from a blanket network ban.

The bounded V2EX recent/hot fallback distinguishes title matches from body-only
keyword matches in Chat screening. It places weaker matches after stronger
matches, labels possible virtual/game framing, and excludes recognized
conflicting virtual contexts when the request explicitly asks for reality or
excludes games. Exact links do not go through this filter. These are bounded
context signals, not semantic search or a complete classification of topics.
No new upstream or model call was added.

### Bilingual bounds and sort follow-up

Strict integer synonyms (for example 少于 / fewer than) use an exclusive bound.
A pair of explicit OR clauses is evaluated as two alternatives, requiring real
evidence for at least one branch. Complex OR expressions or partially parsed
thresholds do not display misleading rows. AND, intervals, known zero and
missing-data handling remain deterministic. English sort suffixes now retain
direction, with stable ties and unknown metrics last within a reliability band.
Any typed OR predicate survives explicit same-conversation offline re-sorting.

### Mobile ordinary-chat cancellation

Mobile Web exposes **停止回复** once the durable ordinary chat turn exists.
The native client submits the same cancellation request instead of merely
dropping the local wait. Cancellation checks the existing channel and
conversation binding and atomically settles only a pending ordinary chat
turn. The active execution is interrupted and terminal rows are not restarted.
Confirmed Agent events are retained; unverified token deltas are not a reply.
Disconnecting/reloading is not cancellation. This separately leaves the
durable task-center cancellation contract unchanged.
An already-started provider request or approved external operation cannot
be promised to be recalled or refunded.
