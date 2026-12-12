# 上下文与记忆管理

RepoHarness 分别管理模型本次可见的上下文和 Host 保存的执行证据。长会话可以压缩模型请求中的已完成操作；需要核实时，Agent 可通过 `artifact.read` 回取授权范围内的原文。

## 新任务默认设置

`RepoHarness run`、`RepoHarness tui`、`repocode` 和 Windows 启动器创建的新任务默认使用 **Memory 2.1** 与 **Live Compact v2**。内置配置使用词法检索（`lexical_only`），无需下载模型。它会先安排系统指令、工具定义、工作状态、历史、预留输出和安全余量，再按排名放入预算允许的记忆。记忆只提供参考，不能替代审批或验收。

| 目标 | 放在 `run` 或 `tui` 前的选项 |
| --- | --- |
| Memory 2.1 与 Live Compact v2 | 省略配置选项 |
| 保留 Memory 2.1，关闭 Live Compact | `--context-compaction legacy` |
| 使用原有 Memory v1 与常规上下文 | `--memory-v1` |
| 使用 Memory v1 增量压缩 | `--context-compaction live-additive` |
| 自定义 Memory 2.1 或压缩参数 | `--memory-profile PATH` 或 `--live-compact-profile PATH` |

Live Compact v2 的命令行名称为 `live-experimental-v2`。默认在历史占可用历史预算的 75% 时尝试压缩，目标为 60%。最近三个工具组和最近三条独立答复保留在历史中。已结束轮次中的成功工具输出可缩成带原文引用的记录。较早的普通文本答复可显示为带原文引用的预览。所有用户消息、原生推理、工具调用 ID 和失败证据仍然保留。

内置配置启用 `preserve_reasoning` 和 `compact_closed_text`。若希望所有模型答复始终逐字保留，给 `--live-compact-profile` 指定内容为 `{"preserve_reasoning": true}` 的 JSON 文件。当前轮过长时，已验证且可回读的成功文件读取结果可在请求中显示为预览。用 `artifact.read` 获取完整内容。压缩不会重写原始消息。若必要内容仍超过预算，任务会报告 `UNCOMPRESSIBLE_REQUIRED_CONTEXT`。

在终端输入 `/report` 查看最近一次请求实际引用的记忆条数、压缩版本和估算节省的历史 Token。压缩版本 0 表示还没有生成压缩记录。默认单次请求上限为 24,000 Token，包含输出预留和安全余量。模型或任务策略可能进一步缩小可用空间。

整项任务另有默认 500,000 Token 的累计预算，包含主调用和辅助调用。缺少完整用量时会保留预估额度。`/report` 将累计预算与模型报告的实际用量分开显示。以“记住：”“更正：”“偏好：”开头的用户消息可能触发一次辅助提取。后续工具调用不会反复提取同一条指令。

恢复会话沿用创建时的配置。自定义记忆配置应再次传入原文件。使用旧实现创建的会话可能因实现摘要不同而只能查看历史。首次升级时，若状态目录中还有未结束的 v1 任务，请先在原版本结束任务，或用新的 `--state-root` 目录。原始会话不会被自动改写。

Python 底层构造器保留原有实验配置。嵌入程序可以显式复用命令行的默认组合。

```python
from RepoHarness.service import (
    RepoHarness, DEFAULT_COMPACTION, default_memory_profile, default_compact_profile,
)

app = RepoHarness(
    state_root, provider, sandbox="docker", image=image,
    memory_profile=default_memory_profile(),
    context_compaction=DEFAULT_COMPACTION,
    live_compact_profile=default_compact_profile(),
)
```

## 配置检索记忆

混合检索使用 embedding 模型召回候选，再用 reranker 排序。[检索配置示例](../examples/memory/profile.json)列出了模型 revision、编码器镜像摘要和本地模型目录。

将示例中的模型路径替换为本机目录，准备对应模型和镜像后，用 `--memory-profile PATH` 指定配置。严格混合模式需要相应的编码器和模型，缺失时会报告错误。
