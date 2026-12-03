# 上下文与记忆管理

RepoHarness 分别管理模型本次可见的上下文和 Host 保存的执行证据。长会话可以压缩模型请求中的已完成操作；需要核实时，Agent 可通过 `artifact.read` 回取授权范围内的原文。

## 长会话增量压缩

启动新会话时用 `RepoHarness --context-compaction live-additive tui` 启用增量投影。Host 将已完成的工具调用组压缩为带来源引用的记录，在请求预算内保留近期上下文。会话固定压缩配置，恢复时沿用同一配置。

## 配置检索记忆

使用 `--memory-profile PATH` 为新任务启用 Memory 2.1。请求发送前，Host 将工具定义、对话、检索结果和预留输出计入 Token 预算。混合检索使用 embedding 模型召回候选，再用 reranker 排序。配置示例列出了模型 revision、编码器镜像摘要和本地模型目录。[检索配置示例](../examples/memory/profile.json)

将示例中的模型路径替换为本机目录，准备对应模型和镜像后，把配置传给 CLI。使用独立记忆配置时，若还需要版本化请求投影，可选择 `--context-compaction live-experimental-v2`；`live-additive` 用于未指定 Memory profile 的会话。恢复任务时需使用与该任务绑定的实现和配置。
