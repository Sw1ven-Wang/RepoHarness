"""Launch the local TUI without passing credentials on the command line."""
import configparser
import asyncio
from copy import copy
import os
import re
import subprocess
from pathlib import Path
import sys
from urllib.parse import urlsplit

from RepoHarness.cli import dispatch, parser, provider
from RepoHarness.provider_setup import endpoint
from RepoHarness.tui import Terminal


class HostTerminal(Terminal):
    """Publish a requested new HTML through the existing exclusive export."""

    publication = None
    tracked = None
    create_hint = (
        "请直接调用 create 工具提交新文件的完整内容。workspace_write=false 表示"
        "需要逐次审批，仍可提出 create 请求，Host 会暂停并向用户显示 /approve 或 /deny。"
        "不要用 ASK_USER 代替工具审批，不需要开启全局写入或进程权限。"
    )

    async def execute(self, app, run_id):
        if self.tracked and self.tracked.get("run") in (None, run_id):
            self.tracked["run"] = run_id
            app.broker.tracked_file = self.tracked
        plan = self.publication
        if plan and plan["run"] is None:
            plan["run"] = run_id
            folder = app.runtime.workspace(app.runtime.run(run_id)).root
            plan["folder"] = folder
            plan["before"] = {p.name.casefold() for p in folder.iterdir()}
        result = await super().execute(app, run_id)
        if (plan and plan["run"] == run_id and result["state"] == "WAITING_USER"
                and result.get("user_question")):
            plan["question"] = result["user_question"]
            print("保存目标已保留。若模型询问写入权限，输入「启用权限」请求单次审批；/new 取消。")
            return result
        if plan and plan["run"] == run_id and result["state"] != "WAITING_APPROVAL":
            self.publication = None
            if result["state"] == "WAITING_USER" and not result.get("user_question"):
                files = [p for p in plan["folder"].iterdir()
                         if p.name.casefold() not in plan["before"]
                         and re.fullmatch(r"[\w-][\w.-]*\.html", p.name, re.I)
                         and p.is_file() and p.resolve() == p]
                if len(files) == 1:
                    from RepoHarness.util import RepoError
                    try:
                        await self.submit(f'/save-new {files[0].name} "{plan["target"]}"', dispatch)
                    except (RepoError, OSError, ValueError) as exc:
                        print(f"未保存到目标目录（{exc}）。副本仍在 {files[0]}")
                else:
                    print("未找到唯一的新 HTML，未自动保存。用 /where 查看并手动导出。")
            else:
                print("任务尚未正常完成，未自动保存。可用 /where 查看副本。")
        return result

    def destination(self, raw):
        raw = raw.strip()
        for left, right in [('"','"'), ("'","'"), ('“','”'), ('`','`')]:
            if raw.startswith(left) and raw.endswith(right):
                raw = raw[1:-1]
                break
        path = Path(raw)
        if (not path.is_absolute() or raw.startswith(("\\\\", "//"))
                or ".." in path.parts or not raw.isprintable()
                or any(':' in part for part in path.parts[1:])):
            raise ValueError("请填写本机目录的绝对路径。")
        if (path != path.resolve() or not path.is_dir()
                or path.is_relative_to(self.args.state_root.resolve())
                or path.is_relative_to((Path.home() / '.RepoHarness').resolve())):
            raise ValueError("请选择已存在的普通目录，不能使用链接或会话存储目录。")
        return path

    async def submit(self, line, dispatch):
        query = line.strip()
        parts = query.split(maxsplit=2)
        if parts and parts[0] == "/track":
            from RepoHarness.host_transfer import track
            if self.pending_key or self.view_only or len(parts) < 2:
                print("请在可用会话输入 /track 文件绝对路径。")
                return
            self.tracked = track(query.split(maxsplit=1)[1].strip('"'))
            self.tracked["run"] = self.current if self.waiting else None
            print("已选中单个文件，移动或复制仍需审批  " + self.tracked["destination"])
            return
        if parts and parts[0] in {"/new", "/sessions", "/finish", "/resume"}:
            self.tracked = None
        if parts and parts[0] in {"/new", "/sessions", "/deny", "/resume", "/finish"}:
            self.publication = None
        plan = self.publication
        if plan and plan["run"] == self.current and plan.get("question") and not self.pending_key:
            if query in {"启用权限", "启用写入权限", "授权", "允许写入"}:
                print("正在请求创建文件。权限设置保持不变，请核对实际工具审批。")
                plan.pop("question")
                return await super().submit(self.create_hint + "继续原任务：" + plan["goal"], dispatch)
            if not query.startswith("/") and re.search(r"取消|不要|停止|算了|不保存|拒绝|换个任务|^不", query):
                self.publication = None
                print("已取消自动保存。")
                return
        root = str(self.args.workspace.resolve())
        prefix = re.match(r'^"?' + re.escape(root) + r'[\\/]?"?\s+(.+)$', query, re.I)
        if prefix and not self.pending_key and not self.view_only:
            goal = prefix[1]
            if (re.match(r"^(?:请|你|帮我|请帮我)?(?:在(?:该|这个|此|当前)(?:文件夹|目录)[下中里])?(?:创建|生成|新建)", goal)
                    and "html" in goal.lower()
                    and not re.search(r"不要|别|仅|不保存|不导出|不写|不创建|先确认", goal)):
                target = self.destination(root)
                print(f"本次将自动保存单个新 HTML 到 {target}，不会覆盖已有文件。")
                self.publication = {"run": None, "target": target, "goal": goal}
                try:
                    return await super().submit(
                        "在任务副本根目录创建一个新的 HTML，选择未占用的文件名。"
                        "成功后启动器负责保存到指定目录。" + self.create_hint + "用户要求：" + goal, dispatch)
                finally:
                    if not self.pending_key and not (self.publication or {}).get("question"):
                        self.publication = None
        if parts and parts[0] == "/save-new":
            if len(parts) < 2 or not self.current or self.pending_key:
                print("请先选择会话并处理待审批操作。用法  /save-new 文件名 [目录绝对路径]")
                return
            args = copy(self.args)
            args.workspace = self.destination(parts[2] if len(parts) == 3 else str(args.workspace))
            args.command, args.run_id, args.filename = "save-new", self.current, parts[1]
            return await dispatch(args, output=print, terminal=self)
        if query in ("/help", "?"):
            print("查看本机路径  /where [文件名]\n确认导出  /save-new 文件名 [目录绝对路径]")
        where = query == "/where" or query.startswith("/where ")
        locate = re.search(r"(?:地址|路径|文件)(?:在)?(?:哪里|哪儿|哪)|(?:找到|告诉我|查看|显示|给我).{0,8}绝对(?:地址|路径)", query)
        export = re.match(r"^(?:请)?(?:帮我)?(?:将|把|导出|保存)", query) and re.search(r"导出|保存到|保存至", query)
        if not (where or export or (self.current and not query.startswith("/") and locate)):
            return await super().submit(line, dispatch)
        if not self.current:
            print("请先用 /sessions 选择会话。")
            return
        if not re.fullmatch(r"run-[a-f0-9]{32}", self.current):
            print("无法定位当前任务。")
            return
        root = self.args.state_root.resolve() / "workspaces" / self.current
        target = self.args.workspace.resolve()
        if export:
            requested = re.search(r"(?:导出|保存)(?:到|至)\s*(.*)$", query)
            if requested:
                raw = re.sub(r"(?:这个|该)(?:路径|目录|文件夹)[中种里下]?[。！]?$", "", requested[1])
                target = self.destination(raw)
            elif re.search(r"[A-Za-z]:|[/\\]", query):
                print("请使用 /save-new 文件名 目录绝对路径 指定目标。")
                return
        print(f"本机任务目录  {root}\n导出目录  {target}")
        if not root.is_dir() or root.resolve() != root:
            print("任务副本不可用。")
            return
        files = sorted(p for p in root.iterdir()
                       if re.fullmatch(r"[\w-][\w.-]*", p.name)
                       and not p.name.lower().startswith("repocode.local.ini")
                       and p.resolve() == p and p.is_file())
        if where and query != "/where":
            files = [p for p in files if p.name == query.split(maxsplit=1)[1]]
        else:
            named = [p for p in files if p.name in query]
            files = named or sorted(files, key=lambda p: (target / p.name).exists())
        if not files:
            print("没有匹配的根目录文件。可用 /diff 查看改动。")
        if export:
            print("尚未导出。请核对文件和目标，再输入下方完整命令确认。")
        for p in files[:12]:
            print(f"本机文件  {p}\n导出目标  {target / p.name}")
            if (target / p.name).exists():
                print("目标已有同名文件，不会覆盖。")
            elif not self.pending_key:
                suffix = f' "{target}"' if target != self.args.workspace.resolve() else ''
                print(f"确认导出请输入  /save-new {p.name}{suffix}")
        if self.pending_key:
            print("请先处理待审批操作。")
        if len(files) > 12:
            print("仅显示前 12 个文件。用 /where 文件名 查询。")


def launch(argv):
    args = parser().parse_args(argv)
    args.interactive_reconnect = True
    print("用 /where 查看本机路径，用 /save-new 文件名 [目录绝对路径] 确认导出。")
    return asyncio.run(HostTerminal(args).interact(dispatch))


def configure(path):
    config = configparser.ConfigParser(interpolation=None)
    with path.open(encoding="utf-8-sig") as f:
        config.read_file(f)
    opts = config["openai"]
    image = config.get("sandbox", "image", fallback="python@sha256:2d44738ebf4ce5f63b9d9ea871e9c7cfdc0426f7b0c97cac915fd88ded1d86bb")
    if subprocess.run(["docker", "image", "inspect", "--", image],
                      stdout=subprocess.DEVNULL, timeout=20).returncode:
        raise SystemExit("请先启动 Docker Desktop，并确认已安装配置指定的镜像。")
    base = endpoint(opts["base_url"])
    model = opts["model"]
    protocol = opts["protocol"]
    key = opts["api_key"]
    if not key and base == "https://api.openai.com/v1":
        key = os.getenv("OPENAI_TEST-API", "")
    if not key or any(not 33 <= ord(c) <= 126 or c in "\"'" for c in key):
        raise SystemExit("请在 api_key 填写该服务的真实密钥，不加引号。")
    if not model or protocol not in ("responses", "chat-completions"):
        raise SystemExit("请检查 model 和 protocol。")
    proxy = opts["proxy"]
    if proxy:
        url = urlsplit(proxy)
        if url.scheme not in ("http", "https") or not url.hostname or not url.port:
            raise SystemExit("请检查 proxy 地址和端口，或留空使用系统路由。")
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"):
        os.environ.pop(name, None)
    if proxy:
        os.environ["HTTPS_PROXY"] = proxy
        os.environ["NO_PROXY"] = "localhost,127.0.0.1,::1"
    else:
        os.environ["NO_PROXY"] = "*"
    os.environ["OPENAI_API_KEY"] = key
    os.environ["OPENAI_BASE_URL"] = base
    state = Path.home() / ".RepoHarness"
    profile = config.get("sandbox", "state_profile", fallback="default")
    if profile != "default":
        if not profile.isascii() or not profile.replace("-", "").isalnum():
            raise SystemExit("state_profile 仅支持英文字母、数字和横线。")
        state = state / "profiles" / ("profile-" + profile)
    print(f"会话目录：{state}", flush=True)
    workspace = (path.parent / config.get("sandbox", "workspace", fallback=".")).resolve(strict=True)
    if not workspace.is_dir():
        raise SystemExit("workspace 必须是目录。")
    print(f"任务副本来源：{workspace}。用 /save-new 文件名 导出单个新文件。")
    return ["--state-root", str(state), "--sandbox", "docker", "--image", image,
            "--provider", "openai", "--base-url", base, "--model", model,
            "--openai-api", protocol, "--api-key-env", "OPENAI_API_KEY", "tui",
            "--workspace", str(workspace)]


if __name__ == "__main__":
    try:
        args = configure(Path(__file__).resolve().parents[1] / "repocode.local.ini")
        if sys.argv[1:] == ["--check"]:
            provider(parser().parse_args(args))
            print("配置已加载，客户端初始化成功。未发送请求。")
        else:
            sys.exit(launch(args))
    except KeyboardInterrupt:
        sys.exit(130)
    except Exception as exc:
        # INI parsing errors can contain entire lines, including credentials.
        sys.exit(f"启动失败（{type(exc).__name__}），请检查 repocode.local.ini 和虚拟环境。")
