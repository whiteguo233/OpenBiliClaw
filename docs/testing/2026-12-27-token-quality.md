# 输入用量与结果校验回放

`scripts/benchmark_token_inputs.py` 在进程内用固定回答替代模型，创建临时画像和 SQLite 候选池。脚本只使用虚构素材，输出每个场景的调用次数、输入字符数、UTF-8 字节数和结果校验计数。默认无需网络、账号或模型。它不会读取已有用户画像或向真实推荐历史写入内容。

## 复现

使用项目开发环境，在仓库根目录运行以下命令。

```bash
python -m scripts.benchmark_token_inputs
pytest -q tests/test_benchmark_token_inputs.py
```

要估算分词数，可在独立的临时目录安装可选工具。首次载入词表可能联网。项目运行时不依赖这个包。以下命令用当前脚本对照分支起点与当前源码，保留临时目录以便核对结果。

```bash
bench_dir="$(mktemp -d)"
git archive 94f40174 src/openbiliclaw | tar -x -C "$bench_dir"
python -m pip install --target "$bench_dir/tools" tiktoken==0.14.0
for encoding in o200k_base cl100k_base; do
    PYTHONPATH="$bench_dir/src:$bench_dir/tools" python scripts/benchmark_token_inputs.py --encoding "$encoding" > "$bench_dir/base-$encoding.json"
    PYTHONPATH="$PWD/src:$bench_dir/tools" python scripts/benchmark_token_inputs.py --encoding "$encoding" > "$bench_dir/head-$encoding.json"
done
printf '%s\n' "$bench_dir"
```

计数以每次调用的系统与用户消息正文顺序拼接后执行 `encode_ordinary`，同一场景累加所有重试。搜索、探索仅渲染一次提示词。未计入聊天模板、供应商额外指令、缓存计价、模型输出和思考 token。固定样本包含长历史和故障注入，合计不能外推实际用户的节省比例。

## 合成场景

| 场景 | 对照方式 | 同时检查的结果 |
| --- | --- | --- |
| portrait | 160 条觉察，每条带 50 个事件引用，96 个假设 | 最新观察和 24 条确认可见，已否定的假设不进入画像证据 |
| chat / probe | 同一份假设清单，分别执行普通聊天与探针学习 | 聊天保留 96 个可引用对象，探针没有结算目标 |
| search / explore | 相同的 60 项兴趣与手动避雷词 | 两种请求均保留避雷词 |
| pool_copy | 5 条跨平台候选的正文与重复简介，按相反顺序应答 | 平台归属正确，正文不重复，文案和标签都对应原卡 |
| live_copy | 前述 5 条候选一次实时取出 | 一次模型请求，5 张卡按原 ID 返回 |
| partial_evaluation | 16 条长正文，首次倒序回复中混入一个空值 | 仅重试缺失的 1 条，16 条评分及对应理由正确 |

脚本验证模型看到了哪些证据、需要多少次请求以及回答如何写回。文案是否自然、推荐排序是否更合口味还需真实模型与用户反馈判断。
