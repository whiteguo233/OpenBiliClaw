# Triage Labels

mattpocock/skills 以五个规范化的 triage 角色来说话。本文件把这些角色映射到本仓库 issue tracker 实际使用的标签字符串。

对本地 markdown tracker 而言，「标签」的实际载体是每个 issue 文件靠近顶部的 `Status:` 行（见 `issue-tracker.md`）。

| mattpocock/skills 中的标签 | 本仓库使用的标签 | 含义                                     |
| -------------------------- | ---------------- | ---------------------------------------- |
| `needs-triage`             | `needs-triage`   | 维护者需要评估这个 issue                 |
| `needs-info`               | `needs-info`     | 等待报告者补充信息                       |
| `ready-for-agent`          | `ready-for-agent`| 已完整规格化，可交给 AFK agent           |
| `ready-for-human`          | `ready-for-human`| 需要人类实现                             |
| `wontfix`                  | `wontfix`        | 不予处理                                 |

当某个 skill 提到某个角色（例如「apply the AFK-ready triage label」）时，使用本表右列对应的标签字符串。

当前使用默认词表，右列等同左列。如需与本仓库已有习惯对齐，直接改右列即可。
