# 2026-12-24 启动/任务/预算故障专项验收

基线：`cdb21eae54d6c46999441c6079583219c18cdee8`；独立工作树、临时数据目录和独立浏览器 profile。没有读取或修改在用账号/数据，没有付费模型请求。受控故障和真实外站响应分别记录。

| 场景 | 测试入口及条件 | 结果 |
| --- | --- | --- |
| B 站正常浏览器 fallback | 实际构建 Chrome MV3 扩展、Uvicorn / SQLite、匿名公开搜索“机械键盘 声音”、渲染页 DOM | 三条真实视频结果、任务 completed、用户行为事件 0；19.75s |
| B 站回执恢复（受控入库故障） | 同一真实匿名关键词；候选写入故障注入；观察 staged receipt 然后关闭整个隔离 Chrome、重启新 profile、正常 poll | 原 canonical 三条保留、最终 completed，恢复无需外站重抓，用户行为事件 0；17.33s |
| 回执重复提交、旧租约成功/失败/partial | 实际 loopback TCP Uvicorn + SQLite，及 HTTP ASGI 受控测试 | 写入故障 HTTP 500 不终结，重试 HTTP 200 入库 1、重复入库 0；三类旧回调均 409，新租约成功 |
| 登录正常与并发 | 实际 loopback TCP Uvicorn、真实 scrypt、12 个并发错误请求；另有不同源 IP、断连故障测试 | 正常登录返回 cookie；最多五次失败/在途额度，同时四个全局 scrypt 槽；锁定后 429，断连不释放仍执行的槽 |
| 金额预算账本故障、恢复、热切 | 两独立 OS 进程共享实际 SQLite 缺表、EXCLUSIVE 写锁、健康库 ¥0.10 在途；已确认免费路径用受控 admission，不发收费请求 | stop 模式可能收费调用故障下拒绝；健康共享预留不超额、释放/解锁后恢复；免费路由准入仍允许；混合链和热切换后实际付费 adapter 被 fence |
| 免费上游真实探测 | 已验证签名的公开 Intel 组件、纯 Qwen3-8B 路由、stop 模式故障账本，不允许 paid fallback | 通过预算准入后实际尝试组件调用，但组件返回 UNAVAILABLE，未取得上游有效响应；不能算真实免费生成验收 |
| 迁移重复导入 | 真实 CLI start/Uvicorn 导出 200、上传 202、停止并重启旧进程，两轮 | SQLite integrity_check=ok、来源 marker 保留、auth epoch 1→2、正式配置锁 inode 不变、临时锁 0、回滚配置/数据副本各 1；重启健康检查约 4.2–4.6s |

浏览器匿名复验命令（显式 opt-in，独立环境）：

```sh
BILI_EXTENSION_E2E=1 pytest -q -s -m integration tests/test_bili_extension_browser_e2e.py
```

日常可复现回归：

```sh
pytest -q tests/test_api_bili_tasks.py tests/test_bili_tasks.py tests/test_api_auth.py \
  tests/test_daily_llm_budget.py tests/test_llm_budget_admission.py \
  tests/test_data_migration_hardening.py tests/test_api_migration.py
cd extension
npm test
npm run typecheck
```

约束：预算是本地估算而非供应商账单硬上限；没有测试付费推理、实体移动设备、真实 Firefox/Safari 站点运行或用户登录态写入。浏览器构建资产检查不等同于每种浏览器的实站验收。
