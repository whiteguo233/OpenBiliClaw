# Issue tracker: Local Markdown

本仓库的 issue、spec 和 triage 状态都以 markdown 文件形式保存在 `.scratch/` 下，不依赖任何远程 CLI（`gh` / `glab` 在本仓库不可用，见文末「为什么不是 GitHub / GitLab」）。

## 约定

- 一个特性一个目录：`.scratch/<feature-slug>/`
- spec 为 `.scratch/<feature-slug>/spec.md`
- 实现类 issue 是每个 ticket 一个文件：`.scratch/<feature-slug>/issues/<NN>-<slug>.md`，从 `01` 开始编号，**不使用**单个合并的 tickets 文件
- triage 状态记在每个 issue 文件靠近顶部的 `Status:` 行（角色字符串见 `triage-labels.md`）
- 评论与对话历史追加到文件底部的 `## Comments` 标题下

## 当 skill 说「publish to the issue tracker」

在 `.scratch/<feature-slug>/` 下新建文件（目录不存在则创建）。

## 当 skill 说「fetch the relevant ticket」

读取引用路径的文件。用户通常会直接给出路径或 issue 编号。

## Wayfinding 操作

供 `/wayfinder` 使用。**map** 是一个文件，每个 ticket 对应一个 **child** 文件。

- **Map**：`.scratch/<effort>/map.md`（承载 Notes / Decisions-so-far / Fog 正文）。
- **Child ticket**：`.scratch/<effort>/issues/NN-<slug>.md`，从 `01` 编号，正文放问题本身。`Type:` 行记录 ticket 类型（`research`/`prototype`/`grilling`/`task`）；`Status:` 行记录 `claimed`/`resolved`。
- **Blocking**：靠近顶部写一行 `Blocked by: NN, NN`。当它列出的每个文件都是 `resolved` 时，该 ticket 解除阻塞。
- **Frontier**：扫描 `.scratch/<effort>/issues/`，找出处于打开、未阻塞、未认领状态的文件；编号最小者优先。
- **Claim**：在任何工作开始前写入 `Status: claimed` 并保存。
- **Resolve**：在 `## Answer` 标题下追加答案，写入 `Status: resolved`，然后把上下文指针（要点 + 链接）追加到 `map.md` 的 Decisions-so-far。

## 为什么不是 GitHub / GitLab

选本地 markdown 是为了让 `/to-spec`、`/to-tickets`、`/triage`、`/wayfinder` 不依赖任何远程 CLI 的安装和认证状态，开箱即用。

若之后改为 GitHub 或 GitLab，替换本文件内容即可（`setup-matt-pocock-skills` 的 `issue-tracker-github.md` / `issue-tracker-gitlab.md` 模板可直接取用），并同步更新 `AGENTS.md` 的 `## Agent skills` 段。

## 与 worktree 约定的关系

本仓库要求新功能与 bugfix 必须在 `git worktree add` 出来的独立 worktree 中实现（见 `AGENTS.md`「Worktree 开发约定」）。`.scratch/` 是工作区内的普通目录，会随分支走。如果希望 issue 文件在主工作区和各 worktree 之间共享，可以把 `.scratch/` 加进 `.gitignore`，让它只存在于本地文件系统；否则它会像其他文件一样被提交和分支隔离——当前**未**加入 `.gitignore`。
