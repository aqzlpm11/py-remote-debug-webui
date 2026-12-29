"""Exercise the actual command and debugpy against a temporary, unrelated project."""
import json
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from urllib.parse import urlsplit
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

    def get(self, url):
        with urllib.request.urlopen(url, timeout=15) as res:
            return json.load(res)

    def post(self, endpoint, **data):
        req = urllib.request.Request(self.base + endpoint, json.dumps(data).encode(),
                                     {"Content-Type": "application/json"})
        return self.get(req)

    def request(self, action, **data):
        result = self.post("api", action=action, revision=self.revision, **data)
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
                self.reader = proc.stdout.readline().strip().removeprefix("Context ")
                try:
                    yield
                finally:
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
            for asset in ("answers.js", "vendor/markdown.js", "vendor/diagram.js"):
                with urllib.request.urlopen(self.base + asset, timeout=5) as res:
                    self.assertEqual(res.headers.get_content_type(), "text/javascript")
                    self.assertIn(b"export", res.read())
            with self.assertRaises(urllib.error.HTTPError):
                self.get(self.base + "vendor/../session.py")
            self.assertIn("pkg/", self.request("browse", path="")["items"])
            self.assertIn("error", self.request("browse", path=".."))
            first = self.until_stop("state")
            self.assertEqual(first["frames"][0]["line"], 4)
            self.assertEqual(first["frames"][0]["scalarTypes"]["x"], "int")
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

    def test_symbol_scopes(self):
        source = ("def first(x):\n"
                  "    feat, other = x, 1\n"
                  "    return '中文😀', feat\n"
                  "def second(feat):\n"
                  "    return [feat for feat in range(3)], feat\n")
        (self.root / "scope.py").write_text(source, encoding="utf-8")
        with self.serve("run.py", "5"):
            idx = self.request("symbols", path="scope.py", bindings=True)
            self.assertEqual(idx["scopes"][1], ["first", 1, 3])
            self.assertEqual(idx["refs"]["x"][0], [1, 10, 1, "param"])
            refs = sorted(idx["refs"]["feat"])
            self.assertEqual(refs[0], [2, 4, 1, "write"])
            self.assertEqual(refs[1], [3, 19, 1, "read"])
            self.assertEqual(refs[2], [4, 11, 2, "param"])
            self.assertEqual([r[2] for r in refs[3:]], [3, 3, 2])
            self.assertNotIn("refs", self.post("inspect", action="symbols", path="scope.py"))

    def test_agent(self):
        (self.root / "route.json").write_text(json.dumps([
            dict(file="pkg/model.py", line=3, note="inspect y")]))
        with self.serve("--route", "route.json", "run.py", "5"):
            state = self.until_stop("state")
            self.assertEqual(state["route"][0]["note"], "inspect y")
            first = self.get(self.reader)
            self.assertEqual(first, self.get(self.base + "context"))
            self.assertEqual(first["execution"]["function"], "scale")
            self.assertIsNone(first["view"])
            self.assertNotIn("output", first)
            self.assertNotIn(self.base, json.dumps(first))
            with self.assertRaises(urllib.error.HTTPError):
                self.get(urllib.request.Request(self.reader, b'{"action":"next"}',
                                               {"Content-Type": "application/json"}))
            with self.assertRaises(urllib.error.HTTPError):
                self.post("inspect", action="continue")
            rev = first["revision"]
            self.assertIn("error", self.post("navigate", file="../", line=1))
            self.assertIn("error", self.post("navigate", file="run.py", line=6))
            self.assertIn("error", self.post("navigate", file="run.py", line=4, highlight=[1, 2]))
            self.assertIn("error", self.post("inspect", action="eval", frame=-1, revision=rev, expression="x"))
            self.assertIn("pkg/model.py", self.post("inspect", action="files")["files"])
            idx = self.post("inspect", action="symbols", path="run.py")
            self.assertEqual(idx["imports"]["scale"], "pkg.model.scale")
            target = self.post("navigate", frame=1, revision=rev, highlight=[3, 4])
            self.assertEqual((target["file"], target["line"]), ("run.py", 4))
            self.assertEqual(self.request("watch", since=0)["navigation"], target)
            self.assertIsNone(self.get(self.reader)["view"])
            parent = dict(frame=1, revision=rev)
            self.assertEqual(self.post("inspect", action="locals", **parent)["result"]["vars"]["x"], "6")
            hit = self.post("inspect", action="definition", file="run.py", symbol="scale", **parent)
            self.assertEqual(hit["result"], dict(file="pkg/model.py", line=1))
            view = dict(**parent, file="run.py", line=4, visible=[2, 5], navigation=target["id"],
                        highlight=[3, 4], focus=dict(type="selection", lines=[4, 4], text="scale(x)"))
            self.assertTrue(self.post("api", action="view", **view)["ok"])
            snapshot = self.get(self.reader)
            self.assertEqual(snapshot["execution"]["file"], "pkg/model.py")
            self.assertEqual(snapshot["view"]["visible"], [2, 5])
            self.assertEqual(snapshot["view"]["navigation"], target["id"])
            self.assertEqual(snapshot["focus"]["text"], "scale(x)")
            self.assertEqual(snapshot["variables"]["x"], "6")
            view["focus"]["text"] = "api_key = 'private'"
            self.post("api", action="view", draft="never share me", **view)
            snapshot = self.get(self.reader)
            self.assertEqual(snapshot["focus"]["text"], "[redacted]")
            self.assertNotIn("never share me", json.dumps(snapshot))
            for _ in range(2):
                reply = self.post("control", action="setBreakpoints", file="run.py", lines=[4, 4])
                self.assertEqual(reply["result"]["run.py"], [4])
            self.post("control", action="setBreakpoints", file="run.py", lines=[])
            self.assertNotIn("run.py", self.get(self.reader)["breakpoints"])
            reply = self.post("inspect", action="eval", **parent, expression="x + 1")
            self.assertEqual(self.get(self.reader)["last_evaluation"]["result"], "7")
            self.assertIn("error", self.post("api", action="view", **view))
            self.assertIn("error", self.post("navigate", **parent))
            self.assertIsNone(self.get(self.reader)["view"])
            edited = self.post("control", action="set", frame=0, revision=reply["revision"],
                               name="y", expression="20")
            change = self.get(self.reader)["last_edit"]
            self.assertEqual((change["before"], change["after"]), ("12", "20"))
            reply = self.post("control", action="next", revision=edited["revision"])
            self.assertNotIn("error", reply)
            self.assertGreater(self.request("watch", since=target["id"])["change"], target["id"])
            self.assertEqual(self.until_stop("restart")["status"], "paused")
            self.assertNotIn("last_edit", self.get(self.reader))

    def test_companion(self):
        with self.serve("-b", "run.py:4", "run.py", "5"), ThreadPoolExecutor(2) as pool:
            rev = self.until_stop("state")["revision"]
            ask = dict(action="ask", id="q1", question="Where is x defined?", status="paused", revision=rev,
                       view=dict(frame=0, file="run.py", line=3, revision=rev,
                                 focus=dict(type="selection", lines=[3, 3], text="x")))
            self.assertIn("error", self.post("api", **ask))
            self.assertIn("error", self.post("chat", wait=True, timeout=0))
            waiting = pool.submit(self.post, "chat", wait=True, timeout=8)
            event = self.request("watch", since=0)
            self.assertEqual(event["chat"]["status"], "ready")
            self.assertTrue(self.post("api", **ask)["ok"])
            item = waiting.result(timeout=3)
            self.assertEqual(item["context"]["focus"]["text"], "x")
            self.assertEqual(item["context"]["view"]["line"], 3)
            self.assertEqual(item["context"]["execution"]["line"], 4)
            self.assertTrue(self.post("api", **ask)["ok"])
            self.assertIn("error", self.post("api", **dict(ask, id="q2")))
            self.assertNotIn(ask["question"], json.dumps(self.get(self.reader)))
            self.until_stop("next")
            self.assertNotEqual(rev, self.revision)
            self.assertEqual(self.post("chat", wait=True), item)
            self.assertIn("error", self.post("chat", reply_to="wrong", answer="x", wait=False))

            reply = dict(reply_to="q1", answer="See run.py:3")
            again = pool.submit(self.post, "chat", wait=True, timeout=8, **reply)
            while True:
                event = self.request("watch", since=event["version"])
                if event.get("chat", {}).get("status") == "ready":
                    break
            self.assertEqual(event["chat"]["turns"][0]["answer"], reply["answer"])
            self.assertFalse(again.done())
            self.assertIn("error", self.post("api", **dict(ask, id="stale")))
            self.assertEqual(self.post("chat", wait=False, **reply)["status"], "answered")
            self.assertIn("error", self.post("chat", reply_to="q1", answer="different"))
            self.assertTrue(self.post("api", action="ask", id="q2", question="Next?", status="paused",
                                      revision=self.revision)["ok"])
            self.assertEqual(again.result(timeout=3)["id"], "q2")
            self.assertTrue(self.post("api", action="cancelQuestion", id="q2")["ok"])
            self.assertIn("error", self.post("chat", reply_to="q2", answer="late", wait=False))
            self.assertEqual(self.post("chat", wait=True, timeout=1)["status"], "timeout")
            chat = self.request("watch", since=-1)["chat"]
            self.assertEqual(chat["status"], "offline")
            self.assertEqual(len(chat["turns"]), 2)

    def test_companion_disconnect(self):
        with self.serve("run.py", "5"), ThreadPoolExecutor(1) as pool:
            self.until_stop("state")
            url = urlsplit(self.base)
            client = HTTPConnection(url.hostname, url.port, timeout=5)
            client.request("POST", url.path + "chat", b'{"wait":true}', {"Content-Type": "application/json"})
            ready = self.request("watch", since=0)
            client.close()
            self.assertEqual(ready["chat"]["status"], "ready")
            offline = self.request("watch", since=ready["version"])
            self.assertEqual(offline["chat"]["status"], "offline")
            old = pool.submit(self.post, "chat", wait=True, timeout=8)
            self.request("watch", since=offline["version"])
            self.assertEqual(self.until_stop("next")["status"], "paused")
            self.assertFalse(old.done())
            self.assertEqual(self.post("chat", wait=False)["status"], "offline")
            self.assertEqual(old.result(timeout=3)["status"], "replaced")

    def test_companion_helper(self):
        with self.serve("run.py", "5"):
            state = self.until_stop("state")
            args = [sys.executable, "-B", str(SCRIPTS / "companion.py")]
            options = dict(self.options, env=dict(self.options["env"], DEBUG_WEB_URL=self.base))
            with subprocess.Popen(args, **options) as agent:
                try:
                    ready = self.request("watch", since=0)
                    self.assertEqual(ready["chat"]["status"], "ready")
                    self.assertTrue(self.post("api", action="ask", id="test", question="当前帧在哪里？",
                                              status="paused", revision=state["revision"])["ok"])
                    out, err = agent.communicate(timeout=5)
                    self.assertEqual(agent.returncode, 0, err)
                    self.assertEqual(json.loads(out)["question"], "当前帧在哪里？")
                finally:
                    if agent.poll() is None:
                        agent.kill()
            pending = self.request("watch", since=ready["version"])
            with subprocess.Popen(args + ["--reply-to", "test"], stdin=subprocess.PIPE, **options) as agent:
                try:
                    agent.stdin.write("见 run.py:1")
                    agent.stdin.close()
                    again = self.request("watch", since=pending["version"])
                    self.assertEqual(again["chat"]["turns"][-1]["answer"], "见 run.py:1")
                    self.assertEqual(again["chat"]["status"], "ready")
                    self.assertIsNone(agent.poll())
                    state = self.until_stop("next")
                    self.assertTrue(self.post("api", action="ask", id="follow", question="现在呢？",
                                              status="paused", revision=state["revision"])["ok"])
                    agent.wait(timeout=5)
                    self.assertEqual(agent.returncode, 0, agent.stderr.read())
                    item = json.load(agent.stdout)
                    self.assertEqual(item["id"], "follow")
                    self.assertEqual(item["context"]["revision"], state["revision"])
                finally:
                    if agent.poll() is None:
                        agent.kill()
            reply = subprocess.run(args + ["--reply-to", "follow", "--stop"], input="见 run.py:2",
                                   timeout=6, **options)
            self.assertEqual(reply.returncode, 0, reply.stderr)
            self.assertEqual(json.loads(reply.stdout)["status"], "offline")
            turns = self.request("watch", since=again["version"])["chat"]["turns"]
            self.assertEqual(turns[-1]["answer"], "见 run.py:2")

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
            self.assertEqual(capture["symbols"]["pkg/model.py"]["refs"]["x"][0][3], "param")
            self.assertIn("8 ['</script>']", capture["output"])
            self.assertTrue(any(stack[0]["name"] == "scale" for stack in capture["trace"]))
            self.assertNotEqual(subprocess.run(cmd, **self.options, timeout=5).returncode, 0)


if __name__ == "__main__":
    unittest.main()
