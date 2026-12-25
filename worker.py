"""Run alongside the debuggee. One JSON request/reply per debugger action."""
import ast
import hashlib
import json
import subprocess
import sys
import threading
import tokenize
from pathlib import Path
from queue import Queue, Empty

ROOT = Path.cwd()
FILES = ("train.py","model.py","serve.py","__init__.py")


class DAPError(RuntimeError):
    pass


class Session:
    def __init__(self, project=None):
        self.project = project
        self.root = Path(project["root"]).resolve(strict=True) if project else ROOT/"demo"
        self.proc = None
        self.seq = 0
        self.bp = {"train.py": [12], "serve.py": [15]}
        self.state = dict(status="就绪", frames=[], output="", target="train", pid=None,
                          bp=self.bp, revision=0)

    def resolve(self, name):
        path = (self.root/name).resolve(strict=True)
        if not path.is_relative_to(self.root):
            raise ValueError("路径超出项目目录")
        return path

    def browse(self, name):
        path = self.resolve(name)
        if path.is_dir():
            return sorted((p.name + ("/" if p.is_dir() else "") for p in path.iterdir()
                           if not p.is_symlink()), key=lambda item: (not item.endswith("/"), item.lower()))
        if not path.is_file() or path.stat().st_size > 2_000_000:
            raise ValueError("仅支持浏览不超过 2 MB 的文本文件")
        with (tokenize.open(path) if path.suffix == ".py" else path.open(encoding="utf-8-sig")) as f:
            text = f.read()
        if "\0" in text:
            raise ValueError("无法显示二进制文件")
        return text.splitlines()

    def pump(self, proc, messages):
        try:
            stream = proc.stdout
            while True:
                header = stream.readline()
                if not header:
                    raise EOFError("SSH 连接已关闭")
                if not header.startswith(b"Content-Length:"):
                    raise ValueError(header.decode(errors="replace"))
                length = int(header.split(b":")[1])
                while stream.readline() not in (b"\r\n", b"\n", b""):
                    pass
                messages.put(json.loads(stream.read(length)))
        except Exception as exc:
            messages.put(exc)

    def send(self, command, **arguments):
        self.seq += 1
        data = json.dumps(dict(seq=self.seq, type="request", command=command,
                               arguments=arguments)).encode()
        self.proc.stdin.write(b"Content-Length: %d\r\n\r\n" % len(data) + data)
        self.proc.stdin.flush()
        return self.seq

    def wait(self, key):
        while key not in self.pending:
            try:
                msg = self.inbox.get(timeout=590 if self.project and key == "halt" else 30)
            except Empty:
                raise TimeoutError("等待调试响应超时")
            if isinstance(msg, Exception):
                raise msg
            body = msg.get("body", {})
            if msg["type"] == "response":
                if not msg["success"]:
                    raise DAPError(msg.get("message", "调试请求失败"))
                self.pending[msg["request_seq"]] = body
            elif msg["type"] == "event":
                event = msg["event"]
                if event == "process":
                    self.state["pid"] = body.get("systemProcessId")
                elif event == "output" and body["category"] in ("stdout", "stderr"):
                    self.state["output"] = (self.state["output"] + body["output"])[-65536:]
                elif event == "terminated":
                    self.pending["halt"] = None
                elif event == "stopped":
                    self.pending["halt"] = body
                elif event == "initialized":
                    self.pending[event] = body
        return self.pending.pop(key)

    def call(self, command, **args):
        return self.wait(self.send(command, **args))

    def sync(self, name):
        res = self.call("setBreakpoints", source=dict(name=name, path=str(self.resolve(name))),
                        breakpoints=[dict(line=n) for n in self.bp[name]])
        self.bp[name] = sorted({b["line"] for b in res["breakpoints"] if b.get("verified")})

    def start(self, target, recording=False):
        if self.project:
            cwd = self.resolve(self.project["cwd"])
            options = dict(self.project["launch"])
            if "program" in options:
                options["program"] = str(self.resolve(cwd / options["program"]))
        else:
            if target not in ("train", "serve"):
                raise ValueError("未知任务")
            cwd, options = ROOT, dict(module="demo."+target)
        self.close()
        self.state.update(target=target, output="", pid=None)
        self.inbox, self.pending = Queue(), {}
        self.proc = subprocess.Popen(
            [sys.executable, "-B", "-m", "debugpy.adapter"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        threading.Thread(target=self.pump, args=(self.proc,self.inbox), daemon=True).start()
        self.call("initialize", adapterID="debugpy", clientID="python-web", linesStartAt1=True,
                  columnsStartAt1=True, pathFormat="path", supportsRunInTerminalRequest=False)
        launch = self.send("launch", name=target, type="debugpy", request="launch",
                           cwd=str(cwd), python=[sys.executable], **options,
                           console="internalConsole", justMyCode=True, subProcess=False,
                           stopOnEntry=recording or bool(self.project and not any(self.bp.values())))
        self.wait("initialized")
        for name in self.bp:
            self.sync(name)
        self.call("setExceptionBreakpoints", filters=[])
        self.call("configurationDone")
        self.wait(launch)
        self.inspect()

    def inspect(self):
        event = self.wait("halt")
        if event is None:
            self.close()
            self.state["status"] = "已完成"
            return
        self.state["status"] = "断点暂停" if event["reason"]=="breakpoint" else "单步暂停"
        self.tid = event["threadId"]
        self.refresh()

    def refresh(self):
        self.refs = []
        frames, scopes, values = [], [], []
        # Pipeline the independent DAP requests for all frames over the same SSH stream.
        for f in self.call("stackTrace", threadId=self.tid)["stackFrames"]:
            path = f.get("source", {}).get("path", "")
            if not path or not Path(path).is_absolute():
                continue
            source = Path(path).resolve()
            if not source.is_relative_to(self.root) or not source.is_file():
                continue
            name = source.relative_to(self.root).as_posix()
            local = {}
            ref = dict(id=f["id"])
            self.refs.append(ref)
            scopes.append((local,ref,self.send("scopes", frameId=f["id"])))
            frames.append(dict(file=name, line=f["line"], name=f["name"], vars=local))
        for local, ref, seq in scopes:
            for scope in self.wait(seq)["scopes"]:
                if scope["name"] != "Locals":
                    continue
                ref["locals"] = scope["variablesReference"]
                values.append((local,self.send("variables", variablesReference=scope["variablesReference"])))
        for local, seq in values:
            for item in self.wait(seq)["variables"]:
                if item.get("type") in ("float","int","bool","str","Namespace","bytes"):
                    local[item["name"]] = item["value"][:100]
        if not frames:
            raise RuntimeError("暂停位置不在项目源码内，请核对 --root")
        self.state["frames"] = frames

    def close(self):
        self.state.update(status="已停止",frames=[])
        if self.proc:
            try:
                if self.proc.poll() is None:
                    if self.state.get("pid"):
                        self.call("disconnect", terminateDebuggee=True)
                    self.proc.stdin.close()
                    self.proc.wait(timeout=5)
            except (OSError, EOFError, RuntimeError, subprocess.TimeoutExpired):
                self.proc.kill()
                self.proc.wait()
            self.proc.stdout.close()
            self.proc = None

    def act(self, action, data):
        if action == "record":
            self.bp = {}
            self.start(data["target"], recording=True)
            trace = []
            while self.state["frames"]:
                if len(trace) >= 2000:
                    raise RuntimeError("超过 2000 个暂停点，录制中止")
                trace.append(self.state["frames"])
                self.call("stepIn", threadId=self.tid)
                self.inspect()
            return trace
        if action == "state":
            return
        if action == "bp":
            name, n = data["file"], data["line"]
            if not isinstance(n,int) or not 1 <= n <= len(self.browse(name)):
                raise ValueError("无效断点")
            lines = self.bp.setdefault(name, [])
            if n in lines:
                lines.remove(n)
            else:
                lines.append(n)
            if self.proc:
                self.sync(name)
            return
        if action in ("eval", "set"):
            index = data["frame"]
            ref = self.refs[index]
            text = data["expression"].strip()
            if not text or len(text) > 600:
                raise ValueError("请输入 1 至 600 个字符")
            if action == "eval":
                ast.parse(text, mode="eval")
                answer = self.call("evaluate", expression=text, frameId=ref["id"], context="watch")
                result = answer["result"][:2000]
            else:
                name = data["name"]
                if name not in self.state["frames"][index]["vars"]:
                    raise ValueError("只能修改当前栈帧中列出的变量")
                value = ast.literal_eval(text)
                if type(value) not in (int, float, bool, str, bytes):
                    raise ValueError("请输入数字、布尔值、带引号的字符串或字节串")
                answer = self.call("setVariable", variablesReference=ref["locals"],
                                   name=name, value=repr(value))
                result = name+" = "+answer["value"]
            self.refresh()
            return result
        self.state["revision"] += 1
        if action == "start":
            self.bp = self.state["bp"] = data["bp"]
            self.start(data["target"])
        elif action in ("stop","shutdown"):
            self.close()
        elif action in ("stepIn","stepOut","next","continue") and self.proc:
            self.call(action,threadId=self.tid)
            self.inspect()



def main():
    import debugpy
    project = json.loads(sys.stdin.readline()) if "--project" in sys.argv else None
    session = Session(project)
    paths = [Path(__file__)]
    if not project:
        paths.extend(ROOT/"demo"/name for name in FILES)
    hashes = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in paths}
    print(json.dumps(dict(hashes=hashes, python=sys.version.split()[0], debugpy=debugpy.__version__,
                          entries=session.browse("") if project else [])), flush=True)
    sent = set()
    try:
        for line in sys.stdin:
            request = json.loads(line)
            if request["action"] == "browse":
                try:
                    response = dict(items=session.browse(request["path"]))
                except (OSError, ValueError, SyntaxError) as exc:
                    response = dict(error=str(exc))
                print(json.dumps(response), flush=True)
                continue
            try:
                result = session.act(request["action"], request)
                response = dict(result=result, state=session.state)
                if project:
                    stacks = result if request["action"] == "record" else [session.state["frames"]]
                    names = {f["file"] for stack in stacks for f in stack}
                    response["sources"] = {n: session.browse(n) for n in names - sent}
                    sent.update(names)
            except (ValueError, SyntaxError, DAPError, KeyError, IndexError) as exc:
                if request["action"] not in ("set","eval"):
                    raise
                response = dict(error=str(exc), state=session.state)
            print(json.dumps(response), flush=True)
    finally:
        session.close()


if __name__ == "__main__":
    main()
