"""Real local DAP checks. Requires debugpy, never invokes SSH."""
import argparse
import unittest
import json
import tempfile
from pathlib import Path
from live import Session, project_options


class LiveTest(unittest.TestCase):
    def setUp(self):
        self.s = Session()
        self.addCleanup(self.s.close)

    def act(self, action, **args):
        args.setdefault("pause", self.s.state.get("pause"))
        return self.s.act(action, args)

    def test_train(self):
        stopped = self.act("start", target="train")
        self.assertEqual(stopped["frames"][0]["line"], 12)
        self.assertEqual(self.act("eval", frame=0, expression="x + target")["result"], "8.0")
        self.assertIn("error", self.act("eval", frame=0, expression="missing_value"))
        self.assertIn("error", self.act("set", frame=0, name="weight", expression="x+1"))
        edited = self.act("set", frame=0, name="weight", expression="10.0")
        self.assertEqual(edited["frames"][0]["vars"]["weight"], "10.0")
        self.assertEqual(self.act("next")["frames"][0]["vars"]["weight"], "6.5")
        self.act("continue")
        self.assertEqual(self.act("stepIn")["frames"][0]["file"], "model.py")
        self.assertEqual(self.act("eval", frame=1, expression="step")["result"], "2")
        self.act("bp", file="model.py", line=8)
        self.assertEqual(self.act("continue")["frames"][0]["line"], 8)
        self.assertEqual(self.act("stepOut")["frames"][0]["file"], "train.py")
        self.assertFalse(self.act("stop")["frames"])

    def test_http_example(self):
        self.assertEqual(self.act("start", target="serve")["frames"][0]["line"], 15)
        self.assertIn("10.5", self.act("continue")["output"])

    def test_external_project(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            app = root/"my app"
            pkg = app/"engine"
            pkg.mkdir(parents=True)
            (pkg/"__init__.py").write_text("")
            (app/"main.py").write_text(
                "import sys, os\nfrom engine.main import calc\n"
                "x = int(sys.argv[1]) + int(os.environ['OFFSET'])\n"
                "print(calc(x))\n")
            (pkg/"main.py").write_text("def calc(x):\n    return x * 2\n")
            args = argparse.Namespace(root=temp, cwd="my app", python=None, ssh=None,
                check=False, sync=False, env=["OFFSET=1"], break_at=["my app/main.py:4"],
                command=["--","python","-u","main.py","5"])
            project = project_options(args, argparse.ArgumentParser())
            s = Session(project=project)
            try:
                launch = s.act("start", {})
                self.assertEqual(launch["frames"][0]["vars"]["x"], "6")
                self.assertEqual(launch["entries"], ["my app/"])
                self.assertIn("engine/", s.act("browse", {"path":"my app/"})["items"])
                self.assertIn("error", s.act("browse", {"path":"../"}))
                path = "my app/engine/main.py"
                self.assertIn("return", s.act("browse", {"path":path})["items"][1])
                s.act("bp", {"file":path, "line":2})
                state = s.act("continue", {})
                self.assertEqual([f["file"] for f in state["frames"]], [path,"my app/main.py"])
                self.assertIn("12", s.act("continue", {})["output"])
                args.command = ["--","python","-m","main","7"]
                args.break_at = []
                s = Session(project=project_options(args, argparse.ArgumentParser()))
                self.assertEqual(s.act("start", {})["frames"][0]["line"], 1)
                s.close()
                capture = root/"run.steps.json"
                s.record("project", capture)
                record = json.loads(capture.read_text(encoding="utf8"))
                self.assertIn(path, record["sources"])
                self.assertIn("16", record["output"])
            finally:
                s.close()

    def test_record(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "demo.steps.json"
            self.s.record("train", path)
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(data["version"], 1)
            self.assertIn("2.625", data["output"])
            self.assertTrue(any(stack[0]["name"] == "predict" for stack in data["trace"]))
            for stack in data["trace"]:
                for frame in stack:
                    self.assertTrue(1 <= frame["line"] <= len(data["sources"][frame["file"]]))
            with self.assertRaises(FileExistsError):
                self.s.record("train", path)


if __name__ == "__main__":
    unittest.main()
