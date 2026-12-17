# Discover 分支入池复验

这组验收针对知乎、Reddit、V2EX、Bangumi、GitHub 和微博的 Discover 可靠性，不使用个人浏览器会话。

- 知乎和 Reddit：真实 FastAPI、SQLite、候选评估和推荐引擎都在临时服务上运行。站点回执及模型输出为测试替身。测试让后续分支保持未完成，验证前一分支已出现在 `/api/recommendations/append`，之后由系统 Chromium 实际加载全量 Web 界面并显示对应卡片。另验证同一租约重放不覆盖结果、旧 token 返回 409 和后续失败的 `partial` 结果。
- 微博：SQLite 回归人工放缓作者分支，验证搜索候选在作者分支结束前已进入待评估池、搜索预算只扣实际接收条目，取消作者分支不撤销前批。作者支线仍从前序内容提取原种子。
- 公开 upstream 抽测与模型效果评估分开。V2EX、GitHub 和 Bangumi 抽测只读官方匿名接口；使用确定性模拟评估器和推荐文案生成器，不代表真实模型准确率。追加页、持久化推荐历史、按同系列限额整理后的首页快照是不同观测量。

## 复现

从仓库根目录准备锁定 Python 依赖和 Playwright 支持的 Chromium。设置 `OPENBILICLAW_E2E_CHROMIUM` 可选择本机独立安装的 Chromium 可执行文件；不设置则使用 Playwright 管理的浏览器。

```sh
uv sync --locked --extra dev
uv run playwright install chromium
uv run pytest -q -s tests/test_discover_reliability_e2e.py
uv run pytest -q tests/test_weibo_producer.py tests/test_weibo_contract.py tests/test_weibo_wiring.py
uv run mypy src
(cd extension && npm ci && npm run typecheck && npm run build && npm run verify:assets)
```

Chromium 用例只允许本机临时服务的请求，不打开真实站点。真实 Linux.do 浏览器挑战后恢复仍需用户手动完成原站验证再验收；不在此自动测试内。
