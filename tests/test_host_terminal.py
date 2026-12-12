import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class HostTerminalTest(unittest.TestCase):
    def test_locate_then_confirm_after_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            dest = root / "store"
            dest.mkdir()
            script = root / "script.json"
            script.write_text(json.dumps([
                {"tool_calls": [{"id": "create", "name": "create", "arguments":
                                 {"path": "demo.html", "content": "<svg/>"}}]},
                {"text": "done"}]))
            cmd = [sys.executable, "-X", "utf8", "-c",
                   "import sys; from scripts.start_repocode import launch; sys.exit(launch(sys.argv[1:]))",
                   "--sandbox", "local", "--state-root", str(root / "state"),
                   "--script", str(script), "tui", "--workspace", str(dest), "--allow-write"]
            def run(lines):
                return subprocess.run(cmd, input=lines+"\n/quit\n", capture_output=True,
                                      encoding="utf8", check=True, timeout=30).stdout
            out = run("create\n创建的地址在哪 我看看\n帮我找到绝对地址 我看不到你说的路径\n将成品导出到"+str(dest)+"这个路径种")
            self.assertEqual(out.count("确认导出请输入  /save-new demo.html"), 3, out)
            self.assertFalse((dest / "demo.html").exists())
            custom = root / "导出 目录"
            custom.mkdir()
            switch = "/sessions\n/sessions 1\n"
            confirm = f'/save-new demo.html "{custom}"'
            preview = run(switch + f"将成品导出到{custom}这个路径种")
            self.assertIn(confirm, preview)
            self.assertFalse((custom / "demo.html").exists())
            out = run(switch + "/save-new demo.html ../other\n" + confirm + "\n" + confirm)
            self.assertIn("请填写本机目录的绝对路径", out)
            self.assertIn("FILE_ALREADY_EXISTS", out)
            self.assertEqual((custom / "demo.html").read_bytes(), b"<svg/>")
            self.assertFalse((dest / "demo.html").exists())
            out = run("/sessions\n/sessions 1\n/where demo.html\n/save-new demo.html\n/save-new demo.html")
            self.assertIn("FILE_ALREADY_EXISTS", out)
            self.assertEqual((dest / "demo.html").read_text(), "<svg/>")
            fresh = root / "自动 保存"
            fresh.mkdir()
            cmd[-2:] = [str(fresh)]
            goal = f"{fresh} 你在该文件夹下创建一个鹈鹕骑自行车的html，用svg绘画"
            run(goal + "\n/deny")
            self.assertFalse((fresh / "demo.html").exists())
            out = run(goal + "\n/approve")
            self.assertIn("已导出", out)
            self.assertEqual((fresh / "demo.html").read_bytes(), b"<svg/>")
            asked = root / "追问"
            asked.mkdir()
            cmd[-1] = str(asked)
            replies = json.loads(script.read_text())
            replies.insert(0, {"text": "ASK_USER: 请启用工作区写入权限，可以吗？"})
            script.write_text(json.dumps(replies))
            goal = f"{asked} 你在该文件夹下创建一个鹈鹕骑自行车的html，用svg绘画"
            out = run(goal + "\n启用权限\n/deny")
            self.assertIn("WAITING_APPROVAL", out)
            self.assertFalse((asked / "demo.html").exists())
            out = run(goal + "\n启用权限\n/approve")
            self.assertIn("保存目标已保留", out)
            self.assertIn("WAITING_APPROVAL", out)
            self.assertEqual((asked / "demo.html").read_bytes(), b"<svg/>")
