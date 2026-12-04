# Domain Docs

本仓库的工程类 skill 在探索代码库时应如何消费领域文档。

布局为**单上下文**（single-context）：仓库根一个 `CONTEXT.md`，加 `docs/adr/`。本仓库无 monorepo 信号（无 `pnpm-workspace.yaml`、`package.json` 无 `workspaces` 字段、无 `packages/*/`），因此不使用多上下文布局。

## 探索之前，先读这些

- **`CONTEXT.md`**（仓库根）
- **`docs/adr/`**：阅读与即将改动的区域相关的 ADR

如果这些文件不存在，**静默继续**。不要指出它们缺失，也不要主动建议创建。`/domain-modeling` skill（经 `/grill-with-docs` 和 `/improve-codebase-architecture` 抵达）会在术语或决策真正被敲定时惰性创建它们。

## 文件结构

```
/
├── CONTEXT.md
├── docs/adr/
│   ├── 0001-<decision-slug>.md
│   └── 0002-<decision-slug>.md
└── src/
```

## 使用词汇表中的术语

当你的输出命名某个领域概念时（issue 标题、重构提案、假设、测试名），使用 `CONTEXT.md` 中定义的术语。不要漂移到词汇表明确避免的同义词。

如果你需要的概念还不在词汇表中，这是一个信号：要么你在发明项目不使用的语言（重新考虑），要么这里存在真实缺口（记下来交给 `/domain-modeling`）。

## 标记 ADR 冲突

如果你的输出与既有 ADR 相矛盾，显式暴露它，而不是静默覆盖：

> _与 ADR-0007（event-sourced orders）相矛盾，但值得重新讨论，因为……_

## 本仓库的既有文档入口

本仓库的架构与模块文档不在 `CONTEXT.md` 体系内，而是既有的 `docs/` 结构，探索时同样应参考：

- `docs/architecture.md`、`docs/architecture-overview.md` —— 分层与模块角色
- `docs/spec.md` §3 —— 系统架构图
- `docs/modules/<module>.md` —— 各模块已实现特性与公开 API
- `docs/profile-usage.md` —— 用户画像序列化的使用约定
- `docs/v0.1-todolist.md` —— 当前开发主线
