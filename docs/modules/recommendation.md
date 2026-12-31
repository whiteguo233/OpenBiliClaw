# 推荐引擎

## 推荐批次的平台分散（待发布）

目标是减少一批卡片里的平台集中和连排，同时限制为此付出的相关度损失。经典推荐在普通排序或 [MMR](https://www.cs.cmu.edu/afs/cs/Web/People/jgc/publication/MMR_DiversityBased_Reranking_SIGIR_1998.pdf) 完成选片、补位与主题交错后，才按实际入选结果计算平台数。参考[带多样性约束的推荐优化](https://ijcai.org/proceedings/2015/248)，这里采用保守的局部交换。平台由 `source_platform` 决定，与发现策略 `source_strategy` 和补池份额分开。

1. 设软上限 `C = ceil(limit × batch_platform_cap / 10)`。只从超额平台换出，向尚有余量的平台换入。每次交换将各平台超额之和 `Σ max(0, count − C)` 减一。优先尝试综合分损失小的交换，固定首卡和批次大小，保留原始打分和用户记录。若没有合格的替代项，允许超额。
2. 仅交换同一候选层级的卡片。原始相关度最多损失 0.05，含加成的排序分最多损失 `0.05 × 相关度权重`（普通分为 0.05，默认 Curator 为 0.015）。这个容差沿用 #385 的实验假设，仍需用反馈校准。保留轻量入口，不扩大主题、风格和新兴趣保护的超限。若有向量，替换不能丢掉原卡的向量信息，也不能提高对其余卡片的最大正余弦相似度。
3. 同层近分卡片可前移，前提是同平台相邻数严格下降，移动处没有新增相同大主题相邻。最终同平台相邻数或相邻卡片最高正余弦相似度高于原批次时，返回原批次。算法只搜索局部可行解，不保证达成全部配额。

用 `python -m pytest -q tests/test_platform_spread.py` 回放合成样例。四个平台各有十张近分同风格卡片，设上限为 3 时，普通和 MMR 均选出 3、3、3、1 张。若两平台原始相关度分别为 0.92 和 0.80，保留十张 0.92 的卡片。

### 历史数据兼容

平台分散没有新增数据库字段，也不需要重建推荐池。沿用启动时已有的 SQLite 升级流程，为旧行补齐内容标识，并从历史浏览记录恢复已看状态。仅对新批次做内存排序。来源别名按同一平台计数，例如 `bili` 和 `bilibili`。候选中有无法识别的平台时保留整批原排序，避免给空来源或旧策略名分配额外名额。不会因平台分散修改历史来源、反馈或已看标记。

用 `python -m pytest -q tests/test_platform_spread_legacy.py tests/test_platform_spread.py` 验证旧单平台表、没有 `item_key` 的混合来源表、空来源、别名和重新启动后的推荐历史。固定样本根据发布版本的表结构精简，测试不依赖 Git 标签、网络或真实用户数据。

发布版本回放还用 v0.1.0、v0.1.2、v0.2.1 和 backend-v0.3.0、.44、.140、.166、.180、.210、.241 的原始写入函数分别生成临时库。每库含 18 条合成内容、两条带反馈的历史推荐、一次浏览，以及版本支持的收藏和稍后再看。复制各库，用缺省值、0 和 3 分别启动、请求 10 张推荐并重启。检查原反馈、浏览去重、收藏和稍后再看、入库身份和 SQLite 完整性。缺省值和 0 还要与合入前基线 `88a893d6` 的新批次逐项同序。再复制基线和开启分散后的数据库，用各自旧版读取。10 个版本均能读回 12 条推荐、原有两条反馈和一次浏览。此项只覆盖这些数据库记录。配置回退限制见[旧版配置升级与回退](config.md#旧版配置升级与回退)。

## 审计稳定性修复（2026-12，待发布）

| 修复项 | 接口与行为 |
|---|---|
| 平台保底保留 | `serve()` 按 `candidate_limit` 截断主候选窗时保留尾部 Platform Floor 保底行，不再将次要平台保底候选切片丢弃。 |
| 完整字段反序列化与避雷对齐 | `_rows_to_discovered()` 补全 `franchise_key`、`rating_score`、`rating_count`、`source_rank` 映射，恢复 Curator 踩 IP 降权与目录指标保真；`_matches_disliked_topic()` 与 `recommendation/exclusion.py` 统一匹配完整 `body_text`；`_mmr_embedding_text()` 与发现预热同步纳入 `body_text` 回退。 |
| 视觉画像重建容错 | `_rebuild_visual_profile_impl()` 跳过单条封面抓取/嵌入/维度失败并基于剩余有效样本构建质心与落盘回执（仅在全部失败或无可用质心时中止），避免触发无限重试风暴；启动前快照 `latest_feedback_at` 且双极性达冷启动下限后再执行 `cross_clean_labels`。 |
| 多平台 Bonus 阻尼与 MMR 同尺度缩放 | `_normalize_bonus_per_platform()` 对多平台小幅信号增加下界阻尼（`0.02`）与最大拉伸倍率上限（`3.0x`），避免单条微小正值被极值拉伸；MMR 与初始排序在存在 Curator `score_override` 时按 `w.relevance` 折算 `relevance_bonus`。 |

## Provider 结构统一（2026-11-06，应用待发布）

| 已实现能力 | 公共接口与行为 |
| --- | --- |
| 推荐/导演遵循实例路由 | 导演规划通过 `uses_sponsored_route()` 选择已有免费模型的顺序引用输出约束；自有模型路由保留原格式。推荐与导演公开方法签名不变。 |

配置见 [Config](config.md#硅基流动作为普通-provider)，验证见 [本次验收](../testing/2026-11-06-unified-providers.md)。

## 可切换完整评估器的旧池补评

`RecommendationEngine.bind_content_evaluator()` 可注入共享发现评估器；纯 Jev 模式下
旧池 `_classify_batch()` 通过 `evaluate_cached_content_batch()` 更新完整元数据，不再
直调 LLM。失败项不覆盖既有缓存、不计为完成。单纯切换设置不会重算全部历史推荐。
Jev 的受控分类与模板理由不替代推荐表达，表达生成仍使用独立 LLM 路由。

> 从 discovery 缓存中挑出最值得推的内容，并逐步生成像朋友一样的推荐表达。

runtime 使用公开 `drain_pending_expression_copy(profile, limit<=60, max_extra_requests=6)` 作为 copy-only 入口：pending 达 8 条立即执行，1–7 条从首次通知起固定等待最多 3 秒；provider 每批最多 30 条、fan-out 2，malformed/partial batch 默认最多额外拆分请求 6 次。分类完成只通过 `set_copy_pending_callback()` 通知，不 inline 等待 copy。OpenClaw direct one-shot 是受限例外，调用 `limit=4, max_extra_requests=0`，持久化首 batch 的有效 subset 并将剩余行留作下一请求。参数来自 2026-07-12 生产日志校准。

## 概述

`recommendation/` 包负责把已经发现并评分过的内容，转成真正准备展示给用户的推荐结果。

推荐卡与 delight 的收藏 / 稍后再看动作在插件 side panel、桌面 Web 与移动 Web 中统一保留 canonical `item_key/source_platform/content_id/content_url/content_type`，调用平台中立 `/api/saved/{list_kind}`。是否顺带创建原生同步任务只由后端 `[saved_sync].auto_sync_enabled` 判断，默认 `false`；前端不复制平台路由或自行绕过开关。URL fallback 保持空 `content_id`，不会把 recommendation row ID 或 namespaced legacy ID 当原始内容 ID，也不会把 X / 知乎文本强制写成 video。前端只对本地保存做 optimistic update；busy/version 状态按 `list_kind:item_key` 隔离，平台同步状态由保存列表和 durable task polling 展示，失败不撤销本地已保存态。插件与桌面 Web 的这些保存 toggle 在 coarse pointer 下提供至少 44×44 的触控目标，pressed tooltip / aria-label 与真实状态同步。

GitHub repository 只支持 OpenBiliClaw 本地保存：卡片上的“收藏”绝不调用 GitHub Star，
也不创建 native-save 任务或原生 deep link。用户点击“去看看”只打开官方 repository
HTTPS URL。

当前模块包含：

- **RecommendationEngine** — 推荐排序、朋友式表达和推荐历史更新入口
- **Recommendation** — 单条推荐结果
- **PersonalTopic** — 后续个性化主题分组的占位结构
- **推荐导演** — [三策略与屏级运行时](director.md)；默认关闭，显式启用后使用独立原子屏提交，含二卡递推、Agent 多屏规划、Jev 局部修补与真实曝光反馈

## 已实现功能

导演画像已从静态 top-N 切为本地目录按意图／候选加载，三策略共用命名视图；Jev 逐对和
修补按用户选择模型的双上下文护栏运行，不自动换模型。完整源画像与视图身份分开，
候选变化不导致无意义重排，真实偏好变化仍使未来计划失效。详见[导演上下文](director.md)。

| 任务 | 状态 | 说明 |
|------|------|------|
| 独立推荐监听 | 已实现 | Windows 回环 TCP 监听共用主 API 的断连重试与失效检测，保留实际连接对端检查。 |
| 同批负反馈 | 已实现 | 已生成卡片按最近一次有效反馈调整，批次边界、数量和历史保持不变。只在置信度接近时减少细主题、系列和同平台作者的重复。[回放与边界](../testing/2026-12-28-recommendation-quality.md#已生成卡片如何响应不感兴趣) |
| 反馈后的作者与系列间距 | 已实现 | 如降权导致同作者或同系列集中，尝试交换一对同分相邻替代项。首条和降权项保持在原调整结果的位置。[分组验证](../testing/2026-12-29-recommendation-value.md#208-点踩后尽量隔开同作者和同系列) |
| 新批次前三条 | 已实现 | 经典选片后复核第二、三条与近期点踩的直接关系，保护同时命中喜欢或收藏的内容。只恢复原本排在前面的近分替代项，不改首条和入选名单。[对照回放](../testing/2026-12-29-recommendation-value.md#125-混排后复核前三条) |
| 同分卡片错开风格 | 已实现 | 仅在第二与第三条、第四与第五条之间尝试。保留首条、前三条名单和每个位置的相关分及综合分，保护近期反馈和已有的主题间隔。[回放](../testing/2026-12-29-recommendation-value.md#128-只交换完全同分的相邻卡片) |
| 离线推荐回放 | 已实现 | `python -m scripts.benchmark_recommendation_quality` 在临时库轮换四种来源，分别报告首页、换批、负反馈和相邻兴趣的结果。[样本与口径](../testing/2026-12-28-recommendation-quality.md#可复用的离线推荐回放) |
| 历史推荐回放 | 已实现 | `python -m scripts.benchmark_recommendation_history path/to/openbiliclaw.db` 只读已返回的列表，单独统计首位、前三、相似负反馈与新题材。只输出汇总数字。[历史样本、局限和对照](../testing/2026-12-29-recommendation-value.md#155-按后续操作检查历史排序) |
| 主题上限后的历史回放 | 已实现 | 回放允许新排序少选卡片。原列表中这次未选的卡片仍计后续反馈和打开总数，不能贡献首位或前三命中。 |
| 历史搜索词参与回放 | 已实现 | 按入队与缓存的共同来源补齐旧记录中缺失的细主题。创建或使用时间在入库后的搜索词不参与。只读复用选卡规则。 |
| 推荐全流程用量 | 已实现 | `python -m scripts.benchmark_token_inputs --recommendation-workload` 从排队到换批，同时核对两页张数、避雷、重复、文案归属和模型文本量。[四组对照](../testing/2026-12-29-recommendation-value.md) |
| 轻松内容补位 | 已实现 | 贪心和 MMR 走同一套补位规则。保留第一张，检查具体被换卡片的分差，沿用平台替换时的主题、大类、风格和新兴趣限额。[边界回放](../testing/2026-12-28-recommendation-quality.md#轻松内容补位) |
| 排序与展示避雷 | 已实现 | 一批只整理一次避雷词。主题改写后仍检查原标签，转义标签按原文逐个匹配。详见[推荐出口回放](../testing/2026-12-28-recommendation-quality.md#避雷词与原始标签)。 |
| 换批前后的避雷词 | 已实现 | 经典推荐在返回给 HTTP 或 OpenClaw 前，按原卡片复查最新偏好。保留最终主题与原始标签、简介，以及不同的站内和通用作者名供匹配。 |
| 作者与备货名额 | 已实现 | 仅在设置了具体避雷短语时，为已有文案的候选额外核对通用作者名。存在可用项时，命中短语的记录不占写作目标名额。 |
| 搜索顺序共用避雷规则 | 已实现 | 兴趣名和分站自动搜索词走单主题检查，识别井号别名、整词与限定短语。搜索检查只改变顺序，最终推荐仍按整张卡片核对。 |
| 推荐向量复用 | 已实现 | 预热、实时兴趣排序和多样性共用发现预筛的文本。重复标题可命中旧向量，缺失时只计算单份标题。单一兴趣无需请求向量，短简介可以用正文补充主题。 |
| 封面与弹幕按需取向量 | 已实现 | 换批先读取候选素材缓存。封面命中不足 60% 或弹幕没有可比较的向量时，对应加分路径不发起兴趣向量请求。惊喜备货只在遇到可加分的正式卡片后解析兴趣。 |
| 同页复用兴趣向量 | 已实现 | 每次取新卡为封面和弹幕共用一个临时表。只保留本页已取到的有限非零文本向量。没有图像服务时弹幕仍可独立加分。 |
| 可比较的素材 | 已实现 | 封面与文字兴趣的比较要求同一维度的可用封面达到 60%。历史视觉偏好只统计有相应维度有效中心向量的封面。弹幕缓存损坏时保留原分。 |
| 视频专属信号 | 已实现 | 候选先按平台与内容类型选出 B 站视频，再查弹幕和视频关键帧。不适用的候选仍可获得通用封面加分。 |
| 逐帧校验 | 已实现 | 视频画面逐条核对向量和可用的视觉偏好。只要同一维度还有相符的画面，单帧异常不会让其余正负信号失效。 |
| 正向加分先核对避雷 | 已实现 | 细主题排序以及封面、弹幕、惊喜封面加分跳过被当前避雷命中的兴趣。短类目按整项匹配，限定短语也检查更具体的兴趣。 |
| 文案画像 | 已实现 | 单卡和批量生成保留原有画像层顺序、真实日期、来源与权重，跳过未填写的可选字段。 |
| 实时推荐合并请求 | 已实现 | 默认预计算模式不变。实时多卡每批最多 30 条，复用画像前缀，逐条保留兴趣排序与完整简介，缺项不触发前台逐卡重发。免费组件明确拒绝时跳过本轮剩余请求。 |
| 评分及文案的共享兴趣 | 已实现 | 先按完整避雷表核对兴趣名与分类，再取足可用项。实时补充和共享摘要都保留与大类避雷词不同的细分兴趣。 |
| 文案输入与身份核对 | 已实现 | 单条和批量保留完整正文，省略空字段和逐字重复的简介。混合批次逐条指定平台。批量发送短编号，回答里的多个标识必须共同指向原批次中唯一一张卡。 |
| 补写重试复核 | 已实现 | 后台补写遇到漏答或需要拆批时，重新检查原批仍待写的卡片、库存缺口和原始输入。已看、已写、已不符合条件或素材变动的卡不按旧内容重试。 |
| 补写排队复核 | 已实现 | 同一轮的首批并发请求保持原样。尚未发出的后续批次在轮到时再看一遍待办，跳过已完成或已经不合适的卡片。 |
| 补写结果核验 | 已实现 | 回复有效时还会复核原卡和模型看到的材料。跳过已看、已推荐、已写、直接点过不感兴趣、新命中明确排除主题或已超时的内容，不覆盖较新的文案。 |
| 文案输出与回显处理 | 已实现 | 提示词只说明字段要求。批量支持含 `items` 的对象和原有数组，单条和批量均会跳过空模板，继续找有效文案和标签。 |
| 语气设置回显 | 已实现 | 推荐语或主题标签包含两个不同的有效语气设置时跳过该条。允许正常讨论写作语气或单独提及一个参数。实时保留本卡文案，后台沿用原有补缺预算。 |
| 文案可用性 | 已实现 | 拒绝被写进单一字段的整组回答。按已核对的候选位置识别重复文案，即使多条内容都没有 B 站编号也能分别处理。 |
| 批量文案原文核对 | 已实现 | 能识别编号正确却引用另一卡独有细节的文案，包括仅共有系列名或片头的情况。保留本卡有独立证据的文案。实时沿用本卡已有文案，后台按原预算仅补缺项。 |
| 批量署名核对 | 已实现 | 对开头明确署名且与另一张卡作者完整匹配的文案检查归属。保留本卡来源中出现的人名，不因普通提及、短称呼或缺失作者而拒绝。 |
| 部分有效的模型回答 | 已实现 | 一条异常结果不阻塞同批可验证文案。补分类可接收编号映射，遇到无效分数标记该条失败，不会把非有限值钳成高分或丢弃同批有效评分。 |
| 批次失败隔离 | 已实现 | 文案与补分类按层拆批，先给同层候选机会。文案记录已成功条数，补分类无法完整拆分时保留错误，避免把未处理的条目算作完成。 |
| 自定义网站来源显示与独立库存 | ✅ | 普通推荐、惊喜单条/批量及手动/后台推送均保留 `source_id/source_name` 与 canonical `web` 身份；内部实例份额独立，公开 Web 平台库存与定向续页合并各实例，重复 URL 只计一次库存，收藏/稍后再看继续共用原内容键。 |

| 推荐导演三策略 | ✅ 默认关闭 | `DirectorRuntime` 接通逐对 Jev、Agent+Jev 局部修补和纯 Agent 多屏计划；屏原子提交、真实曝光反馈及配置换代 fencing，详见[模块合同](director.md) |
| v0.3.191 视觉 embedding pipeline 完整契约 | ✅ | P1/P3 共享质心但与 P1 cover bonus 分开开关；质心、关键帧、弹幕状态绑定 embedding fingerprint / 维度，关键帧再绑定采样签名；瞬时失败保持可重试，成功空结果才推进完成状态。预热使用配置 limit 和当前 servable pool，跨平台 bonus 以 0 为固定点分段归一化，离线 A/B 脚本复用生产公式 |
| 6.1 推荐排序 | ✅ | 从 `content_cache` 选未推荐内容、按分数排序、以 canonical `item_key` 写入推荐历史 |
| 首页排序 | ✅ | 内置 SQLite 的经典推荐新批次在首页与预览中保留引擎顺序。点踩、时效或系列上限过滤后，留下的卡片相对顺序不变。 |
| 首页日期 | ✅ | 已推荐但未处理的 B 站卡片在日期调整后重新筛选，包含按本地日历变化的滚动范围。预览和首页一致，历史保留。 |
| 首页候补 | ✅ | 已推荐但未处理的记录优先补位。近期记录均命中避雷短语时，先向后找可用项，再判断是否需要兜底。 |
| 跨入口不喜欢 | ✅ | 经典待展示推荐、未读数和通知都跳过在惊喜或同内容另一张卡上点过不喜欢的内容。外站同编号独立判断。 |
| 跨入口已看去重 | ✅ | 经典待展示历史也排除已看账本中的内容。账号同步、明确消费事件和惊喜的永久叉掉都可触发。单独给惊喜点喜欢仍可稍后打开。 |
| 同号候选隔离 | ✅ | 经典出卡、导演候选和补位都区分平台。外站旧库存使用 BV 形式的编号时，不会被同号的 B 站已看记录误删。 |
| 同分作者覆盖 | ✅ | 经典混排和发现阶段使用同一作者身份规则，避免匿名占位名虚增覆盖。经典混排的排序规则保持不变。 |
| 惊喜卡影响后续推荐 | ✅ | 惊喜卡的喜欢和不感兴趣与普通卡共用近期偏好窗口。对同一内容改回喜欢后，同批其他卡不再为旧点踩降权。 |
| 经典出卡前复核 | ✅ | 推荐历史写入前，按库存里的站内身份排除刚看过的卡，跳过刚被点不感兴趣的内容。其余卡保留原相对顺序。 |
| 发布日期解析 | ✅ | 对同一遍历中的 B 站候选只计算一次严格日期边界。按同一规范解析秒、毫秒、ISO 时间与无效值。 |
| 提交前日期复核 | ✅ | 快照与保存之间调整了日期时，按新范围跳过暂不可见的卡片。用户放宽范围后可继续选择。未读和通知排除已有反馈的推荐。 |
| 6.2 朋友式推荐表达 | ✅ | 用 LLM 生成朋友式推荐理由和个性化 topic，并在 CLI 中真实展示；`recommendation.*` 的分类和短文案调用在未显式指定时统一用 `reasoning_effort=""`，避免 DeepSeek thinking 拉长文案回填 |
| 6.3 推荐持久化 | ✅ | 推荐记录已补齐展示状态、结构化反馈字段和反馈更新时间 |
| 候选排序统一 | ✅ | freshly discovered 与 cache backfill 现在共享同一套 tier / relevance / recency 排序口径 |
| 9.1 反馈处理 | ✅ | CLI、本地 API、插件 popup 与移动 Web 已统一写回推荐反馈与 `feedback` 事件；推荐点击会携带 `content_id / content_url / source_platform`，跨源内容不会被记成 B 站点击；推荐反馈事件同样保留候选真实 `source_platform`，旧记录缺来源时兼容回退 `bilibili` |
| 9.2 画像更新 | ✅ | 反馈累计到阈值后会自动触发偏好层重分析与画像重建 |
| Bangumi 目录卡片 | ✅ | 推荐与惊喜 DTO 透传 `rating_score / rating_count / source_rank`；桌面、移动与扩展统一显示评分、评分人数和排名，且不把目录评分冒充点赞/评论 |
| GitHub repository 文字卡 | 🧪 接线；验收见 ledger | `source_platform="github"` / `content_type="repository"` 使用无封面文字卡。当前三端卡片可见的是 owner/name、description，以及由 `stargazers_count` 映射的收藏计数；topics、language、license、forks、issues、watchers 会在 source metadata 链路保留，但现有前端尚未消费 `source_metadata`，因此不宣称已展示。forks / issues / watchers 也不会冒充其它互动。三端真实操作证据以 GitHub 验收 ledger 为准 |
| 微博文字卡与真实互动 | ✅ | `source_platform="weibo"` / `content_type="post"` 使用无封面文字卡；DTO 透传真实 `reads_count → view_count`、点赞、评论和 `reposts_count → share_count`。没有 favorite / danmaku 字段时保持 0 并隐藏，不用热搜热度或转发数冒充阅读量 |
| Issue #91 卡片反馈双轴匹配 | ✅ | 卡片 like/dislike 会在 Pool Curator 中同时匹配候选的细粒度 `topic_key` 与粗粒度 `topic_group`；任一轴命中即施加一次软调整，两轴同时命中不会重复加权 |
| 旧搜索的反馈匹配 | ✅ | 旧 B 站搜索结果缺失细主题时，候选、近期历史、反馈及待处理卡片共用只读核对结果。可以沿相同查询匹配不同评分大类下的候选，无需重新打分。 |
| 体验优化：画像驱动“老B友”语气 | ✅ | 推荐文案不再固定套模板，而是根据画像 tone profile 调整信息密度、温度、梗感与直给程度；`style_key` 只影响内容切入角度，不再改写用户语气 |
| M106 候选池即时换一批 | ✅ | `content_cache` 现已作为 discovery pool 使用，popup 可秒级从池子里换一批新推荐 |
| M107 候选池容量与状态展示 | ✅ | runtime 会按 `pool_target_count` 持续补货，popup 会展示可换数量、最近补货数量和补货方向。`pool_target_count` 表示前端真实可换目标：`count_pool_candidates()` 达标后 refresh（含 force_refresh）返回 `pool_at_cap`，raw 素材库存允许高于目标并由独立 raw ceiling 控制 |
| M117 同批多样性约束 | ✅ | 同一批推荐不再只按分数直取前 N，而会对重复 topic 做限流，让一批里更容易同时出现不同方向 |
| M118 topic_key 多样性强化 | ✅ | discovery pool 现在会持久化 `topic_key`，推荐层会优先按 `topic_key` 分桶再回填，减少同一 seed chain 或同类 query 连续刷屏 |
| M119 风格多样性与快速文案增强 | ✅ | `reshuffle` 现在会同时约束 `topic_key + style_key`，并把快速 fallback 文案润色成更自然的老B友短句 |
| M120 来源上限与硬配比 | ✅ | `reshuffle` 现在会对 `topic_key + style_key + source` 同时加硬上限，小批次优先保留不同来源，10 条一批时单一来源最多 3 条 |
| M121 推荐自动续页 | ✅ | popup 与移动 Web 滚到底附近时会调用 `append` 从 discovery pool 再续 10 条，不再只能整组“换一批”；插件 / side panel 与移动 Web 的自动续页都需要用户向下滚动 / 翻页先触发一次意图门闩，后台和推荐消费后的 `refresh.pool_updated` 只刷新池子状态与可换提示，不会重拉 `/api/recommendations` 覆盖已 append 的历史卡片，也不会在加载更多哨兵仍可见时空转消耗候选池；底部「加载更多」按钮仍作为兜底，并会在插入追加卡片前预热封面 |
| PC Web 后台推荐读取边界 | ✅ | 桌面 Web 已有卡片时，切回标签页、配置应用或其它后台水合只同步 runtime / 库存状态并跳过 `/api/recommendations`；该 GET 在首屏历史较薄时可能触发 `serve()` 补池并消费候选，因此只有首屏空列表或用户明确手动刷新时才读取推荐快照。关闭“滚动到底自动加载推荐”后，滚动与后台状态刷新都不会消费候选池 |
| PC Web 自动续页滚动稳定 | ✅ | 平台 Tab 即使在用户用滚轮 / 触控板浏览到列表底部后仍持有键盘焦点，续页完成重绘 Tab 库存徽标时也只恢复焦点、不把离屏 Tab 滚回视口；推荐卡增量追加、当前 `scrollY` 与键盘可达性同时保留。 |
| Web 空失败态恢复 | ✅ | 移动与桌面 Web 会把推荐/库存读取失败与真实空结果分开：瞬时超时进入 1/2/4/8 秒、最多四次的单飞恢复；成功空数组终止推荐重试；`refresh.pool_updated` 只在当前列表仍为空且上次推荐读取失败时触发条件恢复，已有或追加卡片不会被覆盖。库存状态可由含 `pool_available_count` 的实时快照独立恢复，不再把未知状态渲染成零库存。 |
| M122 来源优先补齐 | ✅ | 推荐选片时会先补齐不同 `source`，再限制重复 `style`，避免 `explore` 把 `search/trending` 挤出同一批结果 |
| 经典批次平台分散（#385） | ✅ | 默认关闭。混合平台批次可在补位后按软上限做近分替换，交错时保留首卡与主题边界。 |
| 平台定向推荐（PC Web） | ✅ | `serve / reshuffle / append`（含 `*_with_result`）新增默认空的 keyword-only `source_platform`。非空时只装载该 canonical 平台的候选、跳过跨平台保底补位，其余 curator 打分、amplification guard、embedding/MMR、topic/style/broad-topic 多样性、视觉加成、持久化与 shown 提交全部复用既有实现——平台作用域只缩小候选集合，绝不是"先生成混合批次再过滤结果"。返回前经 `_enforce_platform_scope()` 校验，发现跨平台行记 ERROR 并丢弃，不让泄漏进响应。省略该参数时调用形状与行为与引入前完全一致（对签名不确定的兼容对象也只在真的带平台时才传新关键字）。**仅 PC Web 有该交互**：移动 Web、扩展 popup / side panel 与 CLI 没有平台 Tab，继续走不带平台的兼容路径，行为不变 |
| 平台库存徽标（PC Web） | ✅ | `GET /api/recommendations/platform-availability` 返回 `{total_available, by_platform}`，来自 storage 的单次隔离快照，`total_available == sum(by_platform)` 恒成立，且与平台定向选片同一 servability 口径。读取失败返回可诊断 5xx，前端保留上一次成功快照，绝不把失败当成全零 |
| 恢复标签页读取合并 | ✅ | `GET /api/recommendations` 使用最长 1 秒的进程内快照与 `asyncio.Lock` single-flight，把浏览器恢复几十个旧标签页时的同形昂贵历史读取合并为一次；桌面 Web 本地已有卡片时恢复水合直接跳过该 GET，仅同步 runtime / 库存，避免首屏补池副作用；空列表和明确刷新仍走读取。返回前逐行复核 temporal v2 三态，并把快照 deadline 截短到最早一条内容的 deadline 或 `next_review_at`。deadline 先锚定 monotonic clock、再读取 wall clock，两个时钟采样之间的调度延迟只会缩短缓存而不会越过 hold/expiry 边界；返回值 deep-copy，reshuffle / append / feedback 会立即失效快照。逐卡 `/api/saved/{list_kind}/status` 采用同窗口有界短缓存，并在 save/remove 时按 item 失效，不改变交互一致性。 |
| M123 上游来源配额补货 | ✅ | discovery pool 低于目标值时，runtime 会按前端可换口径计算来源缺口，并用 raw-material headroom 限制请求量，减少推荐层长期面对“explore 过满、trending 过少”的偏池子 |
| M124 generate 路径丰富度修正 | ✅ | `generate_recommendations()` 现在也会先对缓存候选做来源均衡，再分阶段放宽 `topic/style/source` 约束，避免高分 `related_chain` 长时间吃掉整批名额 |
| M125 pool 预生成推荐文案 | ✅ | discovery pool 现在会异步批量预生成 `expression/topic_label`，`reshuffle/append` 只消费预生成结果，缺失时返回空而不是写统一兜底 |
| M126 源无关内容分类 | ✅ | `classify_pool_backlog()` 在 `precompute_pool_copy` 前为 legacy / recovery 未分类内容补上 `style_key` / `topic_group` / `relevance_score`，并在批量评估 prompt 中带上近期 `negative_examples`。正常来源 ingest 已改为先走 `discovery_candidates` 统一评估，推荐层不再承担外站原始候选的首评估。COALESCE 保护已分类字段不被重复入库覆盖。`_diversity_tokens` 不再 fallback `source_strategy`——推荐层只看内容特征，来源完全透明。v0.3.162+：`_rows_to_discovered` 回读全部互动字段与 `author_name`，backlog 重写不再把 favorite/comment 等七个计数清零（往返保真有回归测试）。 |
| 补分类的近期负例 | ✅ | 事件时间可带不同时区，按实际经过的时间计算负例天数。 |
| 补分类的编号匹配 | ✅ | 旧式补分类接受唯一且一致的 `id`、`bvid`、`content_id`，倒序回复仍按各自编号写回。 |
| 推荐评估预算下限与分批自愈（未发布） | ✅ | `recommendation.evaluate_batch` 上限 8192→16384；`classify_pool_backlog` 改走 `_classify_batch_with_split_retry`：推理实例耗尽输出预算（reasoning-only + `finish_reason=length`）时把批减半递归重试（深度 3 / 额外请求 6），限流 / 鉴权 / 超时仍直接上抛；`_precompute_batch_with_split_retry` 的表达式批量同样按该签名拆分，未完成的成员继续走既有单条兜底。`LLMService` 对结构化调用统一 `MIN_STRUCTURED_MAX_TOKENS=4096` 下限 |
| M127 兴趣探针用户确认 | ✅ | WebSocket 推送 `interest.probe` → Chrome 通知 → popup 卡片（确认喜欢 / 暂时搁置 / 确认不喜欢 / 多聊聊）→ `POST /api/interest-probes/respond` → speculator confirm/defer/reject/chat。4h 去重冷却。推送从 `_run_refresh_plan` 移到 `run_forever` 主循环 |
| M127b 避雷探针用户确认 | ✅ | WebSocket 推送 `avoidance.probe` → popup / Web / OpenClaw 卡片（确认避雷 / 搁置避雷 / 不是雷点 / 多聊聊）→ `POST /api/avoidance-probes/respond`；确认后写入 `disliked_topics` 并清理候选池，未确认时不参与过滤 |
| Issue #147 聊聊口味 Markdown 回复 | ✅ | 主聊天和惊喜推荐 / 兴趣探针的内嵌聊天由共享安全 renderer 渲染 AI 回复中的常用 Markdown；三端支持加粗、斜体、列表、代码块、引用和安全 `http(s)` 链接，用户消息与不安全 HTML / URL 分别保持纯文本或被转义。 |
| Issue #184 AI 文案换行保留 | ✅ | 推荐理由与惊喜理由等 AI 生成文案在插件、桌面 Web 和移动 Web 统一保留换行（`white-space: pre-wrap`），不再把多行输出折叠成一整段。 |
| M128 CLI delight + probe | ✅ | `openbiliclaw delight` 手动查看惊喜推荐候选；`openbiliclaw probe` 手动列出猜测方向并交互确认/拒绝 |
| 封面视觉加成（可选，需多模态 embedding） | ✅ | `[llm.embedding].multimodal_enabled` + 支持图像的 embedding 模型开启时，「封面↔画像兴趣锚点」跨模态余弦映射为**有界、只加不减**的加成（`_VISUAL_COVER_BONUS_MAX=0.05`），**两条推荐路径一致消费**:①惊喜推荐 `precompute_delight_scores()` 对已达阈值候选加到 `delight_score`（后台，冷未命中可现抓）；②正常推荐 `serve()` 排序把加成并入 relevance 项(`_ranking_key`/`score_override`/MMR `_relevance` 同步)——`serve()` 是延迟敏感热路径,**只读预热缓存、绝不现抓封面**(`allow_fetch=False`),warm 未命中就当轮不加成。兴趣锚点每次只 embed 一次。默认关闭时两条路径的打分/排序都与旧版**逐字节一致**(加成恒 0、不改变谁入选)。**旧内容处理**:开启多模态时,入池早于开关的老候选没有封面向量——`prewarm_pool_covers`(挂在 `prewarm_pool_mmr_embeddings` 上,refresh+启动触发)按池窗口回填封面向量(幂等、只补未热的);在回填完成前,`serve()` 有**公平门**——当批次里已热封面占比 < `_VISUAL_COVER_MIN_COVERAGE`(0.6)时整批不加成,避免"新内容仅因已预热而系统性压过旧内容"。delight 侧因逐条冷补不受影响。跨模态余弦 floor/ceil 已按真实部署数据标定（`_VISUAL_COVER_SIM_FLOOR/CEIL=0.35/0.48`，per-cover max anchor cosine 的 p50/p95，834 covers；换 embedding provider/模型后按 `scripts/calibrate_visual_thresholds.py` 重测，铁律 3） |
| M129 惊喜候选自动预热与回填 | ✅ | 复用 Evo 分数并原子同步全部已准入、正式文案就绪的候选；发布阶段先过滤已读、避雷、失效和普通推荐历史，再按具体身份选剩余池的前 10%（向上取整）。冷启动 1～2 条先选 1 条，不再叠加 0.75/0.80 固定底线或等待 150 条样本。同分稳定决胜，不抢空普通推荐；消费后即时补位，未消费的点赞卡保留。 |
| 用户视觉画像加成（P1，可选，需多模态 embedding） | ✅ | `[discovery].visual_profile_enabled` 且 `[llm.embedding].multimodal_enabled` 同开时，把用户**点赞/踩过**的推荐封面聚成 k 个均值质心（`recommendation/visual_profile.py` 贪心凝聚，复用 `_normalize_topic_keys` 骨架，`DEFAULT_CLUSTER_THRESHOLD=0.50` = cover-pair p99），候选封面↔质心同模态余弦经 **margin 评分**映射为**有符号**加成（见下"margin 几何重设计"）。三点几何设计：①聚类前 `cross_clean_labels`（kNN k=3、`drop_margin=0.08`）剔除落在敌方势力范围的封面（misclick/love-hate 矛盾），**绝不翻转极性**；②聚类后 `contested_pairs` 标记 pos×neg 质心 cosine ≥ `_VISUAL_PROFILE_CONTESTED=0.45` 的 love-hate 区；③打分时 `s_pos − s_neg ≥ margin → boost`、`s_neg − s_pos ≥ margin → suppress`（负值）、`|net| < margin → gray`，contested 区门槛抬高 2×（`_VISUAL_PROFILE_CONTESTED_MARGIN=0.10`，raise-don't-mute）。独立常量 `_VISUAL_PROFILE_*`（`BOOST_MAX=0.05`/`SUPPRESS_MAX=0.08`/`MARGIN=0.05`/`NET_P95=0.114`/`NET_P5=-0.154`，**已实测标定**于 1366 候选；换 provider/模型后按 `scripts/measure_visual_profile_geometry.py` 重测，铁律 3）。**冷启动门控**：per-polarity 地板 `_VISUAL_PROFILE_MIN_FEEDBACK=8`，低于此数该极性不建质心（零质心 → bonus map `{}` → 排序逐字节不变）；per-polarity 而非 total，margin 评分支持单边冷启动（只 pos 过线 → 纯 pos boost、无 suppress）。在 `serve()` 排序上与现有封面↔文本锚点加成**并行叠加**进 `relevance_bonus`。质心构建调度与 P1 bonus 开关分离：`keyframe_enabled` 单独开启时也会构建共享质心，但 P1 cover bonus 仍只受 `visual_profile_enabled` 控制。质心存 `user_visual_clusters` 表（主库，profile-scoped，非 `embedding_cache.db`），由 `rebuild_visual_profile()` 在 `precompute_delight_scores` 同 tick **按 feedback_at 节流重建**；重建经 `get_feedback_covers` 读取**每一条**反馈封面（绕过 pool admission 的 `confidence>=min_score`，避免低置信反馈被静默丢弃→零质心）。视觉质心绑定 embedding fingerprint / dimension，模型切换会重建。热路径 `_visual_profile_bonus_map` 只读内存 + URL-keyed 封面缓存、零 API 零聚类；公平门同 `_VISUAL_COVER_MIN_COVERAGE`。默认关闭/无反馈数据时加成恒 0，排序与旧版逐字节一致 |
| 弹幕文本加成（P2，可选，**无需**多模态 embedding） | ✅ | `[discovery].danmaku_enabled` 开启时，把视频弹幕清洗成语义摘要并作为**独立排序信号**。动机：B 站候选喂给推荐的语义只有 `title` + `description`，而 description 常是"求三连"之类的无信息文本、`body_text` 在 B 站路径恒为空；弹幕是 B 站独有的高质量信号。抓取走 `comment.bilibili.com/{cid}.xml`（**无鉴权、纯 XML**，标准库 `ElementTree` 解析；`cid` 直接从已有 `/x/web-interface/view` 响应读取，**零额外请求**），经 `BilibiliAPIClient` 复用其 `trust_env=False` CN 直连策略与共享限速（铁律 1）。**清洗策略由实测推翻了直觉**：抓取 BV1LR336sEFX 的 3600 条弹幕发现**按频次聚合是完全错误的**——高频弹幕全是社区梗（难说 613×、已取餐 350×、懂你意思 310×、666 9×），语义价值为零；真正有信息量的恰恰是**低频长弹幕**（"这就是本地AI的优势，除了延迟低，还有绝对的隐私性"、"苹果上市后系统优化导致零售机强于媒体机"），全都只出现 1 次。按频次取 top-N 会精准筛掉所有有用信息、只留噪声。但单纯按长度排序也不行——刷屏会顶到最前（`保护`×30 = 76 字但只有一个词、重复句、长串标点）。**最终策略 = 压缩重复（整串周期重复 + 字符 run + 多字单元 run + 标点 run，数字豁免以免把 "5000电池" 压成 "50电池"；多字单元压缩用 lazy 量词 + 数字守卫，修复 "求你了×12"→"求你了"、"看我看我看我"→"看我" 且不误伤数字）→ 剔除停用词梗与高频项（>3 次）→ 按压缩后长度取 top-N**。摘要存 `content_cache.danmaku_text`（**绝不复用 `body_text`**——它渲染到三端卡片正文并进 5 处 LLM prompt，弹幕塞进去会把卡片变成一堆"已取餐"），结果具有 `success / no_data / transient_failure` 明确状态：只有成功空结果才推进抓取状态，HTTP/XML/embedding 失败留待下轮重试。文本嵌入按**完整摘要文本**走稳定 document embedding/cache key，`danmaku_max_chars` 不会被静默截成固定前缀；embedding fingerprint / dimension 变化时已有摘要只重嵌入、不重复抓源数据。`_danmaku_bonus_map` 用摘要向量 vs 画像兴趣锚点（text↔text 同模态）算有界加成，独立常量 `_DANMAKU_*`（floor/ceil 0.30/0.65，**PROVISIONAL/未实测**，有饱和迹象，待更多数据后按分布重标，铁律 3）。预热 `prewarm_pool_danmaku` 挂 `prewarm_pool_mmr_embeddings`、串行、best-effort。`serve()` 上与封面↔文本锚点、P1 视觉画像、P3 关键帧**四路并行叠加**；热路径只读缓存。默认关闭/无数据时加成恒 0，排序逐字节一致 |
| 视频关键帧加成（P3，可选，需多模态 embedding） | ✅ | `[discovery].keyframe_enabled` + `[llm.embedding].multimodal_enabled` 同开时，**用真实视频画面而非封面**匹配共享视觉质心；只开 keyframe 也会触发质心构建，但 P1 cover bonus 仍受 `visual_profile_enabled` 控制。封面是 UP 主手选的营销图、常标题党，不代表内容；B 站已为每个视频预生成关键帧雪碧图（进度条悬停预览），`GET /x/player/videoshot`（**无需鉴权 / 无 WBI 签名**）即可拿到——**一次 61KB 请求 = 100 帧，无需下载视频、无需 ffmpeg**，与抓一张封面同级成本。实测 30 个真实视频（5 分区、45s–5106s）**覆盖率 100%**，平均 277 帧/视频。**两个实测驱动的实现要点**：①长视频返回**多张**雪碧图（实测最多 11 张 = 1100 帧），采样必须**跨全部雪碧图全局均匀分布**，只取 `image[0]` 会让长视频只覆盖开头；②单帧尺寸**不固定**（实测 160×90 与 480×270 并存），必须从响应读 `img_x_size`/`img_y_size`。帧向量取 **max-pool**（"是否有任一帧对味"比均值更适合召回），经 **margin 评分**映射为**有符号**加成（见下"margin 几何重设计"；与 P1 同一 margin/contested/cross-clean 几何，独立常量），独立常量 `_KEYFRAME_*`（`BOOST_MAX=0.05`/`SUPPRESS_MAX=0.04`/`MARGIN=0.05`/`CONTESTED=0.45`/`CONTESTED_MARGIN=0.10`/`NET_P95=0.093`/`NET_P5=-0.081`，keyframe-vs-centroid net 分布，**已实测标定**，99 真实精灵图帧；换 provider/模型后按 `scripts/prewarm_and_measure_keyframes.py` 重测，铁律 3）。缓存键 `keyframe_embedding_cache_key(bvid, frame_idx, sampling_signature, embedding_fingerprint)` 绑定采样算法 / `keyframe_max_frames` 与 embedding fingerprint；结果显式携带稳定 sampled-slot，部分 sprite/crop/task 成功也会缓存成功槽位但保持 `partial`/retryable，绝不把后续槽位重编号。预热 `prewarm_pool_keyframes` 复用已缓存槽位，只有确认 no_data，或采样完整且每个返回槽位 embedding 成功时才写 `keyframes_fetched_at`；部分 embedding / 网络 / 解析 / 精灵图失败留 NULL 下轮重试（铁律 2）。`serve()` 上与封面↔文本锚点、P1 视觉画像、P2 弹幕**四路并行叠加**进 `relevance_bonus`；热路径只读缓存、绝不现抓。默认关闭/无质心时加成恒 0，排序逐字节一致 |
| margin 几何重设计（P1/P3 有符号评分） | ✅ | v0.3.185 的「去 neg 惩罚、纯正向」是对 neg 抵消问题的第一刀——直接砍掉 neg，安全但浪费了 neg 能说话的区域。本轮用几何方法把 neg 安全请回来，**取代纯正向也取代被搁置的 C 方案**（dislike 理由字段）。三点设计：①**聚类前 cross-cleaning**（`cross_clean_labels`，kNN k=3、`drop_margin=0.08`）剔除落在敌方势力范围的封面（misclick/love-hate 矛盾），绝不翻转极性；②**聚类后 contested 检测**（`contested_pairs`，cosine ≥ 0.45）标记 love-hate 区；③**打分时 margin 判定**：`s_pos − s_neg ≥ margin → boost`、`s_neg − s_pos ≥ margin → suppress`（负值）、`|net| < margin → gray`。一个差值自标定（s_pos/s_neg 共享同一 embedding/管线，差值无需单独 τ，0.80 教训的一般化）。contested 区**不静默而是抬高门槛 2×**（raise-don't-mute）——"质心重叠就整对灰掉"会丢掉 ~40% 的 P3 信号（39 个 clear win 被误杀），改成提高说服力门槛但保留 clear win。校准全部来自实测（`scripts/measure_visual_profile_geometry.py`，1366 候选）：2/6 pos×neg 质心对 contested（0.674/0.576 vs 0.377-0.219 有干净断点）、margin 0.05（net p75/p90 间）、boost/suppress scale 从 net p5/p95。实测：vp +107/−280、kf +4/−3（过粗灰门下 kf 0/−1）；方向验证 boost 的是 kigurumi/角色展示/MV。suppress 偏多是诚实读数：用户视觉上 dislike 多于 like。根因（反馈语义不分视觉维度）由几何方案处理，C 方案降级为未来 soul 层（非视觉 dislike 理由→回避 UP/topic）的解耦增强 |
| 跨平台公平性归一化 | ✅ | 四路 bonus 在 `serve()` 叠加成 `combined_bonus` 后、喂给 MMR 选择器前，经 `_normalize_bonus_per_platform` 按 `source_platform` 分组，**以 0 为固定点做正负两侧分段对齐**：多平台时正值按平台内 positive max 对齐到所有平台当前观测到的全局正向最大值，负值按全局负向最大幅度对齐；全局目标受 `_COMBINED_BONUS_CAP` 限制。单平台保持原始绝对幅度（超 cap 时仍限幅），0 / 缺失保持 0，弱正不会变成负惩罚。这样 Bilibili-only 信号（P2 弹幕 / P3 关键帧）不会结构性抬高 Bilibili 候选，也不会凭空把小 bonus 放大到固定 cap；`snapshot_ranking.py` 镜像同一归一化，保证离线快照与 `serve()` 一致 |
| 惊喜推荐反馈保留 | ✅ | `POST /api/delight/respond` 中 `like / chat` 记录正向学习信号并保留候选；`view` 当场保留卡片但标记已读（对齐推荐池 `shown` 语义，下次重灌不再出现）；`dislike / dismiss` 消费候选并驱动三端立即移除。`pending-batch` 重灌以 `include_liked=True` 保留已喜欢候选并下发 `state="liked"`；移动 Web、桌面 Web 与插件统一保留结果提示和完整动作组，只把 like 标为 `aria-pressed="true"` 并禁用重复提交，其它动作继续可用 |
| 惊喜推荐反馈保留与永久叉掉 | ✅ | `POST /api/delight/respond` 中 `like / chat` 记录正向学习信号并保留候选；`view` 当场保留卡片但标记已读（对齐推荐池 `shown` 语义，下次重灌不再出现）；`dislike` 消费候选并记录负偏好；`dismiss` 是三端统一的“× / 看过了，不再推荐”，同时写 `delight_notified` 与 canonical `seen_items`，立即移出当前队列并永久排除普通/惊喜两条推荐出口。桌面 Web 的 × 独立放在卡片标题栏最右侧，不再混入喜欢 / 不感兴趣 / 稍后看 / 收藏反馈组；窄屏保留至少 44×44 的触控目标。`pending-batch` 重灌以 `include_liked=True` 保留已喜欢候选并下发 `state="liked"`；只把 like 标为 `aria-pressed="true"` 并禁用重复提交，用户仍可随后叉掉 |
| 惊喜推送不打断输入（v0.3.157+） | ✅ | 桌面 Web：用户在惊喜卡聊天框互动中（composer 展开 / 输入框有焦点 / 有未发送草稿）时，`delight.candidate` 后台推送只静默入队并更新计数、不切当前卡（此前会 `setActiveDelight` 收起输入框，随后的发送还会把反馈串到换上来的新卡上）；`delight.refreshed` 队列刷新同样只同步数据，当前卡即使已被后端消费也保留引用，发送始终落在用户正对着的卡上；空闲时保持自动切到最新候选的原行为。无惊喜候选时 `renderDelightCover(null)` 只清空旧封面和背景后返回，不读取空候选或打断首页 hydration；有效但无封面的候选仍显示来源平台徽章。移动 Web：输入框聚焦时跳过推送触发的 DOM 重建（textarea 失焦 = 手机键盘收起），草稿本就实时存 state |
| issue #79 桌面惊喜文字卡收尾 | ✅ | 桌面 Web 惊喜卡保留 `body_text` 并显示最多 5 行正文预览，仅在实际溢出时提供可访问的展开/收起；无封面或封面加载失败时，左侧媒体区以正文和来源徽章渲染毛玻璃文字卡。候选切换与空队列重置折叠态，不改变标题兜底、互动指标、聊天输入保护和反馈语义。 |
| issue #126 移动惊喜卡整卡点击 | ✅ | 移动 Web 惊喜卡支持整卡点击打开内容，与下方信息流普通卡片一致；位移 <10px（`DELIGHT_DRAG_DEAD_ZONE`）视为点击，≥50px（`DELIGHT_SWIPE_THRESHOLD`）仍是左右切卡，中间区间不触发任何动作以防误触。反馈按钮 / 输入框在 `pointerdown` 阶段 stopPropagation，不会被整卡点击吸收；已反馈（`show_actions=false`）、聊天输入展开或无可用 URL 时不接管点击。桌面 Web 的普通卡片本就只有动作按钮、惊喜卡另有封面点击区，自身已一致，不在本次改动范围；插件无惊喜卡片，CLI 无此交互 |
| 主题近义归组 | ✅ | 后台使用主题名和样本标题计算近义组。若不同主题返回完全相同的向量，两者都保留原名，避免经其他主题间接合并。首页和换批只查已生成的映射。 |
| 换批的向量复用 | ✅ | 候选多样性只读取已有的内容向量，快照内批量写推荐。主题归组不在换批时发远程请求，缺少映射时沿用原主题。 |
| 主题向量预热 | ✅ | 常驻刷新默认取池中最多 60 组，每组最多 5 条样本标题。每个可用向量的模长只算一次，同一次预热的两两比较复用。 |
| 来源与兴趣匹配的取舍 | ✅ | 默认 `PoolCurator` 将来源重复扣分与探索加分合计限制在相当于 0.05 的相关性差距内，首页、换批和追加共用。[回放依据](../testing/2026-12-28-recommendation-quality.md#来源权重) |
| 排序反馈窗口 | ✅ | `PoolCurator.build_context()` 和首页、换批使用的快照均取最近 30 条有效偏好。每条内容只学习最新明确选择，与封面画像一致。评论、关闭和系统隐藏不占名额。详见[存储查询](storage.md#推荐评分信号)。 |
| 稀疏主题与系列名 | ✅ | 按全部近期记录计算主题和来源占比，缺失字段不触发匹配。主题和系列名忽略大小写和多余空白，保留标点及编号。 |
| 短历史的大类重复 | 已实现 | 大类只出现一次且双方都有不同细主题时，大类重复度按至少 20 条历史折算。无细主题、明确重复和多次出现维持原值。[参数回放](../testing/2026-12-28-recommendation-quality.md#短历史的大类重复) |
| 熟悉大类的新细主题 | 已实现 | 经典推荐与 Director 候选排序读取本次有效兴趣。前三条都在活跃兴趣之外、前两条是不同的新方向且第三条偏弱时，最多给一个未重复的高权重兴趣细主题减免部分大类扣分。 |
| 点赞主题的后续内容 | 已实现 | 近期仅展示一次、明确点赞或收藏的细主题，允许一条高分候选抵消超出正反馈加分的重复惩罚。保留同等分数新方向的竞争机会。 |
| 按平台识别点踩作者 | ✅ | 同平台优先匹配数字作者 ID。双方都缺 ID 时，仅用有效显示名做轻度降权。跨平台同名或同号互不影响。 |
| 同类中的相反反馈 | 已实现 | 同一大类收到正负两种反馈且每条都有更具体的主题时，只对明确命中的细主题调整。作者、系列和重复度仍独立计算。[回放](../testing/2026-12-28-recommendation-quality.md#同一大类中的相反反馈) |
| 可选语义评分 | ✅ | 异步评分复用同步的曝光上限、反馈与日期逻辑。每个有必要比较的标签最多调用一次 `embed`，单独存在于历史粗分类的标签只查已有缓存。 |
| v0.3.1 双轴 fatigue + 陡曲线 | ✅ | `PoolCurator` 同时基于 `recent_topic_keys`（细）和 `recent_topic_groups`（粗）算 fatigue 取 max，避免 `动漫杂谈/补番/解说` 等子 topic 各自不触发 fatigue。曲线 `count^1.5/len*5` 让 count=2 即触发 0.47 强抑制；`topic_fatigue` 权重 0.15 → 0.25 |
| v0.3.1 SQL per-group 候选窗口 cap | ✅ | `get_pool_candidates` 用 `ROW_NUMBER() OVER (PARTITION BY topic_group)` 把候选窗口里每个 topic_group 限到 ≤3 条；600 池子 270 个 group 的长尾真正进入候选，distinct 主题数从 ~12-15 提升到 ~18-22 |
| MMR 多样化 | ✅ | `_select_diversified_batch` 用语义冗余惩罚分散相似内容。按相关性权重换算分值。无法比较的卡片按本轮已知惩罚的中位数处理，避免向量缺失反而抢占前排。[遮挡回放](../testing/2026-12-28-recommendation-quality.md#向量覆盖与前排相关性) |
| 主题交错 | ✅ | 保留已选首条，优先用不同主题隔开重复内容。同一主题内保持原有顺序。[组合检查](../testing/2026-12-28-recommendation-quality.md#主题交错) |
| 归档兴趣过滤 | ✅ | 实时文案、封面和弹幕等可选兴趣匹配按画像的归档开关取标签。 |
| 逐卡兴趣 | ✅ | 实时文案优先匹配可见的完整短语。每批只查询一次相同兴趣，维度冲突或缺失的向量不会以高权重挤占健康匹配的位置。[对照数据](../testing/2026-12-28-recommendation-quality.md#实时逐卡兴趣) |
| 实时兴趣数量 | ✅ | 每张卡直接提到的兴趣最多留五个，语义匹配只负责补到三个。[校准与留出](../testing/2026-12-28-recommendation-quality.md#实时兴趣数量) |
| 实时正向兴趣过滤 | ✅ | 避雷规则也应用到向量缺失时的原文匹配与整批备用兴趣。没有安全标签时允许留空。 |
| 无向量时的实时匹配 | ✅ | 无可用向量时仍优先使用本条标题、简介和正文里的兴趣。整批均无匹配依据时保留共享偏好。[无向量回放](../testing/2026-12-28-recommendation-quality.md#无向量的实时文案) |
| v0.3.45 MMR embedding 提前 warm | ✅ | `warm_mmr_embeddings` 在 discovery 入池 + `classify_pool_backlog` 落库后立即并行 warm L2 SQLite embedding cache（cache key 文本由 `_mmr_embedding_text` 静态方法做 single source of truth），serve() 用 `asyncio.gather` 并行兜底,新增 `MMR embedding fetch: coverage=N/M elapsed=Xms` 埋点。换一批 P50 双峰（0.7s / 6-10s）收敛到稳定 <1s。v0.3.124+（lever 4）：冷启动伴侣 `prewarm_pool_mmr_embeddings()` 返回 `-1`＝没东西可暖(无 embedding service / 空池，良性)、`0`＝有候选但全嵌入失败(后端不可达)、`>0`＝已暖,供启动包装器区分良性冷启动与真故障 |
| 换批默认硬去重 + 批次事件 | ✅ | 桌面 Web、移动 Web 与扩展 side panel 调用 `POST /api/recommendations/reshuffle` 时都会携带当前卡片 ID；桌面平台 Tab 还会排除该平台本会话已加载卡片。API/引擎把 `excluded_bvids` 贯穿到最终过滤，并把候选读取窗口扩大为基础窗口加排除数，避免旧卡因平台保底或 top-40 截断回流。成功换批只写一条 satisfaction-neutral、强度 `0.1` 的 `reshuffle` 批次事件，不再把整屏逐条伪装成 `dismiss`；误导性的“换一批时忽略当前”开关已移除。空响应或失败仍保留当前列表；CLI 是无持久卡片状态的单次输出，不适用列表保留语义。 |
| issue #98 CPU 排序脱离事件循环 | ✅ | `_select_diversified_batch_async()` 与 `_build_supergroup_canonical_map_async()` 通过 `asyncio.to_thread()` 执行 MMR/多样性选择和 supergroup 两两 union-find；同步纯函数仍是唯一算法实现，异步包装保持完全相同的确定性输出。MMR 日志拆分 `selector_worker_ms` 与 `event_loop_resume_delay_ms`，不再把 worker 已完成后主协程迟迟未恢复的停顿误算成算法 CPU 时间。线程主要用于保持 asyncio 响应，不承诺绕过 Python GIL 提升吞吐。 |
| 事务与批次内重复计算复用 | ✅ | 在一次选卡内为有效向量准备 `PreparedEmbedding`，与跨平台近分替换共享余弦结果。MMR 只用新选中的卡更新每个剩余候选的最大相似度，继续逐轮计算缺失值中位数。存储原始查询复用只在当前只读事务生效，时效、已看与话题窗口仍逐次检查。[早期性能验证](../verification/2026-09-08-recommendation-reuse.md) · [增量计算回放](../testing/2026-12-28-recommendation-quality.md#78--增量计算批内相似度) |
| issue #98 SQLite 换批热路径 | ✅ | `PoolServeSnapshot` 在独立 serve DB worker 上先把 temporal `review_due` 的 `fresh` 行转为 `temporal_review_hold`、把 `expired` 行转为 `stale`，再用短生命周期连接、单个读事务统一读取 readiness、候选窗口、平台补位、`seen_items` 和 curator 信号；两类行都不展示、不计 canonical 库存。API 不再前置重复扫描库存。推荐历史写入与 `pool_status='shown'` 在同一独立短事务中原子提交，并在事务内对最终选中行重读完整证据组，避免 snapshot→persist 竞态把刚到复审点或刚确定过期的内容返回给用户。它和后台 maintenance worker/连接彻底分离；读取、维护或精确状态收敛期间 `/api/ping` / runtime stream 仍可响应。`recommendation_request_timing` 记录 profile/snapshot/embedding/selector/resume/persist/total 阶段，详细候选与 MMR 摘要只在 DEBUG 输出；`scripts/benchmark_reshuffle_latency.py` 使用独立预热的 health 连接并发验证尾延迟，避免 HTTP/1 客户端连接池串行化污染结果。 |
| v0.3.57 pool gate on precomputed copy | ✅ | `get_pool_candidates` / `count_pool_candidates` SQL 加 `AND COALESCE(pool_expression, '') != '' AND COALESCE(pool_topic_label, '') != ''` —— 未 precompute 的 row 对 serve() 不可见,消除"discovery 完成→precompute 完成"60–90s 窗口内 popup 显示占位模板的旧 bug。`engine.py:320` 的 `_fallback_expression` 路径变成 race-window 安全网,触发即 `logger.warning("Pool gate leak: ...")` |
| v0.3.66 pool gate on classification | ✅ | `get_pool_candidates` / `count_pool_candidates` 现在同样要求 `style_key` 与 `topic_group` 非空；`get_pool_candidates_needing_copy` 也只挑已分类但缺文案的候选，避免未分类跨源内容先生成 copy 后绕过 serve 分类口径 |
| v0.3.91 servable pool count | ✅ | `count_pool_candidates()` 在读取前刷新 SQLite/WAL snapshot，并默认应用与 `get_pool_candidates()` 相同的 `max_per_topic_group=3` 候选窗口；新增 `count_pool_readiness()` 拆分 `available/raw/pending`；`serve()` 零候选 warning 会输出 `raw/servable/pending`，用于定位“池子有素材但暂不可换”的真实原因。 |
| v0.3.102 空池热路径短路 | ✅ | 真实引擎的 `/api/recommendations/reshuffle` 与 `/api/recommendations/append` 不再做重复 API 库存预查，由 `PoolServeSnapshot` 一次判定；可用池为 0、或候选被 `excluded_bvids` / `seen_items` 过滤到 0 后立即返回空结果，跳过 curator、MMR embedding 和推荐历史写入，并按 30 秒 debounce 触发补货。旧 test double / adapter 没有 `*_with_result()` 时保留 API 前置短路兼容。 |
| durable shown commit callback | ✅ | `serve_with_result()` 只在独立连接已原子提交 recommendation + shown 后返回 `ServeResult(items, pool_counts_after, timings)`，随后 detached 通知 `set_pool_inventory_commit_callback()` 注入的 sync/async hook。API 先用结果中的扣减库存更新 refill gate / 广播，不在响应关键路径重新扫描；再后台读取精确 canonical snapshot 收敛 topic-window 补位等近似差异。写失败不触发 callback，callback 自身失败只记录日志、不取消已完成提交。 |
| v0.3.x PC Web 空推荐展示 | ✅ | 桌面 Web `/web` 不再携带内置演示推荐作为初始 `state.videos`；后端 `/api/recommendations` 返回空数组时必须覆盖并清空当前卡片，和插件 side panel 的空列表语义保持一致。 |
| v0.3.x available-target pool refill | ✅ | `count_pool_available_candidates_by_source()` 按 `count_pool_candidates()` 同口径统计各平台族的真实可换数量；`count_pool_raw_material_by_source()` 统计 fresh / 非 dislike / 未推荐 / 未看过的 raw material（含 `discovery_candidates` 待评估素材）用于 raw ceiling。补池不再因为 raw/linkable B 站库存达到 300 而停在前端 246 可换，raw trim 也不会在可换未达标时把库存压回 `pool_target_count`。 |
| v0.3.x 统一 discovery 待评估池 | ✅ | 正常来源 ingest 不再直接写 `content_cache` 等推荐层分类；B 站 / XHS / 抖音 / YouTube / X / 知乎 / Reddit / Bangumi / Linux.do / V2EX / 微博 / GitHub / Instagram raw candidates 先进入 `discovery_candidates`，由 discovery pipeline 统一 batch 评估并 admission 到 `content_cache`。`classify_pool_backlog()` 只作为 legacy / recovery 路径处理已在 `content_cache` 中但缺分类的旧行。 |
| 文字来源卡片 + body_text | ✅ | X 推文 / thread、知乎回答 / 文章 / 问题、Reddit post / comment、微博 post 与 GitHub repository 以 `body_text` 进入推荐池；前端在 `content_type` 为文字态或 `cover_url` 为空时渲染**无封面文字卡**（显示正文而非断图），franchise / diversity / MMR 对空 `cover_url` / `duration=0` 容错；推荐解释 / 评估 builder 的 user_prompt 带上 `body_text`，system prompt 仍保持字节静态（prompt-cache 约定） |
| Instagram canonical 候选 | ✅ | Instagram `topic` / `creator` browser-task 归一化为 `post` / `reel` / `carousel`，携带 numeric media id、authoritative `/p/` 或 `/reel/` URL、作者、发布时间和可用封面后进入统一 `discovery_candidates`。推荐层不把加载/曝光当 view，不伪造 aggregate engagement，也不从 liked/saved/following bootstrap 直接生成推荐候选；来源默认关闭时不会占用平台 share。 |
| X append 文字形态保持 | ✅ | `append_recommendations()` 从 discovery pool row 还原候选时保留 `content_type/body_text`，避免 X tweet 在续页链路退回默认 `video` 并丢正文；真实浏览器 E2E 覆盖 PC Web、移动 Web 与扩展 side panel |
| Canonical 保存身份 | ✅ | 推荐、append 与 delight 输出保留同一个 `item_key/source_platform/content_id/content_url/content_type`；插件、桌面和移动保存按钮把这五项交给平台中立 `/api/saved/*`。本地保存失败才回滚按钮；平台同步失败保留本地已保存态并展示逐项状态。 |
| v0.3.91 新兴趣放大保护 | ✅ | 新确认兴趣会生成 amplification key，`PoolCurator` 用最近 24h 推荐历史计算滚动占比，超过 25% 的方向会被降权；最终批量选择还会硬限制同一新方向最多 `max(1, floor(limit * 0.25))` 条，避免刚确认的兴趣短期刷屏 |
| v0.3.91 推荐读取索引 | ✅ | `recommendations(created_at, id)`、`recommendations(bvid)`、`events(event_type, id)`、`seen_items(source_platform, content_id)` 与 `content_cache(content_id)` 在数据库初始化时自动创建索引；推荐列表 / activity feed、候选池 `NOT EXISTS` 历史排除和已看账本读取不再退化为事件全表扫描。 |
| 推荐池与首页分数准入 | 已实现 | 推荐池、经典首页与预览共用策略门槛。精确的 `explore` 按 `0.58` 复核，普通来源按 `[discovery].admission_min_score` 复核。保留历史 `suppressed_low_score` 屏蔽标记。 |
| v0.3.74 recommendation JSON 容错统一 | ✅ | `RecommendationEngine` 的内容分类、单条表达和批量表达解析都改用 `llm.json_utils`。MiMo / OpenAI-compatible provider 返回 object wrapper、fenced JSON、JSONL、schema echo、pretty-printed singleton object 或 malformed `{ [ ... ] }` 时会优先提取满足字段 predicate 的真实结果；单候选推荐词请求不再因模型返回合法多行 root object 而误判 `ExpressionBatchMalformed`。Delight 预计算当前复用 Evo 结果，不再走独立 batch scorer |
| v0.3.81 批量结果按内容 ID 绑定 | ✅ | 批量推荐文案在 `bvid` 字段发送本批短编号，旧池内容补分类沿用站点编号。按编号写回乱序和部分结果。缺少编号的多条文案不按位置绑定，后台仅在原预算内补缺。 |
| 批量文案遇到限流 | 已实现 | 先按并发数保留首批。任一任务遇到限流、预算耗尽、超时、连接或服务故障、鉴权失败或无可用服务时，当轮不再领取下一批或重发缺项。已开始的请求可以完成，成功条目仍写入并计入总进度。 |
| 批量文案错位与重复防护 | 已实现 | 多条结果要有可匹配的编号。位置匹配仅用于单条请求与单条回答。同一次响应里的重复文案全部拒收。后台拆批重试时，也拒收已判重或已为另一张卡写入的相同句子。其他合格条目照常写入。 |
| v0.3.x 负反馈表达避让 | ✅ | `_recommendation_profile_summary()` 会把 `preferences.disliked_topics` 带入推荐画像摘要；单条和批量推荐表达 prompt 都要求避开这些主题 / 话术模式，候选明显命中时只能保守说明差异化理由，不得热情背书或把避雷项包装成用户偏好 |
| 排除后补位 | ✅ | 经典推荐首页、追加与换一批的候选被本次排除项或避雷项挡住时，在原读事务内先排除再取每类前三。没有替代项才沿用短语全命中时的兜底。 |
| 日期与补写 | ✅ | B 站严格日期范围内的可用卡优先获得文案。超出范围或没有日期的卡片暂缓，软偏好与其他站点沿用既有策略。 |
| 主题与补写 | ✅ | 可用主题优先取得文案预算。按当前避雷表完全匹配结构化主题，普通短类别词不会屏蔽仅在标题中提及它的内容。 |
| 用户避雷后补位 | ✅ | 设有补写目标时，先排除精确避雷项。如有替代内容，暂缓标题、正文、作者、标签等命中避雷短语的卡片，按差额补写。 |
| 避雷短语匹配 | ✅ | 遍历候选时复用规范化词表，逐字段区分主题和正文。短语不会跨标题、正文或多个标签拼接命中。 |
| 推荐通知 | ✅ | `notifications.select_pending_notification()` 统一读取和转换单张候选，始终排除精确主题和短语命中。 |
| v0.3.x 推荐出口避雷兜底 | ✅ | `serve()` 从 discovery pool 读出候选后，会按当前 `profile.preferences.disliked_topics` 再做一次过滤：`topic_key/topic_group/pool_topic_label` 精确命中始终硬丢弃，标题、标签、简介、作者名和短正文包含 dislike term 时用于覆盖异步清池尚未完成或清池失败的窗口。若自然语言子串过滤把整个 serve 窗口杀空，则只对该窗口降级为精确 topic 硬禁用并记录 WARNING，避免“视频/内容”等泛化画像项让推荐永久为空；只要模糊过滤仍留下任一候选，原硬过滤行为完全不变。**2026-11-04 起加粒度闸**：子串匹配只对「短语级」避雷词生效（≥4 字符或带「的/类/内容/教程/标题…」等限定词），2–3 字的裸类别词（科普 / 崩坏 / 综艺）只按结构化 topic 字段精确匹配——此前一条标题就叫《科普》的视频被点踩一次，就删掉了 198 条缓存行，其中包括同一画像仍标为兴趣的天文科普。 |
| v0.3.x dislike 即时输出一致性 | ✅ | 单卡 dislike 继续同步标记 processed；已确认主题写入后，历史推荐、1 秒 API snapshot、reshuffle/append、OpenClaw fallback/新生成结果和主动通知都会在最终边界读取最新 effective dislikes。snapshot 命中同时要求 dislike digest 一致；多卡模糊全灭沿用 exact-safe 恢复，单条 push 禁止恢复。普通 dislike 不阻断 discovery 搜索，异步语义清池只优化库存。 |
| v0.3.x 画像输入上限放宽 | ✅ | `_recommendation_profile_summary()` 兴趣 tag 上限 10 → 30 → 64 → 256 且按 weight 降序排序后截断；`disliked_topics` 5 → 16 → 64 → 128（与存储上限对齐，避雷项不再截断）；`_select_relevant_interests()` 的 embedding 候选池按 weight 排序取前 256（与画像兴趣上限对齐，让头部之外的小众兴趣在语义最匹配时也能被选中；`top_k=5` 不变，故注入 prompt 的数量不变；fallback「top-K by weight」语义与实现一致） |
| v0.3.x 文案 / delight 候选 description 对齐 | ✅ | 推荐重评估和批量文案表达的候选 `description` 截断统一对齐到 400 字符（此前 200 / 300 / 280 混用），与 discovery 评估输入一致，避免中文简介在关键句中途被砍。Delight score 当前复用 Evo 结果，不再单独构造候选评分或 reason prompt；MMR 去重 embedding 文本仍保持 `[:160]/[:200]`（它是缓存 key，不动） |
| v0.3.x 推荐理由时空锚点 | ✅ | 单条实时与批量池文案 prompt 现在把内容 `published_at` / `published_label` 与评估时刻 `evaluated_at`（来自 `DiscoveredContent.temporal_evaluated_at`，不是生成文案时的 wall clock）一起放进 user_prompt；静态 system prompt 新增规则，只允许对照这两个字段判断新旧，禁止根据标题年份、“最新/今天”等词、模型知识或其它字段推断时效，字段缺失时不得使用时效词或猜测年龄。时间字段位于可变 user payload，系统前缀仍保持字节静态 |
| v0.3.123 推荐画像输入与 discovery 统一 | ✅ | `_recommendation_profile_summary()` 改为直接委托 discovery 的 `build_profile_summary()`，推荐与发现喂给 LLM 的是**同一份**结构化画像；推荐侧因此补齐了之前缺的字段（`values` / `cognitive_style` / `motivational_drivers` / `current_phase` / `life_stage` / `source_platform_mix` / `recent_awareness` / `mbti` / `interest_domains` 等），并随统一一起不再带 `personality_portrait` 总结。`include_active_insights` 形参移除（统一输入恒含 active_insights）；embedding 选出的相关兴趣经 `interests=` 透传 |
| v0.3.144+ 推荐画像上下文缓存前缀保护 | ✅ | 批量池文案、单条实时文案和 legacy/recovery 分类 prompt 已经携带结构化画像；调用 `LLMService.complete_structured_task()` 时会在支持路径上设置 `inject_core_memory=False`。v0.3.147+ 起这些画像 prompt 还会复用共享 `profile_prompt_layers()`：稳定 core / interests 层放前，recent 层放后，并用 `PromptLayerRenderCache` 只替换发生变化的层。Delight score 预计算不再单独调用 LLM |
| v0.3.144 推荐理由双 worker + 默认 30 | ✅ | `_drain_expression_copy()` 不再对所有待生成 batch 一次性 `gather`，而是默认 batch_size=30、用 2 个 worker 顺序领取 batch；真实 provider 并发测试显示 45 条推荐文案偶发 JSON 解析失败，因此推荐理由保持保守批量；批量解析失败会在当前 worker 内先拆半重试，半批仍失败才退到单条兜底；`_expression_lock` 仍串行化多入口，热重载 / shutdown 的 `CancelledError` 不会被当作普通 batch 失败吞掉 |
| v0.3.x demand-driven copy-ready 水位 | ✅ | `count_pool_readiness()` 区分可服务 `available`、已完成正式文案的 `copy_ready`、全部待文案 `admitted_pending_copy`，以及补齐后能进入 topic 展示窗口的 `admitted_pending_available`。正数 `scheduler.copy_ready_target_count` 同时补 `copy_ready` 水位缺口和 `pool_target_count - available` 中已有 eligible 素材可兑现的缺口，领取时 eligible topic 优先；这样 90 条 copy 水位不会在公开可换仍低于 300 时让表达与评估协调器同时休眠，也不会为已饱和 topic 排空深层 backlog。API RuntimeContext、CLI `_build_recommendation_engine()` 与 OpenClaw bootstrap 同时注入钳制后的 copy 水位和公开库存目标；设为 `0` 明确回滚到 legacy drain-all。 |
| v0.3.154 推荐 prompt diet | 🧪 | `_recommendation_profile_summary()` 现在是推荐表达与 legacy 分类的单一画像入口：先 `build_profile_summary()`，再应用 discovery 共享的 `compact_content_prompt_profile_summary()`（20 条核心上下文、48 个兴趣、32 个兴趣域 × 每域 16 个 specifics、12 条近期语境，避雷项不裁剪）。单条表达传入的 `interests=` 内容相关兴趣替换仍保留，替换后再统一 compact。96 / 16 在当前画像只节省 `0.67%` 标准请求输入 token 且严格 replay 仍失败，因此按收益验证要求实验性改为 48 / 16；长尾召回从第 49 项开始，最终是否保留取决于新的 100×3 fail-closed replay。`classify_pool_backlog()` 默认 `batch_size=30`。原定 200+100 `body_text` 截断被 Reddit 100×3 质量门否决，legacy/recovery 分类与 single/batch expression 均恢复完整正文 |
| v0.3.x XHS 自发布内容过滤 | ✅ | `get_pool_candidates` / `count_pool_candidates` / `count_pool_readiness` 及后台整理查询（evaluation / copy / delight）在 SQL 层排除已知的自发布小红书行；`_purge_self_authored_pool_items` 同时匹配 `up_name` 和 `author_name`；self_info 首次到达或变更时立即 purge 已入池内容。`RecommendationEngine` 通过 `xhs_self_info_provider` 回调从 runtime state 获取 nickname，`Database` 保持纯存储层不直接读 runtime state |
| v0.3.x serve 平台保底 | ✅ | `serve()` 装载 top-40 relevance 窗口后、排除过滤前调用 `_apply_platform_floor()`：按 `list_servable_pool_platforms()` 找出窗口内缺席但仍可服务的平台，对每个用 `get_pool_candidates_for_platform(platform, limit=5)` 补拉并按 bvid 去重扩窗（补货时记一行 INFO），避免会话早期 top-40 全是 B站 而知乎 / 小红书 / 抖音标签页长时间空置；下游 MMR / 多样化不变。单平台池（纯 B站 安装）直接跳过，行为零变化 |
### Visual prewarm API

`RecommendationEngine` 构造器接收 `keyframe_fetch_limit`、`danmaku_fetch_limit` 和
`danmaku_max_chars`；`prewarm_pool_keyframes()` / `prewarm_pool_danmaku()` 使用这些边界，
并让 transient fetch / parse / embed failure 保持 retryable。`rebuild_visual_profile()` 在
`visual_profile_enabled` 或 `keyframe_enabled` 任一开启且多模态可用时构建共享质心；P1
cover bonus 仍由前者单独控制。

## 公开 API

`recommendation_server.main()` 通过 `runtime.api_server.run_api_service` 启动，继续传入 `proxy_headers=False`。端口、Unix 套接字和 HTTP 契约不变。

`RecommendationEngine.prewarm_supergroup_embeddings()` 保持计数接口。各标签单独生成含样本的输入。归组排除无效向量和不同标签间完全重合的坐标，其他标签沿用原相似度、前缀规则和规范名称选择。只把有效映射用于内存和数据库归组。未追溯拆分以前的合并记录。

`serve()` 与换批在选满至少 5 张且整批缺少可识别的观看风格时，会尝试从现有候选中换入一张易读内容。
按 `scoring_key` 区分跨平台条目，原始相关度和当前排序分与被换卡片的差距均不得超过 0.10。
批首保留，已经达到配额的方向不能再增加。此规则仅约束选满后的补位。

`recommendation.exclusion.partition_disliked_items(items, disliked_topics, fields=...)` 按输入顺序返回未命中项与仅命中短语的项。完全命中结构化主题的记录从两个列表中移除。每批只规范化一次避雷词，结构化主题包括 `topic`、`topic_label`、`topic_key`、`topic_group` 和 `pool_topic_label`。短语还可命中原始及改写后的展示标签、标题、作者、简介、正文和各个标签。JSON 数组按单个标签解码，互不拼接。

`recommendation_dislike_fields(content, topic_label=...)` 提取原卡片的结构化主题和文本。`filter_recommendation_objects(items, disliked_topics)` 对生成后的推荐按原顺序检查，再交给界面转换。两个作者名分别匹配，避免跨字段拼成短语。没有合适候选时允许恢复仅命中短语的卡，精确主题禁用始终生效。

`profile_views.prioritize_automatic_search_terms` 复用第一组结果安排优先级，其余词在后面保持原次序。推荐出口的过滤及空窗回退策略独立生效。

`filter_recommendation_rows(rows, disliked_topics, *, restore_on_total_fuzzy_match=True)` 与推荐引擎共用该判断。整批没有安全候选时，普通列表可以保留仅命中短语的卡片。单条推送传 `False`，禁用这项回退。详见[推荐出口回放](../testing/2026-12-28-recommendation-quality.md#避雷词与原始标签)。

`recommendation.copy_validation.is_model_copy_artifact(value)` 同时检查误填入展示字段的整段模型回答和语气设置。仅当同一字段出现至少两种不同的语气项目且各自取值符合 `soul.tone` 的词表时，才按语气回显处理。

`recommendation.copy_validation.mismatched_copy_indices(items, expressions)` 在本地比较推荐语和每条标题、简介、正文的不同连续四字片段，忽略大小写、空白、标点。本卡有独有片段或作者、主题命中时保留。否则，至少七个不同片段须来自同一张其他卡且为其独有。若还有与本卡共有的片段，须全在该卡中出现，且其独有片段须占推荐语不同片段的六分之一以上。不同卡的证据不累加。命中时整对文案和标签作废。短改写和混入少量错误细节可能无法检出。[回放与限制](../testing/2026-12-28-recommendation-quality.md#文案与原文归属)。

该函数也独立检查明确的开头署名，例如“作者名：正文”。本卡与其他卡作者均已知，署名包含至少四个有效字符，与另一作者全名一致且本卡无相关证据时才拒绝。核对项包括本卡署名、标题、简介、正文和主题。普通句中提及和未署名文案仍按原文核对规则处理。

`serve(expression_mode="realtime")` 回退到该卡的完整既有文案和标签，两者不齐时按已有中性规则处理。`drain_pending_expression_copy()` 在重试时保留原批候选做本地检查，只有缺项进入新提示。有效文案立即写入，单个剩余缺项等待正常下一轮。

`drain_pending_expression_copy()` 和 `precompute_pool_copy()` 仅在同一原始批次内记住已判重或已写入的理由。前者可以用新理由修复，后者不会被后续的重复回复撤销。按文本清理后的完整字符串比较，标签可复用。集合只在本地参与校验，独立批次和下一轮补写各自重新开始。

`drain_pending_expression_copy()` 与 `precompute_pool_copy()` 的批次共享本轮的停止标记。调度器调用时首轮至多并行两批，每批 30 条。临时故障按原类别和最长等待时间返回 `ExpressionCopyTransientError`，鉴权失败与无服务保留原异常类型。两条路径的 `completed` 都累计所有批次的实际进度。下一轮从持久待办重新取数。单纯回复缺项仍按原请求预算修复。

经典模式下，CLI 的 `recommend` 和 API 都在候选选择时使用 `PoolCurator`。独立 CLI 先把来源发布日期偏好写入当前数据库实例，再向排序器传入 B 站偏好。实时文案只为选出的候选生成。参见[命令行验证](../testing/2026-12-28-recommendation-quality.md#命令行推荐)。

`PoolCurator.build_context()`、`build_context_from_rows()` 和两种候选评分方式共享按平台区分的作者反馈。数字 ID 相同且平台一致时减 0.20。双方都缺数字 ID 时，读取 `author_name`，空值再取 `up_name`，忽略大小写和多余空白。匹配仅减 0.015，相当于默认相关性相差 0.05。未知来源、跨站网页、条目目录和匿名占位名不做昵称匹配。保留原有的主题与系列反馈，作者规则不直接过滤内容。参见[回放验证](../testing/2026-12-28-recommendation-quality.md#作者反馈)。

`PoolCurator.build_context_from_rows()` 还会记录同时收到两种相反反馈的大类。该标签若在任何有效反馈中也是细主题，或是那条反馈唯一的标签，则保留原有反馈分。其余冲突大类只看候选的明确细主题。异步评分沿用相同规则，无须为已知冲突额外生成向量。

`PoolCurator.score_candidates()` 与 `score_candidates_async()` 会检查仅展示过一次的获赞或收藏主题。细主题精确相同、双方都有不同于细主题的大类、两个维度都没有多次出现且候选距最高相关性不超过 0.05 时，每个细主题最多一条候选按去掉点赞加分和重复扣分的分数参与竞争。原本的分数若更高则保留。该候选仍受来源、时效和发布日期影响。命中作者、主题或系列的负反馈以及新兴趣超额限制时不放宽。阈值沿用已有的 5 个百分点取舍，见[回放](../testing/2026-12-28-recommendation-quality.md#57--短历史中的点赞和收藏)。

`ScoringContext.with_profile(profile)` 返回新的评分上下文，保留符合归档设置的活跃兴趣名及其中权重在 0.70 至 1.0 的子集。无需模型、向量或数据库请求。没有画像时仍按原有历史与反馈评分。

原前三条的细主题或大类中只要有一项命中活跃兴趣，就保留原排序分数，避免把唯一的探索机会换成另一项熟悉的内容。

只有前两条有互不重叠且近期未出现的明确大类和细主题，第三条也不是探索、已有兴趣或有正向加分的内容时，才考虑一个候选。候选大类须与高权重兴趣同名，在历史中只出现过一次，两次均有独立细主题。候选细主题与近期和前两条不能重复。负反馈、混合大类中的点踩、已重复或超出放大预算均不能靠本规则抬高分数。候选距全池最高相关性至多 0.05，相对前两条中较低者的优势不超过 0.05，且比第三条至少高 0.10。只减免超过 0.10 相关性差值的大类扣分，所得分数仍低于第二条。此处是多样性选批前的评分，MMR、日期与平台约束仍生效。

`RecommendationEngine(..., batch_platform_cap=0)` 接受每十张卡片的同平台软上限，配置入口为 [scheduler.batch_platform_cap](config.md#推荐批次的平台分散待发布)。零值和单平台候选沿用旧选择器。此选项仅影响经典推荐的新批次，Director、历史展示、反馈键、`serve` / `reshuffle` / `append` 的参数与返回结构均保持原样。

`serve()` 和 `serve_with_result()` 的素材加分沿用原公式。只统计有内容编号和封面地址的候选，缓存覆盖率恰好达到 60% 时可参与加分。弹幕要求至少一条已缓存的摘要向量。`precompute_delight_scores()` 在文案齐全、有封面且相关分达到本次加分门槛、低于满分时才首次请求兴趣向量，同轮共用结果。其他卡片照常同步推荐语、标签和原分数。候选图片的后台准备流程不变。

同页的 `serve_with_result()` 两种加分按完整兴趣名共用成功结果。临时表离开本次调用即丢弃，原有向量服务缓存继续生效。单个兴趣的读取异常、空值或无效向量不进入临时表，下一条加分路径可以再次读取。失败日志不包含兴趣名。

`serve()` 和 `serve_with_result()` 只把数值有效、平方和有限且大于零的向量计入素材覆盖。历史视觉偏好按维度核对喜欢与不喜欢的中心向量，每种维度只计算一次正负中心的重叠情况，保留原有加分与扣分。`precompute_delight_scores()` 区分正常未命中和异常结果，只有前者可按原规则补取封面。单条封面异常不影响其他卡片的备货。

`ScoringContext.with_profile()` 仍只给有效的活跃兴趣提供细主题扶持。`serve_with_result()` 与 `precompute_delight_scores()` 先按完整避雷列表筛选兴趣，再取最多八个作为向量匹配目标。全部冲突时保留候选原分，不请求这些兴趣向量。推荐卡片本身的准入检查照常执行。

`serve()` 和 `serve_with_result()` 只收集 B 站视频的有效编号用于弹幕与关键帧。查询弹幕时先按编号去重，命中后的加分仍按平台与内容身份记录。整页没有 B 站视频时跳过这两种查找。

历史视觉偏好与关键帧都按中心向量的实际长度分组。当前维度已知时只使用相同维度，未知时仍可使用唯一可比较的组。`serve_with_result()` 的关键帧路径对每个视频逐帧查缓存，忽略错误和不可比较帧。同一视频若仍有多个可用维度，跳过本次关键帧加减分。每种维度在同次关键帧计算中只比较一遍正负中心，最大相似度和分差门槛不变。

### 推荐文案与补分类

`generate_expression()`、`drain_pending_expression_copy()` 和 `classify_pool_backlog()` 共用已核对冲突的正向列表。实时文案的逐卡兴趣也会清空命中避雷的分类名，保留合适的细分标签及其权重。入参、输出、重试和库存规则不变。

实时文案通过 `content_interest_candidates()` 选择标签，并与发现评分共用 `soul.interest_matching`。两者都优先使用本卡可见的原文明示词。实时文案按向量维度分开匹配，本批相同文本只发起一次向量查询，仅复用成功结果。下一批可重新尝试失败的查询。只配置一个兴趣或未启用向量时不做向量请求。单卡 `generate_expression()` 与实时多卡共用此入口。后台预生成沿用原有画像。

当一张卡或一整批卡的兴趣排名相同时，`profile_interests` 保留已选顺序。分卡的 `related_interests` 也保持该顺序。这样批量合并不会让通用权重较高的旧兴趣挤到内容匹配项前面。

`generate_expression()` 和 `serve(expression_mode="realtime")` 会保留最多五个原文明示兴趣。启用向量匹配且明示词不足三个时，只用通过相似度校验的兴趣补到三个。缺少证据时允许留空。

未配置向量服务、服务暂不可用、兴趣向量维度不兼容时，先在每条内容里做完整短语匹配。同一批只有一部分卡片命中时，未命中的卡片省略 `related_interests`。都无法用向量判断且没有直接命中时，继续共享原来按权重排序的最多五个兴趣。这个回退同样适用于单卡。只配置一个兴趣时无需查询向量。

`generate_expression()` 和 `serve(expression_mode="realtime")` 通过 `content_interest_candidates()` 读取按权重排列的正向提示。开启归档过滤后，旧领域与子兴趣均不进入匹配。命中当前避雷表的兴趣名也从原文、向量和备用提示中排除。原始画像和历史记录保持不变。

生成文案时，`_profile_blocks()` 在计算各层缓存键之前调用 `omit_empty_content_profile_fields()`。从空字段变为已填写时，对应层会重新生成。补分类保留原有画像格式。

`serve(expression_mode="realtime")` 和 `generate_recommendations()` 仍走 `recommendation.expression`。单条请求沿用单条格式，多条按后台已有的 30 条上限分组，复用同批成功的兴趣向量。候选各自保留最相关的五项兴趣和原有顺序。乱序答案按唯一 ID 校验，不能定位、文案重复或服务不可用时复用该条已有的完整文案和标签。缺少完整配对时仅引用标题、作者或主题，不把内部评分理由、推测的用户状态或未见内容当事实。限流、免费组件明确拒绝任务或服务中断后，本轮剩余组沿用各自的已有文案。最终时效检查仍在模型调用之后。实时结果只进入本次推荐历史，后台文案生成仍独立写池。

`classify_pool_backlog()` 按行验证分数，布尔值、非有限值、范围外的数或无法解析的字符串沿用已有的 `classification_failed` 标记与 0.01 占位分。批量文案出现非对象行时仍核对并写入其它候选。

`classify_pool_backlog()` 所用的旧式补分类在回复含 `id` 时也按编号绑定。无法识别的编号以及多个标识无法指向同一条时，相关行沿用分类失败处理。整批都缺少标识且条数吻合时保留原先的顺序兼容。

`generate_expression()` 与批量生成都会在应用后台简介长度上限之前比较完整标题和简介。两者完全相同时只传标题，不改缓存。只要简介和标题不同，就不会基于两者的相似性省略简介。

单条和批量写回同时要求非空字符串 `topic_label`、`expression`。模型先回显空模板再输出结果时，解析器可在同一回复中找到有效答案。批量输出要求使用含 `items` 的 JSON 对象，仍接受直接返回的数组。两种格式都按 ID 核对，即使顺序改变也不按位置猜配。

生成与 `Database.update_pool_copy()` 共用整段回答检测。把完整模型结果塞进单个字段的行不计入生成成功数。`serve()` 对历史池里的此类文案或主题使用已有回退逻辑，不回写原始记录，惊喜候选也不会把这类字段当作展示理由。

`drain_pending_expression_copy(..., max_extra_requests=6)` 的预算在每个原始批次内独立生效，设为 0 时只做首次尝试。已成功的文案不再重发，单条推理耗尽不会取消已排定的其它子批。鉴权失败、限流和取消仍直接传播。

`generate_expression()` 和 `drain_pending_expression_copy()` 的参数与返回值不变。文案请求保留原发布时间和评估时间，缺失时不补当前时间。后台批量简介仍最多 400 字符，正文不截断，零分照常传递。单条和批量共用画像层缓存的紧凑渲染模式。

补分类与发现评分共用 `eval_payload.parse_batch_evaluation_payload()`。完整的编号映射无需重发，重复字段、截断分数或映射编号冲突的行不能作为有效成绩写回。仍按补分类自己的失败标记和批次策略处理。

批量文案用 `r0` 起的短编号，跳过原批中所有已有 `bvid` 与 `content_id`。短编号仅用于这批请求和它的拆分重试，不改变对外 ID、链接、缓存键或推荐历史。重试只发送缺项，但仍按原批核对编号与证据。已完成条目的编号不能重新分配，同一站内编号在拆批后也不能突然变成唯一匹配。只对单条请求的唯一回答容许省略标识。相同候选收到两份回答会被排除。可核对的同批文案照常写入，其余沿用有界拆批或留待后续处理。旧池补分类保留全无 ID 且数量相符时的顺序兼容逻辑。

### 自定义网站归属

`Recommendation.content` 经 `DiscoveredContent.source_id/source_name` 保留网站实例。内部配额和实例定向读取使用实例 ID；公开平台库存、`append` / `reshuffle` 的 `source_platform=web` 则合并旧 Web recipe 与各动态网站，不能把实例 ID 当作公开平台名。内容的 `item_key` 继续用于打开、反馈及保存。`RecommendationOut`、`WatchLaterItem`、`FavoriteItem` 暴露实例显示字段，默认空字符串保持旧来源兼容。

多个来源发现同一个 URL 时，卡片只有一份 canonical 内容，`source_metadata.source_provenance` 保存多个发现来源。首个入库实例持有一份库存额度，后续发现不重复占用来源份额或创建独立反馈；修改来源名称不改变内容键。归档移除后续调度资格，历史推荐和本地保存仍保留。


`DirectorRuntime` 为 controller/composer/repair 注入 `JevContextBudget`；
`CompositionSession.profile_source_digest` 用于计划新鲜度，实际视图仍绑定 `input_digest`。

`RecommendationEngine.load_director_candidates()` 只读准备 topic 分层 shortlist；
`DirectorRuntime` 统一驱动三种模式，由 `DirectorStore` 原子提交，而非借用旧接口的部分入库逻辑。
纯 `PairComposer` 仍返回 tentative 提案；[完整合同](director.md#公共-api)包含持久化与反馈边界。

2026-09-08：公开方法签名、候选窗口和返回协议不变；批次选择内部仅复用同一候选对的精确余弦值，下一批重新计算，完整多样性规则与补满流程保持不变。

`spread_platforms` 的 `embeddings` 可传入原始列表或已准备向量的只读映射。推荐接口仍接收原始列表。复用范围限于一次批次选择，退让到候补区的卡不参与更新。

桌面 Web 的后台恢复、配置应用和状态水合在本地已有推荐卡片时只同步 runtime / 库存，跳过可能触发首屏 `serve()` 补池的 `GET /api/recommendations`；空列表首屏与用户明确手动刷新仍读取推荐快照。该边界不改变 `reshuffle` / `append` 的显式消费契约。

### RecommendationEngine

`serve()`、换批和追加在选片与补位后保留首条。其余位置避开上一条的粗主题，优先展示本批出现次数少的主题，同等条件下保持选片顺序。若某一主题超过剩余位置的一半，先用掉一个该主题的名额才能留足间隔。此步只调整批内顺序，缺少主题的卡片分开处理。可选的平台分散仍在交错后执行。

`serve()`、`reshuffle_recommendations()`、`append_recommendations()` 对入选窗口使用同一算法。部分向量可用时，MMR 取每个候选与已选集合的最大非负余弦相似度 `s`。无有效配对时用当前剩余候选已测到的 `s` 中位数，均无可比向量时惩罚为零。空、零范数、非有限向量或维度不符的配对不作比较。有效且正交的向量保留实测零。分数为 `α × 排序分 − β × 0.25 × 相关性权重 × s`，默认 `α = β = 0.5`，有默认 Curator 时相关性权重为 0.30，直接使用原始相关性时为 1。没有有效向量时仍使用主题与风格约束。此步骤无模型调用。

`await engine.warm_mmr_embeddings(items) -> int` 对有内容的候选预热普通文本向量，返回已有缓存或获取成功的条数。实时兴趣匹配与换一批均取 `item.embedding_text(lookup_cached=...)`。整条内容只含重复标题时，已有向量在原键下复用，缺失时后台按一份标题预热。换一批只查缓存，缺失的候选仍可按文字规则参与。旧版仅按 160 字简介预热的键可能需在下次后台预热时补齐。

`record_feedback(..., event_id=...)` 可接收已写入的反馈事件 ID。CLI 传入该 ID，供存储层区分重试和用户后续选择。直接调用者仍可省略。

```python
from openbiliclaw.recommendation.engine import RecommendationEngine

engine = RecommendationEngine(llm=llm, database=db)
# v0.3.63+: 可选注入 BackgroundTaskRegistry,让 detached 协程
# (precompute_pool_copy 派生的 classify / delight 任务) 在
# config 热重载时被 cancel_all 统一回收。
# engine = RecommendationEngine(llm=llm, database=db, task_registry=ctx.task_registry)
# v0.3.x+: 可选注入 xhs_self_info_provider,在 pool 读取/计数时
# 排除用户自己发布的小红书内容。
# engine = RecommendationEngine(llm=llm, database=db,
#     xhs_self_info_provider=lambda: memory.load_discovery_runtime_state().get("xhs_self_info"))
items = await engine.generate_recommendations(
    discovered=None,
    profile=profile,
    limit=5,
)
```

行为说明：

- 若传入 `discovered`，优先对该批内容排序
- 若未传入 `discovered`，从 `content_cache` 中读取未推荐内容
- 从 `content_cache` 读取时，也会先做一轮来源均衡，避免前排高分缓存把候选窗口压成单一来源
- 从 `content_cache` / discovery pool 取候选时会用持久化 `seen_items` 里的 `source_platform:content_id` 过滤所有已知已看内容；B 站保留 raw BVID 兼容，其他来源不会再因为没有 BVID 而漏过滤，且不受旧版 2000 条事件窗口限制
- 从 discovery pool 进入排序前，会用 `profile.preferences.disliked_topics` 做 serve-time 兜底过滤；API / OpenClaw 在序列化前还会用最新 effective snapshot 复核，覆盖 flat preference 已写但 Soul rebuild 或 in-flight serve 尚未收敛的窗口
- 排序主键先看 `candidate_tier`，再看 `relevance_score`、`last_scored_at/discovered_at`、`view_count`
- 生成结果后会写入 `recommendations` 表，避免下次重复选中
- 每条推荐都会调用 `generate_expression()` 生成 `expression` 和 `topic_label`
- 推荐表达会先从当前画像、偏好摘要、`disliked_topics` 和近期反馈推断 `ToneProfile`，再生成更贴近用户口味且避开长期雷点的“老B友”式文案；内容 `style_key` 只用于决定从人物、场景、信息点或情绪等角度切入，不再把用户语气动态调轻。`[soul] reply_style`（issue #255）非空时会在语气块末尾追加一行 `- 回复风格: <文本>`，由 `RecommendationEngine._reply_style` 同时覆盖单条与批量路径，默认空值 prompt 逐字节不变
- 推荐表达和推荐池分类 prompt 自身已经包含 compact 结构化 profile；`_recommendation_profile_summary()` 是单一收口点，统一应用 `compact_content_prompt_profile_summary()`，单条表达仍先把内容相关兴趣放进摘要再 compact，保护长尾兴趣。`LLMService` 会关闭额外 core memory 注入，画像按 core / life / interests / style / recent 分层渲染以稳定缓存前缀。Delight score 预计算直接复用 Evo 评分；卡片理由必须等待 `pool_expression / pool_topic_label` 完整并同步，绝不展示 evaluator 的内部判断 reason
- 单条与批量表达都会把候选的 `published_at` / `published_label` 和评估时刻 `evaluated_at`（`DiscoveredContent.temporal_evaluated_at`）放进 user_prompt。文案判断时效只能对照这两个字段，不能用标题年份、“最新”字样或模型知识猜测；任一字段缺失时不得声称“最新 / 刚发布 / 近期”，也不得猜年龄。这些字段都在可变 user payload，system prompt 仍保持字节静态
- CLI 展示后会把对应推荐记录标记为 `presented = 1`
- `feedback` 命令会把 `feedback_type` / `feedback_note` / `feedback_at` 写回推荐记录
- 多样性回填会分阶段放宽 `style`、`source`、`topic` 约束，只有候选真的不足时才彻底兜底补满

### RecommendationEngine.reshuffle_recommendations

```python
items = await engine.reshuffle_recommendations(
    profile=profile,
    excluded_bvids=["BV1A", "BV1B"],
    limit=10,
)

# API/runtime 热路径使用同一排序实现，并额外取得提交后库存与分阶段耗时。
result = await engine.reshuffle_recommendations_with_result(
    profile=profile,
    excluded_bvids=["BV1A", "BV1B"],
    limit=10,
)

# 平台定向（PC Web 平台 Tab）：只从该 canonical 平台的候选里选片。
zhihu_only = await engine.reshuffle_recommendations(
    profile=profile,
    excluded_bvids=["BV1A"],
    limit=10,
    source_platform="zhihu",
)
```

行为说明：

- 直接从 `content_cache` discovery pool 里挑选 `fresh` 候选，不等待新一轮 discover 完成
- `excluded_bvids` 是本次换批前仍可见的内容 ID；HTTP 入口接受可选 JSON `{"excluded_bvids": [...]}`，缺省或无 body 时等价于空列表，并会去空白、去重后传入引擎
- 桌面 Web、移动 Web 和扩展 side panel 默认都会提交当前卡片作为排除集；这是换批本身的硬去重语义，不再由用户开关控制
- `source_platform` 是可选 additive 平台作用域，HTTP 入口同名字段接受别名（`xhs` → `xiaohongshu`）并在 Pydantic 边界 canonical 化；未知平台返回 422，绝不静默回退到"全部"或 B 站。省略或空字符串保持旧行为，旧客户端不受影响
- 平台作用域只缩小候选集合：跳过跨平台保底补位，其余排序、多样性、文案读取、推荐历史写入与 shown 消费全部与"全部"路径共用同一实现
- 候选读取窗口会额外加上排除项数量，平台保底补入候选后还会执行一次最终排除，确保旧卡不会被补回新批次
- `*_with_result()` 返回 `ServeResult`；`pool_counts_after` 是无需二次查询即可广播的提交后扣减快照，API 会将另行读取的精确总量/平台库存作为 `pool_status` 随响应返回，并发布精确库存事件
- 过滤掉已展示、已明确反馈和已降级的候选
- 优先按 `candidate_tier`、`relevance_score` 和最近评分时间排序
- 同一批会优先按 `topic_key` 分桶，每个 topic 先出 1 条，再按分数回填
- 同一批还会对 `style_key` 做软均摊，尽量避免连续塞满“深度专注 / 跟做学习 / 快速扫信息”中的某一种观看状态
- 同一批还会对 `source` 做硬上限，避免 `explore` 或 `related_chain` 把 10 条整批刷满；当前 10 条一批时单一来源最多 3 条
- 对刚确认/刚晋升的兴趣方向会应用 amplification guard：同批命中同一 amplification key 的候选最多 `max(1, floor(limit * 0.25))` 条；MMR 路径和非 embedding 多样化路径使用同一硬上限
- 当还没有补齐不同来源时，新的 `search / trending / related_chain` 候选会优先入选，不会先被重复 `style_key` 卡掉
- 如果高分候选前排被同一 `style_key` 占满，回填阶段会放宽风格限流，优先保证整批数量尽量补到请求上限
- 如果候选缺少 `topic_key`，才退回 `tags` 和标题/来源兜底做软限流
- 快路径现在不会现场调用 LLM，也不会再给整批卡片写同一个 fallback topic；只消费 pool 里已经预生成好的 `expression/topic_label`
- 真实引擎路径不再由 API 单独预查库存；`PoolServeSnapshot` 在同一读事务内判断空池并返回 `items=[]`，随后按 30 秒 debounce 触发后台补货。没有 `*_with_result()` 的兼容 adapter 仍使用旧 API 前置短路
- `serve()` 参数不变。支持 `backfill` 的存储适配器收到 `PoolServeBackfill(target, excluded_bvids, disliked_topics)`，按本页所需条数判断缺口。补位时只选尚未出现在窗口中的安全候选，与原候选一起排序。最终仍按最新画像复核。旧签名适配器继续使用原窗口。
- `seen_bvid_matches(bvid, source_platform, seen_bvids)` 只将 BV 裸编号视为 B 站或缺少平台的旧卡别名。`PoolServeBackfill.eligible` 对请求明确指定的 `excluded_bvids` 仍按传入标识排除。
- 经典选卡使用 `sources.identity_keys.author_key()` 比较作者。编号优先，署名只在同一平台内比较。
- `PoolCurator.build_context()` 和选卡快照纳入有时间记录的惊喜卡偏好。两处操作同一内容时只计最新选择。历史页保留普通卡当时的反馈，视觉画像仍按原开关和更新周期读取封面。
- 经典 `serve()` 只返回 SQLite 实际提交的卡。若等待过程中内容被看过或收到直接差评，本次可能少于请求条数，已发出的实时文案请求仍产生用量。
- `drain_pending_expression_copy()` 签名不变。给定写作预算时，按日期筛选后的实际待写项占用名额。取消限制即可重新选出此前跳过的卡片。
- `drain_pending_expression_copy()` 在写作锁内同步独立引擎的画像快照，后台优先使用实时偏好。`recommendation_row_matches_exact()` 接受已规范化的词集合，可在遍历时复用。
- `DislikeMatcher(disliked_topics).match(row)` 以本次遍历的偏好快照判断一条内容，返回 `exact`、`phrase` 或 `None`。精确主题优先于短语。整批分组与逐条读取共用判定。
- `DislikeMatcher.match_topic(label)` 针对一条纯文本主题，核对原词及开头带井号时的别名。限定短语按原词判断，`C#` 末尾的符号保留。省去空卡片字段的规范化。
- 首页和只读预览的分段扫描共用 `DislikeMatcher`。同系列上限按整页累计，继续读取不会另开名额。合适的历史足够时不再触发额外的取画像与推荐流程。
- `select_pending_notification(database, *, disliked_topics, min_confidence=0.82)` 以当前偏好请求一条可用通知。旧适配器只返回一条时对原行做检查，命中即返回空。输出仅包含推荐 ID、内容 ID、标题和推荐理由。
- `count_pending_expression_copy_demand()` 和 `drain_pending_expression_copy()` 分别读取最新的 `PoolCopySnapshot`。持锁补写时根据同一份库存计算差额并选出候选。无补写目标时保留原有按批领取方式，旧适配器仍可沿用独立计数和读取。
- 有其他合适卡片时，短语命中项不产生待办。若库存只剩短语命中，可按原规则补写。短类别词仍只比较结构化主题，临时跳过不改变原记录。
- 若引擎内部发现可用池为 0，或候选被持久化已看账本过滤到 0，会直接返回空数组，跳过 curator scoring、MMR embedding 和推荐历史写入
- 候选读取必须满足统一 admission 分数门：`content_cache.relevance_score >= [discovery].admission_min_score`。API 读取历史推荐时也会过滤 `recommendations.confidence` 低于同一阈值的旧行
- 如果某条候选暂时还没预生成好推荐文案，这两个字段会保持为空，交给前端直接隐藏
- 命中候选后会在 serve DB worker 的同一独立短事务中写入 `recommendations` 并把对应池子项标为 `shown`；只有原子 commit 成功后才调 inventory callback
- `serve()` 和 `serve_with_result()` 仅返回最终写入成功的卡片。内置 SQLite 写入会再次检查严格发布日期，日期不符时保留卡片的备货状态。
- `PublicationDateWindow.contains_value(value, now=...)` 复用发布时间规范化并用闭区间判断，缺失或无效时返回 `False`。`evaluate_publication_preference()` 和存储层使用这一方法。
- API 仅在返回非空新批次时记录一条 `reshuffle` 事件，metadata 保留有界的排除 ID、返回 ID、批次大小与平台作用域；它是中性的批次导航动作，不触发逐内容 `dismiss` 或批量画像负反馈
- API 先用 `ServeResult.pool_counts_after` 发布无需扫描的扣减库存，再在响应关键路径外读取精确 runtime pool 字段并发布收敛快照；其它客户端只同步库存提示，不得因此替换当前推荐列表
- runtime 会把 discovery pool 持续补到 `pool_target_count` 个“真实可换”候选，默认目标现在是 `300`（允许配置到 `600`）；达到目标后停止 discover，等可换数掉回目标以下再补货。raw 素材库存不是 `pool_target_count` 的硬上限：当 topic window、预生成、分类或 XHS token 让 raw 与 available 之间存在折损时，raw 可增长到 `max(pool_target_count * 2, pool_target_count + 120)`，再由 raw ceiling trim 控制成本。补货和 trim 会按 `[scheduler.pool_source_shares]` 做平台级配比：B 站默认为 5，GitHub 等其余十一个 canonical source 默认均为 1，但除 B 站外默认关闭；显式启用某个平台后才会按保存 share 获得配额。少量补货时 discovery 会收缩 LLM 评估窗口，只评估可被当前平台可换缺口和 raw headroom 吸收的过采样候选
- runtime 补货在调用 discovery 前会构建候选池分布 snapshot，把当前来源缺口和饱和方向作为可选上下文传给兼容的 discovery strategy
- pool-aware discovery 只改变上游补货时的 query 软指导和入池前软重排；`reshuffle` 的服务路径、候选过滤、文案 gating、推荐记录写入和多样性选择逻辑保持不变
- `count_pool_candidates()` 是“真实可换”口径，必须与 `get_pool_candidates()` 的 fresh/readiness/viewed/linkability gates 以及默认每 `topic_group` 最多 3 条的候选窗口保持一致；`count_pool_available_candidates_by_source()` 必须与它按来源求和一致。raw ceiling 使用 `count_pool_raw_material_by_source()`，包含 `content_cache` 中未预生成 / 未分类等暂不可换素材，以及 `discovery_candidates` 中 `pending_eval/evaluating/evaluated` 的待评估素材，但排除最近看过和已推荐内容。
- refresh 结束后还会顺手压一轮 `explore` 的高风险相邻子簇，避免制造 / 工艺 / 材料、博弈 / 桌游 / 机制这类方向把剩余可换窗口挤成单一口味

### RecommendationEngine.append_recommendations

```python
items = await engine.append_recommendations(
    profile=profile,
    excluded_bvids=["BV1A", "BV1B"],
    limit=10,
)
```

行为说明：

- 用于 popup 和移动 Web 推荐流的续页，不会清空当前列表
- PC Web 使用同一 `append` 契约并在续页完成后更新平台库存 Tab；若焦点仍停在已经离屏的 Tab，DOM 重绘只恢复键盘焦点而不改变当前滚动位置
- 会先排除前端已经展示过的 `excluded_bvids`
- 若 API 看到 `pool_available_count=0`，会立即返回 `items=[]` 并按 30 秒 debounce 触发一次后台补货；不会读取画像或进入推荐引擎
- 若 `excluded_bvids` 或持久化已看账本把候选清空，引擎直接返回空数组，不执行 curator、MMR embedding 或推荐历史写入
- 仍然走 discovery pool 快路径，不等待新一轮 discover 完成
- 从 pool row 还原 `DiscoveredContent` 时会保留 `item_key/content_type/body_text/content_id/content_url/source_platform`；X tweet / thread 在 append 续页里也必须继续按文字卡渲染
- 同样复用 `topic_key + style_key + source` 的多样性选择逻辑，并只读取 pool 内已预生成好的推荐文案
- 追加命中的内容也会立即写入 `recommendations` 表；池子项的 `shown` 标记与 inventory callback 异步提交
- API 层在 `append` 返回后会发布最新 `refresh.pool_updated` 池子快照，便于其它 surface 更新“还剩几条可换”；正在浏览的列表保持原样，只有用户继续滚动或主动换一批才消费更多候选
- 同样接受可选 `source_platform`；平台定向续页的每一条都必须属于该平台。当平台定向批次不足 `limit` 时，API 复用现有 `request_replenishment(..., force=True)` 唤醒后台补货——只是唤醒既有链路，不在 HTTP 请求内同步跑 discovery，也不承诺本次立即补满

### 平台库存

```python
GET /api/recommendations/platform-availability
→ {"total_available": 37, "by_platform": {"bilibili": 18, "zhihu": 7, "reddit": 0}}
```

行为说明：

- 供 PC Web 平台 Tab 显示"该平台还有几条可立即推荐"，与 `count_pool_candidates()` / `serve()` 完全同口径
- `total_available == sum(by_platform.values())` 由 storage 单次隔离快照保证；"全部" Tab 的数字取自同一份 snapshot 的 `total_available`
- `by_platform` 使用 canonical 平台键。各动态网站库存合并到 `web`，来源实例仍独立记账并在卡片保留 `source_name`；公开平台筛选不接受 `custom_*` 实例 ID。引擎的最终平台检查与库存读取使用相同口径，避免 Web 显示库存却筛选不到内容。
- 零库存平台可省略，前端对已启用但缺失的键显示 `0`
- 读取异常返回可诊断 5xx；前端保留上一次成功值，首次尚未成功读取时显示未知态，不把失败伪装成 `0`
- 该接口是只读的，刷新库存不消费候选池，也不会重载或覆盖已经 append 的推荐卡片

推荐历史、换一批、续页以及 delight 输出共享五字段身份契约：`item_key`、raw `content_id`、`source_platform`、authoritative `content_url`、`content_type`。兼容字段 `bvid` 对 B 站继续暴露 raw BV ID；跨平台关联优先使用 `item_key`。旧 recommendation 只有在 exact storage key 未命中且 raw `content_id` 在 cache 中唯一时才允许 fallback，避免不同平台同裸 ID 被任意串联。

### RecommendationEngine.precompute_pool_copy

```python
count = await engine.precompute_pool_copy(
    profile=profile,
    limit=60,
)
```

行为说明：

- 从 discovery pool 中筛出已具备 `style_key / topic_group`、但还缺 `pool_expression / pool_topic_label` 的 fresh 候选
- 低并发批量调用 `generate_expression()` 的 LLM 主链生成朋友式推荐文案；默认 batch_size=30，默认 2 个 worker 并发处理 batch，避免大 backlog 一次性创建过多 LLM 任务
- 解析批量 LLM 响应时通过共享 JSON helper 接受 `results/items/data/output` 等 wrapper、fenced JSON、JSONL、pretty-printed singleton object 和回显 schema 后的最终结果，但仍要求每条结果具备推荐表达所需字段
- 批量 prompt 会把每条候选的 `bvid/content_id` 交给 LLM；如果响应带回 ID，写库时按 ID 匹配，不信任数组顺序。响应没有 ID 且数量不完整时会降级到单条生成，避免把后续视频的文案整体前移
- 批量池文案与单条表达 prompt 保留完整 `body_text`；200+100 head/tail 方案在真实 Reddit 质量门中造成明显排序与准入回归，不能用 token 节省覆盖内容语义
- 批量表达对每条候选单独带上 `published_at` / `published_label` 与该条自己的评估时刻 `evaluated_at`（同批候选可能在不同轮次完成评估，不能共用一个生成时挂钟）；文案只能据此判断时效，字段缺失时禁止写“最新 / 刚发布 / 近期”，也不得猜年龄
- 批量调用若命中 provider 限流 / cooldown / quota，不会再逐条调用 LLM；这些候选继续保持文案空值，等待下一轮后台预生成
- 批量响应解析失败、缺少可验证 ID 或跨视频文案重复时，当前工作协程只给缺失项安排更小的子批，同层优先。仅余一条异常文案时保持待处理，等下次正常领取，避免再发整份画像。
- 批量文案和推荐池分类调用复用 prompt 内 compact profile，并在兼容的 LLMService 路径上跳过额外 core memory 注入；这些调用还会复用共享画像分层缓存，画像核心 / 兴趣不变时保持前置 prompt block 完全相同。这只改变 token / prompt-cache 形态，不改变排序、入池 gate、评分 rubric 或文案策略。Delight score 预计算已改为零 LLM 的 Evo 结果复用路径
- 批量文案并发由 `_expression_lock + expression_batch_concurrency(default=2)` 控制：多入口不会抢同一批候选，同一次 drain 内也只会有两个文案 batch 同时打 LLM；拆半重试在 worker 内串行执行，不额外创建嵌套并发任务
- `drain_pending_expression_copy()` 的拆批请求发送前按本轮领取量重新读取待办，只保留仍在目标范围内、内容身份及模型可见素材与首轮相同的原卡。继续使用首轮编号、归属检查与总请求预算，无新卡加入。素材变动后可由下一轮重新读取。首轮已发出的请求不受此检查影响。
- 最初一组按 `expression_batch_concurrency` 并发派发。初始并发名额以外的批次也在发送前复核，整批都不需要补写时直接跳过。
- `drain_pending_expression_copy` 用实际写入数汇报进度。每批写入前复查原卡的主题，实时偏好为空时同样有效。对已经失效的原卡，即使返回有效文案也不计入进度、不视为漏答，其余缺失项继续按原规则重试。仅提供 `update_pool_copy` 的外部适配器保留逐条写入语义。
- `copy_ready_target_count > 0` 时，每次 drain 都在 expression lock 内按 `max(copy_ready 水位缺口, min(公开 available 缺口, admitted_pending_available))` 重新钳制领取量，并先领取补齐后能进入 topic 展示窗口的行；只有 copy-ready 水位本身不足时才继续领取深层 backlog。API、CLI 和 OpenClaw 在构造引擎时同时注入钳制后的 copy 水位与 `pool_target_count`。`copy_ready_target_count = 0` 保留旧版排空全部 pending backlog 的显式回滚语义
- 成功后把结果回写到 `content_cache.pool_expression / content_cache.pool_topic_label`
- 生成失败时不会写 profile 级统一 fallback，而是保留空值，交给 popup 隐藏
- runtime refresh 会在补货后自动触发这一步，避免 popup 的“换一批 / 继续追加”现场等待 LLM
- 即使当前没有普通推荐文案要补，runtime 启动时也会走一次 `limit=0` 的预热路径：delight scorer 只领取正式推荐文案已就绪的候选，并把达到门槛的行同步成可推送候选
- v0.3.124+（lever 2b）：文案生成逻辑抽到 copy-only 的 `_drain_expression_copy()`（不 spawn classify / delight，避免递归）；`precompute_pool_copy` 复用它（对外行为不变），而 `_safe_classify_pool_backlog`（detached classify 包装）在 classify 出新条目后会**当场 await 一次 `_drain_expression_copy`**——刚分类好的候选在同一周期就补上文案、立刻可服务，不必等下一个 60s 刷新 tick；共享 `_expression_lock` 串行化两条路径，杜绝重复花 token

### RecommendationEngine.precompute_delight_scores

```python
count = await engine.precompute_delight_scores(
    profile=profile,
    limit=30,
)
```

行为说明：

- 只从 fresh / shown / suppressed 池子里领取 `pool_expression / pool_topic_label` 已同时生成、仍需打分或修复快照的候选；推荐词未完成的行继续只属于 expression-copy backlog，`delight_score / reason / hook` 都保持未进入状态
- 直接复用 Evo 写入的 `relevance_score` 作为 `delight_score`；历史行如果保留了旧版 `delight_score` 标尺，会被重新纳入 backfill 并同步到当前 `relevance_score`
- 正式文案就绪后，所有通过来源准入线的候选均原子同步分数与 `reason/hook`；非当前精选也保留正式快照，后续补位不需要再次生成文案或调用模型
- 存储层只接受与当前 `pool_expression / pool_topic_label` 精确一致的 `delight_reason / delight_hook`，并在同一个条件 UPDATE 中写入分数与快照；文案缺失或读取后发生变化时整次写入失败、留待下轮
- evaluator 的 `relevance_reason`、`topic_group`、`topic_key` 和 `style_key` 都不能成为惊喜状态或展示兜底；历史行里提前写入的 evaluator reason 或过期文案会在正式文案就绪后因快照不一致被重新领取并修正
- 生产发布由 `select_delight_candidates()` / `count_selected_delights()` 委托存储的 `get_ranked_delight_candidates()`，共享完整准入、已读、时效、正式快照、普通推荐历史和最新 effective dislikes；先过滤再确定 `ceil(N * 0.10)` 名额
- 不等待 150 条样本，不以旧版固定 0.75/0.80 底线否决相对排名。`dynamic_delight_threshold()` 只报告当前精选尾分，空池才返回调用者的兼容默认值；明确名额依靠身份集合，不能把尾分当作包含全部同分项的查询条件
- `get_pending_delight()`、pending batch、手动触发、CLI 与候选计数共用同一发布闸门：正式文案两个字段非空，且 `delight_reason / delight_hook` 分别与它们一致；因此既不会收到空字段，也不会收到旧 evaluator reason
- `DelightScorer` 历史独立多信号打分器已经删除；目录评分等信号经 discovery evaluator 影响 Evo relevance，本路径不再额外调用 Delight LLM

### 相对精选与边界（2026-11-11，待发布）

| 剩余合格候选 | 新精选名额 | 行为 |
| --- | --- | --- |
| 0 | 0 | 正常空池；消费事件唤醒既有受预算和退避控制的补货，不重放历史、不放松避雷或准入 |
| 1 / 2 / 10 | 1 | 直接给出当前最好的一条；单条全部进入惊喜时也可通过初始化完成检查 |
| 11 / 149 / 150 / 160 | 2 / 15 / 15 / 16 | 与样本数连续变化，不存在 150 条处的固定底线切换 |
| 同分候选 | 仍为精确名额 | `delight_score / relevance_score / discovered_at / bvid` 稳定排序，最后以唯一键决胜 |
| 消费当前精选 | 重算剩余池 | `view` 排除已读；`dismiss` 写永久 seen ledger；下一次读取直接晋级其余已准备内容 |
| 送达 ACK | 不消费 | 重灌仍可展示；有更高分新内容时可重新排序，旧卡未读状态保留 |
| 未读点赞卡 | 保留已有卡 | 持续占位直到明确消费；已有点赞保留数可超过缩小后名额，非新内容扩额 |
| 缺文案 / 快照不同步 / 过期 / 未准入 / 已普通推荐（未消费点赞例外） | 不参与分母 | 等后台完成对应阶段或新供给；不能靠历史高分抬高门槛 |

普通推荐、库存与整理使用同一精确身份占位；整理事务冻结该集合，避免自身 trim/recovery 写入移动分位线。API、CLI 与 runtime 使用当前集合直接选片，避免“先读尾分、后读候选”期间消费或入池造成的过期边界。旧适配器的显式分数查询仍保留兼容入口。

参考与回归证据见 [定位及验证](../verification/2026-11-11-relative-delight-selection.md)。[真实环境验收](../verification/2026-11-11-delight-live-e2e.md) 使用当前实例副本、真实 TCP HTTP/WebSocket 和 Chrome 验证冷启动、消费、同分限额及自动页面补位；真实来源读取成功，模型新文案生成受上游 429 阻断，自动联网补货尚未判定通过。

### Recommendation

```python
Recommendation(
    content=content,
    recommendation_id=12,
    expression="这条会对上你最近那股想把问题想透的劲头。",
    topic_label="你最近那股想把问题想透的劲头",
    confidence=0.87,
    presented=False,
)
```

当前稳定填充的字段包括：

- `recommendation_id`
- `content`
- `expression`
- `topic_label`
- `confidence`
- `presented`
- `feedback`

其中 `content` 当前稳定可读字段包括：

- `bvid`
- `title`
- `up_name`
- `cover_url`
- `relevance_score`
- `relevance_reason`
- `content_id`
- `content_url`
- `source_platform`
- `rating_score` — 来源目录评分，0 表示未知
- `rating_count` — 参与目录评分的人数，0 表示未知
- `source_rank` — 来源目录排名，0 表示未知；正数按原始序号 `#N` 展示，不使用“万/亿”计数缩写
- `body_text` — 纯文字内容主体（X 推文 / thread、知乎回答 / 文章摘要、Reddit post / comment、微博正文、GitHub repository description + topics）；视频 / 图文源留空
- `content_type` — 内容形态：`video`（默认）/ `note`（小红书）/ `tweet` / `thread`（X）/ `answer` / `article` / `question`（知乎）/ `post` / `comment`（Reddit）/ `subject`（Bangumi）/ `repository`（GitHub）；微博固定使用 `post`

### 文字卡渲染（X / 知乎 / Reddit / 微博 / GitHub / 无封面内容）

X、知乎、Reddit、微博和 GitHub 都可能返回没有封面、主要价值在正文里的候选。推荐卡前端（移动 Web `/m`、桌面 Web `/web`、扩展 side panel）在 `content_type ∈ {tweet, thread, answer, article, question, post, comment, repository}`（或 `cover_url` 为空）时渲染**无封面文字卡**：显示 `body_text` / `title` 主体，而不是断图缩略图。GitHub 卡片不请求媒体代理或原生应用链接。`RecommendationEngine` 的 franchise / diversity / MMR 逻辑对文字内容做容错；LLM user prompt 会带上 `body_text`，system prompt 保持字节静态。

### Recommendation Click API

```http
POST /api/recommendation-click
Content-Type: application/json

{
  "recommendation_id": 42,
  "bvid": "KPoJ7p9iy4Q",
  "content_id": "KPoJ7p9iy4Q",
  "content_url": "https://www.youtube.com/watch?v=KPoJ7p9iy4Q",
  "source_platform": "youtube",
  "title": "A YouTube deep dive"
}
```

行为说明：

- `bvid` 保留为推荐历史兼容字段；非 B 站内容可传同一个跨源 `content_id`
- `content_id / content_url / source_platform` 会进入持久化 click 事件和 `recommendation_click` 强画像信号
- 如果 payload 只传 `recommendation_id`，后端会从推荐记录 join `content_cache` 回填标题、作者、topic、`content_id / content_url / source_platform`
- `content_url` 缺失时，后端只对存在可验证路径的来源构造安全 fallback。GitHub repository 的 authoritative `html_url` 是必填；缺失时该行不可打开，不从数字 ID 猜 owner/name URL。Bangumi 使用 `https://bgm.tv/subject/<id>`，微博使用 `https://m.weibo.cn/detail/<id>`，小红书仍要求已有带 token 的 URL

### Recommendation Feedback

当前推荐记录会持久化以下反馈字段：

- `feedback_type`
- `feedback_note`
- `feedback_at`

推荐反馈会同时写入事件层，供后续偏好和洞察分析消费。
事件沿用推荐候选的真实 `source_platform`；旧推荐记录没有来源字段时兼容回退为
`bilibili`，避免把知乎等跨源反馈误记成 B 站行为。

桌面 Web 的 `like / dislike / dismiss` 使用 10 秒客户端提交屏障：卡片状态立即变化，撤销期间后端还没有写入；倒计时结束或页面离开时才调用 `/api/feedback`，失败则回滚卡片状态。`comment` 必须携带文本并可能产生直接学习语义，因此不进入这条延迟提交路径。

### Unified Feedback Entry

当前支持四种反馈信号：

- `like`
- `dislike`
- `comment`（必须带 `note`）
- `dismiss`（v0.3.89+）：软移除单条推荐，不更新画像也不下调话题/作者权重。`update_recommendation_feedback` 会把 `content_cache.pool_status` 标记为 `feedbacked`，所以同一条候选不会再次进入发现池；前端按 `feedback_type` 非空过滤掉已忽略卡片。`/api/feedback` 不要求 dismiss 携带 `note`；事件层照常上报 `feedback` 事件，但 `inferred_satisfaction` 维持 `unknown` 以避免把单次软忽略误读为话题级负反馈。

统一入口包括：

- CLI：`openbiliclaw feedback <id> <like|dislike|comment|dismiss> [--note ...]`
- API：`POST /api/feedback`
- 插件 popup：卡片上的 `喜欢` / `不喜欢` / `写一句`
- 桌面 Web：推荐卡片底部「喜欢 / 不感兴趣 / 忽略」三连按钮，「忽略」走 `dismiss` 通道
- 移动 Web：推荐卡片反馈与惊喜推荐「喜欢 / 不感兴趣」共用后端反馈语义，惊喜推荐直接写入 `/api/delight/respond`

### Delight Feedback

`POST /api/delight/respond` 支持 `view / like / dislike / chat / dismiss`。`like / chat` 只记录喜欢或对话学习信号，候选保留在队列里；`view`（看看/点开浏览）保留当场卡片的「已打开」展示，但会把候选标记为用户已看（`delight_seen=1`，不重置 4 小时主动推送冷却）——语义对齐推荐池的 `pool_status='shown'`：浏览过的惊喜在下次队列重灌时不再出现；`dislike` 立即移除并记录负偏好；`dismiss` 对应移动、桌面和扩展统一的“× / 看过了，不再推荐”，先把内容 canonical identity 写入 `seen_items`，再置 `delight_seen=1`，因此后续普通推荐与惊喜推荐都硬排除。

正向保留跨重灌生效：`GET /api/delight/pending-batch` 以 `include_liked=True` 和 `include_delivered=True` 调用 `get_delight_candidates`，已点喜欢（`feedback_type='like'`）以及“已推送但用户尚未看过”的候选在 popup 重开 / `delight.refreshed` 重灌后仍保留队列位置，并以 `state="liked"` / `pending` 下发；`view` / `dismiss` / `dislike`（置 `delight_seen=1` 或写 `seen_items`）会让候选退出重灌队列。所有 delight scoring、动态阈值、计数与 pending 查询还统一叠加 `seen_items` guard，外部浏览、点赞、收藏或投币已经进入已看账本的内容不会占据惊喜栏位。WS 主动推送（`get_pending_delight`）、候选计数与 CLI 仍排除已喜欢项，避免把喜欢过的内容当新惊喜重复推送。

图形端把结果提示、动作组和 like 的可访问状态分开投影；`handled` 只保留为 `viewed / rejected` 的兼容终态标记，不再用来隐藏 liked 的动作组：

| `state` | `show_status` | `show_actions` | `like_pressed` | `like_disabled` |
| --- | --- | --- | --- | --- |
| `pending` | 有响应文案时显示 | 是 | 否 | 否 |
| `liked` | 是 | 是 | 是 | 是 |
| `viewed` | 是 | 否 | 否 | 是 |
| `rejected` | 是 | 否 | 否 | 是 |
| `chatted / chatting` | 有响应文案时显示 | 是 | 否 | 否 |

因此本地 like 成功、`pending-batch` 重灌返回 `state="liked"`，以及 `delight.liked` 实时事件都会收敛到同一 UI：状态文案保留，like 仅阻止重复提交，「看看 / 稍后再看 / 收藏 / 不感兴趣 / 聊一聊」仍可继续操作；like POST 失败则恢复未选中状态供重试。

惊喜与普通推荐互斥：被惊喜通道认领的内容（已作为惊喜送达过，或 delight 分数达动态阈值、正式 `pool_expression / pool_topic_label` 已就绪，且 `delight_reason / delight_hook` 已同步为它们的精确快照）会被 `get_pool_candidates` / `count_pool_candidates` 的 servable 闸门排除，普通推荐 serve 与「还有 N 条」计数都不会再出同一条内容。认领不接受可能来自旧版的任意非空 `reason/hook`；尚未生成正式文案或快照尚未同步的行不会被认领，前者仍可进入 expression-copy backlog，后者等待 profile-aware scorer 决定是否进入惊喜。

### 离线检查

`scripts.benchmark_recommendation_quality.run_quality_benchmark()` 异步返回 `QualityReport`。它调用正式的 `serve()`、`reshuffle_recommendations()` 和待展示历史读取接口。样本手工标注与虚构画像的关系，不读取本机用户数据。模型计数器只记录尝试，不发送请求。该工具用于版本间回归检查。

`scripts.benchmark_recommendation_history.replay_history(path)` 同步返回 `HistoryReport`。给定已存在的 SQLite 文件，按 `serve_batch_start_id` 分组。缺少编号时按同秒近似分组，`inferred_windows` 标出近似批数。仅把 3 至 10 条、分数与原记录一致、生成前完成评分且无隐藏项的完整列表用于排名对照。最近 30 条推荐信号和最近 30 个有明确反馈的内容只取生成前可用的记录。未读取当前画像或向量，未调用模型。`opened` 为 24 小时内按推荐编号和 BVID 同时匹配的点击，同一条只计一次。`fresh_strong_top3` 用标签、分差和过去反馈近似，无法判断用户实际兴趣。

`HistoryReport.slots` 计原始合格候选数，`unranked` 单列本次重排未选中的数量。`Positions.total` 包括未选中的卡片上发生的后续操作。首位、前三与新题材指标只计真正有名次的卡。

`replay_history(path)` 的历史信号、反馈和当前候选一起使用 `Database._with_search_topics_on`。旧快照缺失检索台账或必要列时沿用存储主题。无法确认使用时间的搜索词不补入，不改变原库。

`scripts.benchmark_token_inputs.run_recommendation_workload()` 在队列准备完毕后应用日期设置，在评分完成后改变避雷词。`usable` 是已写文案中符合预先标记条件的卡数。`blocked_shown` 是两页中命中预标记日期或避雷限制的卡数。`restored` 计放宽日期后待评的数量。两页合计十张，回放不联系 B 站或模型供应商。

### PoolCurator

`prioritize_batch_alternatives(rows, dislikes)` 处理经典首页与预览的可见卡片。用户点「不感兴趣」后，下次读取可让同批其他内容提前。命中信号限规范化后的相同细主题、同一系列或同平台数字作者 ID。大类和显示名不能单独触发。替代项的置信度可以更高或持平，较低时与每张被越过卡片的差值不得超过 0.02。先保留两组各自顺序，尝试整组调整，若重复增加再尝试逐项移动。批内和全屏都检查细主题和大类的相邻重复与前三重复，不增加任何一项。无反馈、无替代、改票成喜欢都保留原序。

如果上述移动增加了作者或系列重复，保留调整后的首条和所有命中项的位置，仅尝试交换一对相邻、置信度完全相同的替代项。作者间距按平台识别，可用有效显示名补足。交换须减少至少一处新增重复，且相较交换前，批内和全屏的作者、系列、细主题和大类四组指标逐项不增加。没有合适的交换就保留降权结果。

`prioritize_ranked_alternatives(selected, ranked, feedback)` 复用经典选片的近期反馈快照，放在贪心或增量 MMR 的主题交错之后、可选跨平台调整之前。首条固定。第二、三条若命中点踩的具体主题、系列或同平台数字作者 ID，且没有命中喜欢或收藏，才尝试把连续关联项之后的第一张卡提前。替代卡不得关联点踩的主题、系列或作者，混排前须比它越过的每张卡都靠前，原始相关分最多低 0.05。检查前三条和全批相邻的主题、作者与系列重复，允许前三条观看风格更集中。复用预排序与本批名单，在选片线程内执行。

`space_tied_styles(selected, *, score, broad_topic, feedback, embeddings, similarities)` 在经典策展混排中复核同分卡片，位于点踩复核之后和可选跨平台调整之前。只尝试交换同平台、同层、相关分与综合分都相等的第 2、3 条或第 4、5 条。两项都须有确定且不同的风格，不把探索卡后移，不移动关联近期反馈的内容。只消除已有风格重复，不产生新的同风格或关联主题、系列与作者相邻。批内有向量时，新旧外侧相邻关系都须有同维可用向量，逐边保证余弦相似度不升。沿用本批相似度缓存，未引入模型调用。

```python
from openbiliclaw.recommendation.curator import PoolCurator
```

`PoolCurator` 提供推荐侧的独立评分。它从候选池读取 Evaluation Agent 已持久化的语义特征，并按照一套专属权重对每条候选打分。相关性始终保持时间中性；时效分成两层：证据驱动三态 eligibility 负责可展示、待复审与确定过期的生命周期，publication bonus 只负责合格内容之间的优先级。

发布时间偏好由 `PublicationDatePreference` 提供独立覆盖层，按来源配置
（`[sources.<name>].recommendation_date_*`）。`all` 保持旧行为；其它预设或 `custom`
按用户本地自然日解析为包含式 UTC 边界（传入 `datetime` 边界时会先归一化为 `date`，避免与 `date` / ISO 日期混用比较报错）。所有来源共用同一套 discovery 分流：`weight=1`
（严格）时在入库 / LLM 评估前过滤范围外与无法判定发布时间的候选，不消耗评估预算；
`weight<1`（软）时保留候选，不做发布日期硬过滤。

B 站候选池打分保留历史 `weight` 语义：范围外候选的最终分数乘以 `1 - weight`
（默认 `weight=0.5`），`weight=1` 时 `RecommendationEngine` 在 MMR 和最终选择前忽略这些
候选。非 B 站来源的日期偏好只在 discovery 层分流（严格过滤 / 软模式保留），不进入池评分
乘数。候选不会因此从数据库或候选池删除。缺失发布时间在严格模式下视为范围外，软模式下不阻止
入库，不会拿发现时间冒充发布时间。

数据库的有效库存读取也复用严格 eligibility：物理 `content_cache` 行保持不变，`count_pool_candidates()`、
来源配额统计、候选池 fullness 和刷新补货只把当前范围内的 B 站行计入目标。软模式仍把范围外行计入
有效库存，因为它们可以经过乘数降分后服务。

#### ScoringWeights

| 维度 | 权重 |
|------|------|
| `relevance` | 0.30 |
| `freshness` | 0.10 |
| `topic_fatigue` | 0.25 |
| `source_monotony` | 0.0075 |
| `serendipity` | 0.0075 |

`PoolCurator.score_candidates()` 与 `score_candidates_async()` 都按上表取默认值。仅 `explore` 获得探索加分（#90）。当一张卡来自近期反复使用的策略、另一张来自未出现的 `explore` 时，二者的来源分差最多为 0.015，等于默认相关性权重乘以 0.05。题材、时效、反馈和后续多样化仍能独立影响排序。显式传入的 `ScoringWeights` 保留自定义取值。

两个评分入口均取细主题和大类重复度的较大值。若历史不足 20 条，候选大类恰好出现一次，前后两条均有不同于大类的细主题，且本条细主题从未命中近期历史，则只对这一次大类重复用 20 作分母。默认权重下仍扣 0.0625 分。两个细主题相同、缺失、语义匹配，或大类多次出现时继续使用原公式。反馈分、兴趣放大保护和批内分散规则独立生效。

`freshness` 现在表示 publication-time temporal bonus，不再读取 `discovered_at`。只有 `breaking/current/versioned`、有效 `published_at` 且分类置信度至少 `0.60` 的候选参与：半衰期分别为 1 / 14 / 60 天，类别权重为 0.85 / 0.60 / 0.30；置信度 `>=0.80` 使用完整权重，`>=0.60 且 <0.80` 使用半量，低于 0.60 为 0。`evergreen/historical/unknown`、缺失/无效/明显未来时间全部保持中性，不会把发现时间冒充发布时间。

三态 eligibility 与 bonus 共用 `discovery.temporal` 的类别策略、置信门和发布时间解析，避免 admission、排序、serving 三套规则漂移，但两者语义独立。Agent 的 v2 证据组为 `class/confidence/reason + validity_mode/valid_until/scope/evidence/state`；代码拥有 `evaluated_at/next_review_at/policy_version/evidence_complete`。只有置信度 `>=0.80`、整组完整、`scope=core` 且 evidence 可在 Agent 实际看到的 prompt projection 中逐字 grounding 时，已过 `explicit_deadline` 或事件 `expired` / 版本 `superseded` 才返回 `expired`。deadline 证据必须明确写出日期、时刻和时区并与 `valid_until` 完全一致，终态证据必须正向明示“已结束 / 已替代”；日期-only、反向表述、`hook`、低置信、缺字段、未 grounding、无效时钟与不一致的 mode/state 均 fail-neutral，不解析 `temporal_reason` 猜截止日。

年龄曲线只负责“多久再看一次”：`breaking/current/versioned` 分别在评估后 1 / 14 / 60 天进入 `review_due`，不是内容死亡线；明确 deadline 的复核点就是 deadline。旧 v1 `breaking/current` 行跨过原 3 / 60 天窗口时也只进入 `review_due`；`versioned` 另设 120 天准入 TTL（v1 legacy 行按年龄触发复审）。`event_state=active` 与 `version_state=active` 会按类别继续安排复审；`evergreen/historical/unknown`、`scope=hook` 和证据不足内容不因固定年龄被挡。

生命周期卡口覆盖三个时机：Evaluation 完成后、写入 `content_cache` 前先做三态 admission；`review_due` 的 discovery 行重新排队，`expired` 行终态拒绝。已经入池的 `review_due` 内容会进入可逆 `temporal_review_hold`，不能展示、不计库存，并由现有 legacy/recovery evaluator 复审；DB 用 1 / 2 / 4 / 8 / 16 / 24 小时有界租约调度重复失败，完整新证据可恢复 `fresh` 并清零租约，`expired` 才转 `stale`。每次 `PoolServeSnapshot` 前动态收敛状态，最终 recommendation + shown 写事务再复核。Engine 只返回真正原子提交成功的条目，因此内容不会因为“排序低但一直刷”最终漏出。

展示快路径也使用同一资格判断：`GET /api/recommendations` / OpenClaw 读取尚未处理的 recommendation history、未读计数和主动通知候选时，会在最终 `limit` 前排除后来进入 `review_due/expired` 的条目；完整历史查询仍保留这些记录，供行为回顾与审计使用。legacy `content_cache` 补分类会原子持久化完整 temporal 证据组并立即收敛 hold/stale 状态；discovery cached-backfill 只读取仍为 `fresh` 且 disposition 为 `eligible` 的行，并完整往返 temporal 元数据，不能把旧证据洗回 `unknown`。普通 raw 重抓同样不能恢复 hold 或 stale；只有完整的新一轮复审结果能恢复。

每次 Curator 评分还会 best-effort 生成 `temporal-ranking-shadow-v1` 聚合审计：把当前含 bonus 排序与“精确减掉按发布日期 `score_multiplier` 缩放后的本次有效 bonus”的 no-bonus 反事实比较（同步按有效加成判定 `bonus_eligible`），记录 Top 10 / 50 / 100 的 overlap、Jaccard、同位置数，以及按时效类别、来源和年龄桶的进入/退出分布。审计发生在 MMR/多样性选择之前，不改变分数、准入或 serving；写入失败只记 WARNING。持久化内容不含 BVID、内容 ID、标题、作者、URL、query 或画像文本，保留上限为 30 天 / 5,000 轮。

#### 关键数据结构

**FeedbackSignals**：追踪用户反馈信号，包含以下字段：
- `disliked_up_mids` 保留 B 站点踩作者的数字 mid，兼容只传这个字段的调用方。
- `disliked_authors` 保存其他平台的数字作者编号及无编号时的有效显示名，每个键都含平台。
- `disliked_topic_keys` — 被 dislike 的话题键集合；每条反馈同时收集候选的
  `topic_key` 与 `topic_group`
- `disliked_franchises` — 被 dislike 内容所属 franchise / IP 集合，用于同 IP 软降权
- `liked_topic_keys` 保存点赞和收藏内容的 `topic_key` 与 `topic_group`。
- `liked_subjects` 只记录点赞或收藏内容中明确且不同于大类的细主题，用来判断首次后续推荐。
- `mixed_topic_groups` 保存由明确细主题区分的正负反馈共同指向的大类。这些标签仍参与精确命中检查，避免额外的向量调用。

候选评分会在细粒度 `topic_key` 和粗粒度 `topic_group` 两个轴上匹配这些反馈集合。
通常任一轴命中就施加一次对应的软调整，两个轴同时命中仍只调整一次。命中 `mixed_topic_groups` 时只按其余标签的精确匹配调整。

**ScoringContext**：评分时的上下文快照，包含：
- `recent_topic_keys` — 近期已推荐话题键列表
- `recent_sources` — 近期已推荐来源列表
- `newly_confirmed_amplification_keys` — 刚确认兴趣及其 specifics/topic aliases 的归一化键集合
- `over_budget_amplification_keys` — 最近 24h 推荐占比已达到 25% 的新兴趣方向集合
- `feedback` — `FeedbackSignals` 实例

#### 新兴趣 Amplification Guard

兴趣探针确认、profile 页面确认、聊天强确认或短期 buffer 晋升后，推荐层可以把对应 domain / specific 归一化为 `amplification_key`。v1 匹配范围包括：

- 确认兴趣 domain
- 确认兴趣 specifics
- 候选 `topic_group`
- 候选 `topic_key`

职责划分：

- `Database.get_recent_recommendation_signals_since()` 提供最近推荐窗口，优先使用 `presented_at`，旧记录用 `created_at` 兜底。
- `PoolCurator.build_context(newly_confirmed_amplification_keys=..., rolling_window_hours=24)` 计算 24h rolling share，share `>= 0.25` 的 key 进入 `over_budget_amplification_keys` 并在评分中降权。
- `RecommendationEngine._select_diversified_batch()` 和 MMR 选择负责最终硬上限：每个新方向最多 `max(1, floor(limit * 0.25))` 条。Curator 是软降权，最终 selector 是安全阀。

#### 常量

| 常量 | 值 |
|------|----|
| `breaking` temporal bonus | 半衰期 1 天，类别权重 0.85 |
| `current` temporal bonus | 半衰期 14 天，类别权重 0.60 |
| `versioned` temporal bonus | 半衰期 60 天，类别权重 0.30 |
| temporal confidence 分档 | `>=0.80` 全量；`>=0.60 且 <0.80` 半量；其余中性 |
| dislike UP 主惩罚 | 0.20 |
| dislike 话题惩罚 | 0.10 |
| like 话题加成 | 0.05 |
| 候选池低水位阈值 | 50 |

#### 公开 API

```python
# 从当前数据库状态构建评分上下文
# recent_topic_keys、recent_topic_groups、recent_sources 各行对齐，缺失时保留空串。
# 两条主题轴与 disliked_franchises 都折叠多余空白并统一为小写。
context: ScoringContext = curator.build_context()

# 对候选列表评分，返回 scoring_key → rec_score 的映射（不修改输入）
scores: dict[str, float] = curator.score_candidates(candidates, context)

# 供显式选择语义匹配的异步调用方使用，常规首页仍使用上面的同步评分。
semantic_scores = await curator.score_candidates_async(
    candidates, context, embedding_service=service
)

# 聚合比较含 bonus 排序与 no-bonus 反事实；不改变 scores/serving
audit = curator.build_temporal_ranking_shadow_audit(candidates, scores, context)
curator.record_temporal_ranking_shadow_audit(candidates, scores, context)

# 检查候选池健康状态
report: PoolHealthReport = curator.check_pool_health()
```

`score_candidates()` 以叠加覆盖层的形式返回新的分数映射，不会修改传入的候选对象。映射键统一取 `DiscoveredContent.scoring_key`：正常候选使用平台限定的 `item_key`，只有缺少 `item_key` 的旧行才回退到 `bvid`。MMR embedding、封面/视觉画像/关键帧/弹幕加分、跨平台归一化和最终排序使用同一键契约，避免非 B 站空 `bvid` 碰撞，也避免生产端与消费端键不一致而静默丢失信号。`PoolCurator` 的所有方法均不修改输入数据。shadow 的年龄桶固定为 `<=1d / 1-7d / 7-30d / 30-180d / >180d / unknown`，用于与 2026-08 历史回放口径连续比较；它只回答“bonus 改了谁的相对位置”，本身不改变 eligibility 或自动调整硬期限。

## 示例：记忆如何影响推荐结果

继续沿用一个典型场景：

- 用户最近连续看“国际时事深度解读”
- 聊天里多次表达“想把国际新闻背后的结构看明白”
- 对“浅层热点复读”内容给过 `dislike`

### 第一层影响：影响 discovery 的相关性评分

推荐模块本身主要消费的是已经入池的候选内容，但候选在进入推荐排序之前，通常已经在 discovery 阶段拿到了 `relevance_score` 和 `relevance_reason`。

这一分数会受到画像影响，因为 discovery 评分的 LLM prompt 会显式携带结构化 `profile_summary`，同时关闭额外 core memory 注入以避免同一画像重复出现。于是系统更容易把下面这类内容打高分：

- 解释国际事件因果链的长视频
- 结构清晰、信息密度高的深度内容
- 与用户当前高权重兴趣一致的知识类题材

同时，已经形成的 `disliked_topics` 会让浅层、重复、标题党式内容更难获得高分。

### 第二层影响：影响最终排序

进入 `RecommendationEngine` 后，当前稳定排序口径是：

1. `candidate_tier`
2. `relevance_score`
3. `last_scored_at / discovered_at`
4. `view_count`

这意味着记忆对推荐排序的主要作用，不是最后一步临时硬改，而是**先通过画像和偏好改变 `relevance_score`，再由排序器稳定消费这份分数**。

换句话说：

- 如果系统已经记住你最近更偏“国际时事 + 深度解释”，这类内容会在 discovery 阶段先被打高分
- 到 recommendation 阶段，它们会自然排到更前面

### 第三层影响：影响推荐表达方式

推荐文案不是只看内容标题。`generate_expression()` 会结合：

- `SoulProfile`
- 偏好摘要
- `disliked_topics`
- 语气派生层 `ToneProfile`

来决定怎么说这条推荐。

例如在上面的场景里，推荐理由更可能是：

- “这条会对上你最近那股想把问题想透的劲头。”

而不是泛泛地说：

- “这是一条热门国际新闻视频。”

如果候选内容明显命中 `disliked_topics`，prompt 不允许把该避雷项包装成“你一直喜欢这个”。表达层最多保守说明它与已知雷点的差异化理由，避免在已经被用户明确排斥的方向上热情背书。

`classify_pool_backlog()` 对旧版本遗留、人工导入或异常恢复后已经在 `content_cache` 里但尚未分类的内容做 batch 评估时，也会从事件层读取近期 negative exemplars 并作为 `negative_examples` 传给同一个 evaluator prompt，默认 batch size 为 30。正常 XHS / 抖音 / YouTube ingest 现在先进入 `discovery_candidates`，由 discovery pipeline 统一评估后才 admission 到推荐池；这条分类路径保留为 recovery 安全网。

该入口与发现评分共用 `recent_negative_exemplars`。无时区的 SQLite 事件按 UTC 处理，混入带时区的事件时保留其余有效示例。

### 第四层影响：反馈回流到下一轮推荐

当用户对推荐点 `like` / `dislike` / `comment` 时，会同时发生几件事：

1. 更新 `recommendations` 表中的反馈字段
2. 追加一条 `feedback` 事件到事件层
3. 把对应 `content_cache` 项标记为 `feedbacked`
4. 若是 `dislike`，候选池查询会直接把这条内容排除
5. 当新反馈累计到阈值后，再统一触发偏好重分析；主题一旦写入 flat preference，推荐出口立即生效，不等待完整画像重建

所以反馈的影响分成两档：

- **即时影响**：这条不喜欢的卡片同步变为不可操作；已确认主题一落入 flat preference，相关历史/缓存/换批/通知立即按最新快照过滤
- **延迟影响**：单次点踩是否上升为主题 dislike 仍由学习阈值控制；异步 Soul rebuild 和语义清池随后改善 discovery 打分与库存效率

### 一个简化后的因果链

`行为/聊天/反馈` → `事件层` → `偏好更新` → `必要时重建画像` → `discovery relevance_score 变化` → `recommendation 排序变化` → `新反馈继续回流`

## 设计决策

1. **先做排序闭环，再做表达生成**：先确保“选谁”稳定，再讨论“怎么说”
2. **推荐历史在选中时写入**：避免相邻批次重复选择同一内容
3. **表达生成单独落库**：排序和表达拆开，便于失败时降级到 fallback 文案
4. **`presented` 在 CLI 展示后更新**：区分“系统选中”和“用户已经看见”
5. **反馈保留当前状态**：v0.1 只保存当前反馈结果，不额外引入 feedback 历史表
6. **三端走同一反馈语义**：CLI、API 和 popup 都只写入当前反馈状态，并同步追加 `feedback` 事件
7. **先平衡候选，再放宽约束**：优先通过来源均衡和分阶段回填守住一批内容的丰富度，而不是靠最后一步无条件补满
8. **单卡与主题分层**：推荐反馈不会逐条推断整个主题；卡片身份同步隐藏，累计证据确认主题后再立即应用到所有推荐输出，降低误杀
9. **推荐语气跟着用户而不是内容类型变**：表达风格会根据画像和近期反馈推断 `ToneProfile`，但不会因为某条内容是轻聊天、日常或审美浏览就自动把语气调轻；`style_key` 只影响推荐理由的切入角度，避免同一个助手在不同内容之间人格漂移。
10. **缓存候选不能退化成只看播放量**：一旦从 `content_cache` 回读候选，也必须恢复 `relevance_score`、`candidate_tier` 和时间字段，保持与实时发现同一排序标准
11. **候选池先可展示，再做文案增强**：`discover` 入池时就要带 `relevance_reason`，popup “换一批”先秒级从池子里出片，`expression` 只是增强层，不再阻塞展示
12. **同批推荐需要显式做多样性约束**：高分不是唯一目标，排序后仍要对重复 topic/tag 做软限流，避免一批里全是同一类内容
13. **多样性要优先吃稳定 topic_key**：只靠 `tags` 不够稳，推荐层现在会优先使用 discovery 入池时生成的 `topic_key` 做分桶，再退回 `tags`
14. **topic 多样性还不够，要再控风格**：用户体感里的”全是很干很学术”往往不是同一 topic，而是同一种内容风格，所以 `reshuffle` 现在会同时约束 `style_key`
15. **快速换一批也要有说话味道**：快路径可以不等完整 `expression`，但不能直接退化成生硬说明句；当前 fallback 会按 `style_key` 生成更自然的短文案
16. **10 条一批必须加来源硬上限**：批量变大后，单靠 topic/style 还不够；现在 `reshuffle` 会同时控制 `source`，避免整批重新被 `explore` 或 `related_chain` 吞掉
17. **来源补齐优先于风格重复**：如果 `trending` 还没出场，就不该因为它和 `search` 同属 `social_chat` 或 `quick_scan` 而被挡在批次外；先让不同来源进来，再做风格均摊
18. **下游挑得再花，也救不了偏掉的池子**：推荐层的多样性约束只能做第二道保险；真正想让一批内容更丰富，必须让 runtime 在补货时先把各来源补到合理区间
19. **legacy 分类也要消费负反馈样本**：正常来源候选会先进入 `discovery_candidates` 统一评估；如果旧行、人工导入或异常恢复让内容已经在 `content_cache` 里但缺 `style_key/topic_group/relevance_score`，这条补评估路径也必须和 discovery batch evaluator 一样读取 `negative_examples`
20. **分类先于推荐文案**：`precompute_pool_copy` 只处理 `style_key/topic_group` 已补齐的候选。未分类内容应先走 `classify_pool_backlog`，否则文案、topic label 与后续多样性/负反馈口径可能不一致。
21. **新确认兴趣只应被轻推，不应刷屏**：探针确认是用户给出的方向许可，不是 24h 内把同一方向塞满推荐流的理由；滚动预算与同批硬上限必须同时存在，前者降低排序冲动，后者防止最终回填阶段破坏体验。
22. **文案 malformed 只追缺项且严格有界**：默认 API/daemon 路径中，成功响应的唯一 keyed 文案立即落库，缺失/重复成员共用 depth=3、最多六次额外 provider 请求的预算；永久 malformed singleton 保持 copy-pending，不再递归调用单条表达。OpenClaw one-shot 显式将该预算设为零，保留有效 subset 并把缺项留给下一请求。provider transient 原样交给 coordinator，按 15/30/60/120/300 秒退避。
23. **LLM 返回的文本字段必须先验类型再落库**：结构化响应偶尔会把整批结果塞进单个标量字段，`str()` 会把它转成 Python repr，非空校验照样通过，于是脏文案直达用户。所有会持久化的 LLM 文本(推荐文案、`relevance_reason`、`topic_group`)都走 `validated_text_field()` 判类型，非字符串按该项失败处理并 WARNING,不做静默兜底。

## 每日预算耗尽（2026-11-22）

`ExpressionCopyCoordinator` 的批量结果若全部是 `LLMBudgetExhaustedError`（`classify_llm_failure_kind` 返回 `budget_exhausted`），不再当作“零完成”静默吞掉，而是按 transient 抛出 `ExpressionCopyTransientError`，交给 coordinator 的 15/30/60/120/300 秒退避；本地每日上限与 provider 限流共用这条退避，不会在预算已耗尽时继续空转或把失败当成成功。

## 换批与库存一致性（2026-09-07）

`test_recommendation_date_window.py`、`test_recommendation_feed_order.py` 和 `test_feedback_replay_order.py` 分别验证日期窗口、首页及换批排序、延迟反馈。每个用例使用独立项目目录，避免默认数据库和发现运行状态影响回放。

| 已实现能力 | 行为 |
| --- | --- |
| 独立推荐进程中的原子消费 | 全量排序仍在线程中执行；每次从独立 SQLite 连接读当前候选，推荐历史与 shown 标记在一个短事务完成后才返回真实 ID。旧 worker JSON 快照和 outbox 不再参与交互式选取或写入。 |
| 同批库存 | `POST /api/recommendations/{reshuffle,append}` 新增可空 `pool_status`，包含 `pool_available_count`、`platform_available_counts`、`pool_status_version`（读取开始时的 Unix 毫秒数）；总量与来源余量由同一次 canonical 查询得到。读取失败保持卡片成功、返回 null，由客户端有界补读，禁止伪造全零。 |
| 多表面收敛 | 手机 Web、桌面 Web、扩展先应用响应库存并拒绝旧版本覆盖；原生 Flutter 客户端在 OpenBiliClaw-mobile 的配套分支接入。CLI 共用原子消费引擎，无持久库存徽标。 |
| 同批通知 | 本地换批和追加共用 HTTP 响应里的精确库存向订阅者广播。客户端按版本判断新旧，同一请求期间还可能收到引擎提交或补货通知。 |

公开 API：`serve_with_result()` 保持完整排序与缓存文案；`ServeResult.pool_counts_after` 是内部扣减估计，不能替代 HTTP 的精确 `pool_status`。`fast_path` 实验入口已移除。旧 `serve_snapshot_store` / `serve_outbox` 构造参数仅保留兼容，不再绕过提交。`append.has_more` 优先按请求平台的提交后可用量计算；客户端收到空批次仍暂停自动加载，手动可重试。
