<h1 align="center">RepoHarness</h1>

<p align="center">在终端里改代码，让长任务可以暂停、接续和验收。</p>
<p align="center"><strong>v1.5.1</strong> · Python 3.11+ · <a href="LICENSE">MIT</a> · 实验性</p>
<p align="center"><a href="#快速开始">快速开始</a> · <a href="#工作方式">工作方式</a> · <a href="#评测结果">评测结果</a> · <a href="#终端命令">终端命令</a></p>

RepoHarness 是用 Python 编写的独立 Coding Agent。它在任务副本里读写代码，默认逐次请求你批准文件写入和进程执行。你可以先看差异，再决定是否接受改动。

CLI 和交互终端的新任务默认启用 **Memory 2.1 词法检索**和 **Live Compact v2**。前者找回与当前任务相关的记忆，后者压缩已完成的操作，给后续对话留出空间。中途退出后，可以从会话列表接着做。

在终端中，你可以这样交代任务、检查改动和查看用量。

```text
  ▗▄▄▖     给 CSV 导入补上跳过空行的逻辑，改完先展示差异。
▙ ▌▪▪▐ ▟   /diff
▝▀▙▄▄▟▀▘   /report
```

## 快速开始

准备好 Git、Python 3.11 或更高版本，以及能运行 Linux 容器的 Docker。先克隆项目并创建虚拟环境。

```bash
git clone https://github.com/Sw1ven-Wang/RepoHarness.git
cd RepoHarness
python -m venv .venv
```

按你的系统选择一组命令。安装和拉取镜像需要联网。`doctor` 在本地检查隔离环境，不调用模型。确认输出中的 `probe_passed` 为 `true` 后，再创建一个全新的练习目录并启动终端。

**Windows PowerShell**

```powershell
.\.venv\Scripts\Activate.ps1
python -m pip install -e .
docker pull python:3.13-slim
$image = docker image inspect --format '{{index .RepoDigests 0}}' python:3.13-slim
repocode --sandbox docker --image "$image" doctor
mkdir ../repo-playground
repocode --sandbox docker --image "$image" tui --workspace ../repo-playground
```

<details>
<summary><strong>macOS / Linux（Bash）</strong></summary>

```bash
source .venv/bin/activate
python -m pip install -e .
docker pull python:3.13-slim
image=$(docker image inspect --format '{{index .RepoDigests 0}}' python:3.13-slim)
repocode --sandbox docker --image "$image" doctor
mkdir ../repo-playground
repocode --sandbox docker --image "$image" tui --workspace ../repo-playground
```

</details>

在交互终端按提示填写 Base URL、协议、API Key 和模型。**连接验证会发送一次简短的模型请求，可能产生费用。** 接通后，试着输入下面的任务。

> 创建一个只用 Python 标准库的 count_rows.py，读取 CSV 并统计非空数据行，忽略表头。用包含空行的小样例验证，最后说明如何运行。

看到审批请求时，检查操作内容并输入 `/approve` 或 `/deny`。完成后用 `/diff` 查看副本里的改动。确认无误后，输入 `/save-new count_rows.py` 把这个 UTF-8 新文件保存到练习目录。每次只能导出一个文件，已有的同名文件不会被覆盖。

处理实际项目时，将 `--workspace` 换成项目路径。私有状态默认保存在 `~/.RepoHarness`，请把状态目录和密钥都放在工作区之外。需要第三方依赖时，请事先装入项目镜像。`local` 模式不提供进程隔离。

## 工作方式

| 环节 | 你可以控制什么 |
| --- | --- |
| 记忆检索 | Memory 2.1 默认使用 `lexical_only`，无需下载向量模型。用 `--memory-profile` 指定自定义检索配置。 |
| 长对话 | Live Compact v2（`live-experimental-v2`）默认在历史用量达到可用历史预算的 75% 时触发压缩，目标为 60%。保留用户回合、工具调用与结果的关联以及原文引用。用 `/report` 查看压缩情况和用量。 |
| 改动与执行 | 文件写入和进程执行默认需要批准。用 `/diff` 检查任务副本与原始工作区的差异。 |
| 验收 | 配置验收合同后，宿主程序（Host）独立执行约定的检查。模型的完成说明不能代替检查结果。 |
| 经验复用 | `skill.bind` 将已有经验绑定到当前任务已读取的文件和允许的验证命令，复用仍受任务权限约束。 |

## 评测结果

以下数据来自项目作者此前的分组对照实验。各组的任务、对照条件和统计范围不同，不能直接合并，也不保证在其他项目或模型上复现。

| 评测方向 | 实验范围 | 相比对照组的变化 |
| --- | --- | --- |
| Live Compact 长程上下文压缩 | LC-web20 长程任务，对照为常规归档压缩 | 通过率提升 **30%**，上下文问题导致的异常循环减少 **6 次**，模型调用总数减少 **404 次** |
| 长程上下文与记忆管理 | Aider Polyglot 多任务实验，仅统计成功完成的题目 | 每题平均 Token 消耗降低 **32.05%** |
| 经验提炼与复用（`skill.bind`） | 三个 SWE 数据集 | 错误数量减少 **26.3%** |
| 经验泛化与抗过拟合 | 基于四个公开数据集构建的错误分类数据集 | 错误数量减少 **29.2%**，总 Token 消耗降低 **4.2%** |

## 终端命令

| 命令 | 用途 |
| --- | --- |
| `/diff` | 查看当前任务的文件差异 |
| `/report` | 查看任务状态、上下文和 Token 用量 |
| `/sessions` · `/sessions 1` | 列出会话，再按编号选择会话 |
| `/runs` · `/resume ID` | 查看任务 ID，再用实际 ID 恢复任务 |
| `/save-new count_rows.py` | 将单个新文件导出到工作区根目录 |
| `/approve` · `/deny` | 批准或拒绝当前这一次操作 |
| `/new` | 开始新任务 |
| `/quit` | 退出终端 |

<details>
<summary><strong>模型接入</strong></summary>

可以接入 OpenAI、DeepSeek 或 Anthropic。离线演练可使用 `scripted` 提供预设回复。

使用 ChatGPT 订阅时，在项目根目录激活虚拟环境，再安装可选依赖并登录。RepoHarness 使用独立授权，不复用 Codex 的登录状态。

```bash
python -m pip install -e ".[chatgpt]"
RepoHarness auth login
RepoHarness --provider chatgpt-plan models
repocode --sandbox docker --image "$image" --provider chatgpt-plan --model "替换为可用模型ID" tui --workspace ../repo-playground
```

</details>

## 许可证

[MIT License](LICENSE)
