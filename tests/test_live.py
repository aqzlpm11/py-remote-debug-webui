"""Real local DAP checks. Requires debugpy, never invokes SSH."""
import unittest
import json
import tempfile
from pathlib import Path
from live import Session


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
