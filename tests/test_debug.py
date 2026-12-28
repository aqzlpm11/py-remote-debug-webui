"""Exercise the actual command and debugpy against a temporary, unrelated project."""
import json
from contextlib import contextmanager
from importlib.util import find_spec
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
import zipapp


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


class DebugTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name) / "my project"
        package = self.root / "pkg"
        package.mkdir(parents=True)
        (package / "__init__.py").write_text("")
        (package / "model.py").write_text("def scale(x):\n    y = x * 2\n    return y\n")
        (self.root / "run.py").write_text(
            "import os, sys\n"
            "from pkg.model import scale\n"
            "x = int(sys.argv[1]) + int(os.environ['OFFSET'])\n"
            "y = scale(x)\n"
            "print(y, sys.argv[2:])\n")
        self.tool = SCRIPTS
        self.options = dict(cwd=self.root, env=dict(os.environ, OFFSET="1", PYTHONUTF8="1"),
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8")

    def launch(self, *args):
        return [sys.executable, "-B", str(self.tool), *args]

    def request(self, action, **data):
        payload = json.dumps(dict(action=action, revision=self.revision, **data)).encode()
        req = urllib.request.Request(self.base + "api", payload, {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=15) as res:
            result = json.load(res)
        self.revision = result.get("revision", self.revision)
        return result

    def until_stop(self, action):
        state = self.request(action)
        deadline = time.monotonic() + 15
        while state["status"] == "running" and time.monotonic() < deadline:
            state = self.request("state")
        self.assertNotIn("error", state)
        self.assertNotEqual(state["status"], "running")
        return state

    @contextmanager
    def serve(self, *args, flags=()):
        self.revision = 0
        cmd = self.launch(*args)
        cmd[1:1] = flags
        with subprocess.Popen(cmd, **self.options) as proc:
            self.base = proc.stdout.readline().strip()
            try:
                self.assertTrue(self.base.startswith("http://127.0.0.1:"), self.base)
                yield
                self.request("shutdown")
                proc.wait(timeout=10)
            finally:
                if proc.poll() is None:
                    proc.kill()

    def test_pause(self):
        (self.root / "loop.py").write_text(
            "import time\nprint('x' * 70000, flush=True)\n"
            "for i in range(1000):\n    time.sleep(0.01)\n")
        with self.serve("loop.py"):
            self.assertEqual(self.until_stop("state")["frames"][0]["line"], 1)
            running = self.request("continue")
            deadline = time.monotonic() + 5
            while len(running["output"]) < 65536 and time.monotonic() < deadline:
                running = self.request("state")
            self.assertEqual(running["status"], "running")
            state = self.until_stop("pause")
            self.assertEqual(state["status"], "paused")
            self.assertEqual(len(state["output"]), 65536)
            self.assertEqual(self.request("stop")["status"], "stopped")

    def test_live(self):
        self.tool = self.root.parent / "debug.pyz"
        zipapp.create_archive(SCRIPTS, self.tool)
        with self.serve("-b", "run.py:4", "run.py", "5", "--port", "9000"):
            with urllib.request.urlopen(self.base, timeout=5) as res:
                self.assertIn(b"id=\"code\"", res.read())
            with self.assertRaises(urllib.error.HTTPError) as err:
                urllib.request.urlopen(self.base.rsplit("/", 2)[0] + "/")
            self.assertEqual(err.exception.code, 404)
            self.assertIn("pkg/", self.request("browse", path="")["items"])
            self.assertIn("error", self.request("browse", path=".."))
            first = self.until_stop("state")
            self.assertEqual(first["frames"][0]["line"], 4)
            self.assertEqual(self.request("eval", frame=0, expression="x + 1")["result"], "7")
            self.revision = first["revision"]
            self.assertIn("error", self.request("next"))
            self.assertIn("error", self.request("eval", frame=0, expression="x = 3"))
            self.assertIn("error", self.request("set", frame=0, name="x", expression="x + 1"))
            edited = self.request("set", frame=0, name="x", expression="10")
            self.assertEqual(edited["frames"][0]["vars"]["x"], "10")
            self.request("bp", file="pkg/model.py", line=3)
            stack = self.until_stop("stepIn")["frames"]
            self.assertEqual([f["file"] for f in stack], ["pkg/model.py", "run.py"])
            self.assertEqual(self.request("eval", frame=1, expression="x")["result"], "10")
            self.assertEqual(self.until_stop("continue")["frames"][0]["line"], 3)
            self.assertEqual(self.until_stop("stepOut")["frames"][0]["file"], "run.py")
            self.assertIn("20 ['--port', '9000']", self.until_stop("continue")["output"])
            self.assertEqual(self.until_stop("start")["frames"][0]["line"], 4)
            self.assertEqual(self.request("stop")["status"], "stopped")

    def test_frames_and_exception(self):
        (self.root / "pkg/model.py").write_text(
            "def scale(x):\n    details = {'values': [x, x + 1]}\n"
            "    raise ValueError('bad scale')\n")
        with self.serve("-b", "pkg/model.py:3", "run.py", "5", "--", "-b", "a b", flags=["-O"]):
            first = self.until_stop("state")
            self.assertEqual(first["frames"][0]["file"], "pkg/model.py")
            self.assertNotIn("vars", first["frames"][1])
            parent = self.request("locals", frame=1)["frames"][1]
            self.assertEqual(parent["vars"]["x"], "6")
            self.assertEqual(self.request("browse", path=parent["file"])["items"][3], "y = scale(x)")
            args = self.request("eval", frame=1, expression="sys.flags.optimize, sys.argv[2:]")
            self.assertEqual(args["result"], "(1, ['--', '-b', 'a b'])")
            items = self.request("expand", frame=0, path=["details", 0])["result"]["items"]
            self.assertEqual([x[1] for x in items], ["6", "7"])
            error = self.until_stop("continue")
            self.assertEqual(error["reason"], "exception")
            self.assertIn("bad scale", error["exception"])
            self.assertEqual(self.request("eval", frame=0, expression="x")["result"], "6")
            self.assertEqual(self.until_stop("continue")["exitCode"], 1)

    @unittest.skipUnless(find_spec("torch") and find_spec("numpy"), "requires torch and numpy")
    def test_tensor_inspection(self):
        (self.root / "inspect_batch.py").write_text(
            "import torch, numpy as np\n"
            "class Box:\n"
            "    def __repr__(self): raise AssertionError('unexpected repr')\n"
            "box = Box()\n"
            "x = torch.arange(96).reshape(2,6,8).transpose(1,2)\n"
            "box.batch = {'data': [x]}\n"
            "y = np.arange(36).reshape(6,6)[:,::-1]\n"
            "scalar, empty = torch.tensor(3.), torch.empty(0, 8)\n"
            "reads = []\n"
            "original = torch.Tensor.tolist\n"
            "torch.Tensor.tolist = lambda t: reads.append(t.numel()) or original(t)\n"
            "torch.Tensor.__repr__ = lambda t: reads.append(-1) or 'unexpected repr'\n"
            "step = 1\nstep += 1\nprint(step)\n")
        with self.serve("-b", "inspect_batch.py:13", "inspect_batch.py"):
            def expand(*path, start=None):
                return self.request("expand", frame=0, path=path, start=start or [])["result"]

            first = self.until_stop("state")
            self.assertIn("Tensor (2, 8, 6)", first["frames"][0]["objects"]["x"])
            self.until_stop("next")
            self.assertEqual(self.request("eval", frame=0, expression="reads")["result"], "[]")
            self.assertEqual(expand("box", 0, 0, 0, start=[1, 2, 3])["rows"][0], ["74", "82", "90"])
            self.assertEqual(expand("x")["rows"][0], ["0", "8", "16", "24"])
            self.assertEqual(expand("y")["rows"][0], ["5", "4", "3", "2"])
            self.assertEqual(expand("scalar")["rows"], [["3.0"]])
            self.assertIn("note", expand("empty"))
            self.assertEqual(self.request("eval", frame=0, expression="reads")["result"], "[12, 16, 1]")
            self.revision = first["revision"]
            self.assertIn("error", self.request("expand", frame=0, path=["x"]))

    def test_failed_recording(self):
        (self.root / "bad.py").write_text("x = 3\nraise ValueError('bad input')\n")
        dest = self.root / "bad.json"
        run = subprocess.run(self.launch("--record", str(dest), "bad.py"), **self.options, timeout=45)
        self.assertEqual(run.returncode, 1, run.stderr)
        capture = json.loads(dest.read_text(encoding="utf-8"))
        self.assertEqual(capture["exitCode"], 1)
        self.assertIn("bad input", capture["trace"][-1][0]["exception"])
        self.assertEqual(capture["trace"][-1][0]["vars"]["x"], "3")

    def test_record(self):
        for suffix in ("json", "html"):
            dest = self.root.parent / ("steps." + suffix)
            cmd = self.launch("--record", str(dest), "-m", "run", "3", "</script>")
            run = subprocess.run(cmd, **self.options, timeout=45)
            self.assertEqual(run.returncode, 0, run.stderr)
            data = dest.read_text(encoding="utf-8")
            if suffix == "html":
                data = data.split('<script id="capture" type="application/json">')[1].split("</script>")[0]
            capture = json.loads(data)
            self.assertIn("pkg/model.py", capture["sources"])
            self.assertIn("8 ['</script>']", capture["output"])
            self.assertTrue(any(stack[0]["name"] == "scale" for stack in capture["trace"]))
            self.assertNotEqual(subprocess.run(cmd, **self.options, timeout=5).returncode, 0)


if __name__ == "__main__":
    unittest.main()
