import os
import json
import subprocess
import sys
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
import pytest

from RepoHarness.host_transfer import transfer
from RepoHarness.util import RepoError


@pytest.mark.windows_host
@unittest.skipUnless(os.name == "nt", "Windows host")
class TransferTests(unittest.TestCase):
    def test_track_then_rename_chain(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            root = base/"store"
            root.mkdir()
            a,b,c = [base/n for n in ("original.html","second.html","test.html")]
            a.write_bytes(b"<svg/>")
            replies = []
            for src,dst in ((a,b),(b,c)):
                replies.extend([{"tool_calls":[{"name":"host.transfer","id":dst.stem,
                    "arguments":{"action":"move","source":str(src),"destination":str(dst)}}]},
                    {"text":"done"}])
            script = base/"reply.json"
            script.write_text(json.dumps(replies))
            cmd = [sys.executable,"-X","utf8","-c",
                   "import sys;from scripts.start_repocode import launch;launch(sys.argv[1:])",
                   "--sandbox","local","--state-root",str(base/"state"),
                   "--script",str(script),"tui","--workspace",str(root)]
            out = subprocess.run(cmd,input=f"/track {a}\nrename\n/approve\nrename again\n/approve\n/quit\n",
                                 encoding="utf8",capture_output=True,check=True,timeout=30)
            self.assertTrue(c.exists(),out.stdout)
            self.assertEqual(c.read_bytes(),b"<svg/>")
            self.assertFalse(a.exists() or b.exists())

    def test_auto_still_requires_host_approval(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            root = base / "store"
            root.mkdir()
            src, dst = root/"sample.txt", base/"renamed.txt"
            src.write_text("original")
            script = base/"reply.json"
            script.write_text(json.dumps([{"tool_calls":[{"name":"host.transfer",
                "id":"transfer","arguments":{"action":"move","source":str(src),
                "destination":str(dst)}}]}, {"text":"done"}]))
            cmd = [sys.executable,"-X","utf8","-m","RepoHarness","--sandbox","local",
                   "--state-root",str(base/"state"),"--script",str(script),"tui",
                   "--workspace",str(root)]
            for reply in ("/deny", "/approve"):
                out = subprocess.run(cmd,input=f"/permissions auto\nmove\n{reply}\n/quit\n",
                                     encoding="utf8",capture_output=True,check=True,timeout=30)
                self.assertIn("WAITING_APPROVAL",out.stdout)
                self.assertEqual(src.exists(),reply=="/deny")
                self.assertEqual(dst.exists(),reply=="/approve")

    def test_copy_move_and_refusals(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            root, state = base/"store", base/"state"
            root.mkdir()
            state.mkdir()
            src = root/"样本.bin"
            replica = state/src.name
            dst = base/"新 文件.bin"
            src.write_bytes(b"changed")
            replica.write_bytes(b"\x00\xff")
            def run(action="move", source=src, target=dst):
                return transfer(SimpleNamespace(path=lambda name: state/name),
                                root, state, action, str(source), str(target))
            with self.assertRaises(RepoError):
                run()
            self.assertFalse(dst.exists())
            src.write_bytes(replica.read_bytes())
            run("copy")
            with self.assertRaises(RepoError):
                run()
            with self.assertRaises(RepoError):
                run(source=dst, target=base/"other")
            self.assertEqual(src.read_bytes(), dst.read_bytes())
            run(target=base/"moved.bin")
            self.assertFalse(src.exists())
            self.assertEqual((base/"moved.bin").read_bytes(), replica.read_bytes())
            run("export", replica.name, base/"export.bin")
            self.assertEqual((base/"export.bin").read_bytes(), replica.read_bytes())
