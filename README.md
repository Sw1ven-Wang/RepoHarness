# RepoHarness

一个独立运行的 Python Coding Agent：通过可信 Host 管理模型工具调用、隔离执行、上下文与记忆，并用独立验收约束交付和经验复用。

**MIT · Python 3.11+ · 实验性项目 · 版本 1.5.1**

## 评测结果

以下数据来自项目作者此前的对照实验汇总。

| 评测方向 | 实验范围 | 相比对照组的变化 |
| --- | --- | --- |
| 长程上下文压缩（Live Compact） | LC-web20 长程任务 | 对比常规归档压缩通过率提升 30%，上下文问题导致的异常循环减少 6 次，模型调用总数减少 404 次 |
| 长程上下文与记忆管理 | Aider Polyglot 多任务实验 | 成功完成的任务平均每题 Token 消耗降低 32.05% |
| 经验提炼与复用（`skill.bind`） | 三个 SWE 数据集 | 错误数量减少 26.3% |
| 经验泛化与抗过拟合 | 基于四个公开数据集构建的错误分类数据集 | 错误数量减少 29.2%，总 Token 消耗降低 4.2% |

## 技术栈与架构

```text
L0  任务 → 模型/工具循环 → 隔离工作区 → 独立验收 → 交付
                ↓ 执行证据
L1  Episode → 经验/Procedure Draft → 独立验证 → 会话复用或 Release 候选
                ↓ 冻结的实验和反馈
L2  元优化器 → 有界 L1 搜索 → 独立质量与发布门禁
```

- 工具包括文件检索、版本绑定编辑、批量 patch、进程和受控 MCP；副作用由 Host 管理。
- **记忆检索**。CLI 和终端的新任务默认启用 Memory 2.1 词法检索。用 `--memory-profile` 选择自行部署的混合检索和重排模型。
- **长程上下文**。默认启用 Live Compact v2，按预算压缩已完成的工具操作并保留原文引用。用 `/report` 查看最近一次请求使用的记忆条数和压缩情况。[配置与使用](docs/MEMORY.md)
- L1 经验有来源、适用条件、证据引用、撤销与应用回执；草案保存不等于激活。
- `skill.bind` 将抽象能力绑定到当前任务已经读取的文件与验证命令。
- 会话级经验复用与永久 Release 分开；保留独立验证和 G3/G4/G4b 门禁。
- Provider 可选 `scripted`、`openai`、`deepseek`、`anthropic`、`chatgpt-plan`，不按结果自动换模型。

## 安装

使用 `RepoHarness` 命令，Python 导入路径为 `RepoHarness`。

```bash
git clone https://github.com/Sw1ven-Wang/RepoHarness.git
cd RepoHarness
python -m venv .venv
# Linux/macOS: source .venv/bin/activate
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
python -m pip install -e '.[models,dev]'
RepoHarness --help
```

`scripted` 只需核心依赖。使用可选订阅 Provider 时另装 `.[chatgpt]`，按 [Provider 配置](docs/CHATGPT_PROVIDER.md) 独立授权；不会读取或分发别人的登录凭据。

已使用 ChatGPT 登录本机 Codex CLI 时，可单独运行[订阅连通性与 Docker 验收测试](docs/CHATGPT_PROVIDER.md#本机-codex-订阅测试)。这项测试只发送固定的公开练习，消耗订阅额度，离线测试不会自动调用。

本项目提供 Agent/harness 源码，不包含 GPT、DeepSeek 等基础模型权重，也不附带账号、Token 或本机测试数据。少量教学示例和原有单元测试 fixture 保留；SWE-bench 等真实评测数据、Gold Patch、隐藏测试和实验集合须独立准备。

## 隔离与运行

`docker` 需要 Docker 及预先构建、用 digest 固定的任务镜像；配置见 [sandbox 示例](examples/sandbox/README.md)。`native` 需要 Linux root、chroot/setuid 和 libseccomp，适用于独立测试环境。`local` 是诊断模式，不等于可信隔离。模型调用在 Host 发生，凭据必须放在工作区外。

```bash
# 将镜像占位符替换为自己已经构建/拉取的镜像摘要。
RepoHarness --state-root /absolute/path/to/private-state \
  --sandbox docker --image 'YOUR_IMAGE@sha256:YOUR_64_HEX_DIGEST' \
  --provider scripted --script examples/answer.script.json \
  run --workspace /absolute/path/to/task \
  --goal '创建 main.py，提供 answer() 返回42，并验证' \
  --contract examples/answer.contract.json --allow-write --allow-process
```

原目录与 state-root 必须分离。模型说“完成”只会触发检查，不等于已经通过。真实模型使用显式的 Provider/模型 ID；API Key 从 Host 环境变量读取，不写入工作区或源码。用户需自行确认账号能力、可用模型与接口兼容性。

## 终端交互界面

在交互终端运行 `RepoHarness` 或 `repocode`，按提示输入 服务的 Base URL（例如 `https://api.openai.com/v1`），选择 Chat Completions、Responses 或 Anthropic Messages 协议，输入 API Key，再选择或手动输入模型 ID。程序会发送一次所选协议的流式验证请求，验证成功后进入当前目录的工作区。Anthropic 官方服务可填 `https://api.anthropic.com`，选择 `3` 后使用原生 `/v1/messages`。密钥仅在本次进程内使用。离线回放请用 `RepoHarness --provider scripted tui`。使用已配置的模型时，将 Provider 和模型参数放在 `tui` 前面，例如：

```bash
RepoHarness --provider openai --model "$MODEL_ID" tui --workspace /absolute/path/to/task
```

输入目标后可查看流式回复、工具完成事件与 Host 返回的状态。回复结束后可在输入框继续追问，历史和预算持续保留。输入 `/` 浏览命令，↑↓ 选择，Tab 补全，Enter 发送，Alt+Enter 换行。`/diff` 查看当前改动，`/report` 查看状态，`/runs` 列出运行。`/new` 切换到新任务，`/resume ID` 重新选择等待输入的对话或恢复可运行的任务，`/finish` 结束等待中的对话，`/quit` 退出界面。

遇到 `WAITING_APPROVAL` 时，终端会展示工具及请求参数。用 ↑↓ 选择后按 Enter，或输入 `/approve`、`/deny` 决定该次操作。重新打开 TUI 后，可用 `/resume ID` 查看并处理待审批请求。

需要联网检索时，在 OpenAI 启动参数中加 `--web-search`，例如 `RepoHarness --sandbox local --provider openai --model gpt-4o-mini --web-search tui`。Agent 可调用 `web.search` 获取摘要和来源链接。Host 仅向搜索接口传入查询文本；搜索使用同一 API Key 和端点，通过 Responses API 单独调用 `gpt-4.1-mini`，会产生模型和搜索工具费用。搜索用量记录在工具回执中。

对话和网页搜索可分别选服务。配置 `BRAVE_SEARCH_API_KEY` 后，使用 `--search-provider brave` 即可启用 Brave 的网页搜索，返回标题、摘要和来源链接。例如使用已配置的 Anthropic 模型：

```bash
RepoHarness --sandbox local --provider anthropic --model "$MODEL_ID" --search-provider brave tui
```

在 TUI 输入 `/models` 查看服务端模型目录，`/model ID` 和 `/effort high` 设置模型与思考强度；`/effort default` 恢复服务默认值。已有 Run 固定模型配置，切换前先 `/new`。输入 `/permissions ask|write|process|auto` 切换当前任务及本终端后续新任务的写入、进程权限。`auto` 同时允许创建、编辑、补丁和进程执行；已展示的请求仍需处理一次。

单文件创建或编辑的审批界面还支持 `/allow-file`，授权当前 Run 后续写入同一路径。遇到需求不清或重复失败时，交互任务可以暂停并显示具体问题；直接输入答复即可沿用原任务和预算继续。

传入 `tui --contract PATH` 时，每次输入新目标都会按该验收合同启动任务。写入与进程权限分别通过 `--allow-write` 和 `--allow-process` 开启。沙箱、模型、状态目录与现有 CLI 共用配置。

## 开发和验证

```bash
python -m pip install -e '.[dev,chatgpt]'
python scripts/check_distribution.py
# 普通离线开发检查。Windows 的 Linux native 隔离项会跳过。
python -m pytest tests -q -m "not live and not docker_backend"
# 独立 Linux 环境内的完整 native 验证：
sudo .venv/bin/python scripts/validate.py --suite native --timeout-seconds 3000
```

Linux CI 保留完整 native 路径；Docker 和真实模型验证分别记录。发布快照的本地检查见 [开源状态](docs/OPEN_SOURCE_STATUS.md) 和 [贡献说明](CONTRIBUTING.md)。跳过、未执行和通过分别报告，不混算。

## 文档与接入

- [实现与平台边界](docs/IMPLEMENTATION.md) · [可信协议](docs/PROTOCOL.md) · [操作手册](docs/OPERATIONS.md)
- [上下文与记忆管理](docs/MEMORY.md)
- [跨任务累计](docs/multitask-learning.md) · [原生学习衔接](docs/L1-COLLECTION-LEARNING-LINK.md)
- [Procedure 晋升](docs/procedure-promotion.md) · [通用能力绑定](docs/generic-capabilities.md) · [会话经验](docs/session-experience.md)
- [Skill Impact](docs/SKILL_IMPACT.md)
- [SWE-bench Adapter](integrations/swebench/README.md) · [Harbor 接入](integrations/harbor/README.md)
- [持续任务控制器](integrations/continuous_memory/README.md)
- [安全边界](SECURITY.md)

评测接入代码不是附带官方任务环境的一键基准；启动真实实验前仍须准备数据、固定任务镜像、验证评分器和信息隔离。

## License

[MIT](LICENSE)。使用的模型、SDK、数据集与第三方镜像仍分别遵循其自身许可与访问条件。
