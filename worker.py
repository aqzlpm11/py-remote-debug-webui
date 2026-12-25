"""Run alongside the debuggee. One JSON request/reply per debugger action."""
import ast
import hashlib
import json
import subprocess
import sys
import threading
from pathlib import Path
from queue import Queue, Empty

ROOT = Path.cwd()
FILES = ("train.py","model.py","serve.py","__init__.py")


class DAPError(RuntimeError):
    pass


class Session:
    def __init__(self):
        self.proc = None
        self.seq = 0
        self.bp = {"train.py": [12], "serve.py": [15]}
        self.state = dict(status="就绪", frames=[], output="", target="train", pid=None,
                          bp=self.bp, revision=0)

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
                msg = self.inbox.get(timeout=30)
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
                    self.state["output"] += body["output"]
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
        res = self.call("setBreakpoints", source=dict(name=name, path=str(ROOT/"demo"/name)),
                        breakpoints=[dict(line=n) for n in self.bp[name]])
        self.bp[name] = sorted({b["line"] for b in res["breakpoints"] if b.get("verified")})

    def start(self, target, recording=False):
        if target not in ("train", "serve"):
            raise ValueError("未知任务")
        self.close()
        self.state.update(target=target, output="", pid=None)
        self.inbox, self.pending = Queue(), {}
        self.proc = subprocess.Popen(
            [sys.executable, "-B", "-m", "debugpy.adapter"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        threading.Thread(target=self.pump, args=(self.proc,self.inbox), daemon=True).start()
        self.call("initialize", adapterID="debugpy", clientID="h200-web", linesStartAt1=True,
                  columnsStartAt1=True, pathFormat="path", supportsRunInTerminalRequest=False)
        launch = self.send("launch", name=target, type="debugpy", request="launch",
                           module="demo."+target, cwd=str(ROOT), python=[sys.executable],
                           console="internalConsole", justMyCode=True, subProcess=False,
                           stopOnEntry=recording)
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
            name = Path(path).name
            if name not in FILES or Path(path).parent != ROOT/"demo":
                continue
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
            raise RuntimeError("暂停位置不在示例源码内")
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
            if name not in FILES or not isinstance(n,int) or not 1 <= n <= len((ROOT/"demo"/name).read_bytes().splitlines()):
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
    session = Session()
    paths = [Path(__file__), *(ROOT/"demo"/name for name in FILES)]
    hashes = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in paths}
    print(json.dumps(dict(hashes=hashes, python=sys.version.split()[0], debugpy=debugpy.__version__)), flush=True)
    try:
        for line in sys.stdin:
            request = json.loads(line)
            try:
                result = session.act(request["action"], request)
                response = dict(result=result, state=session.state)
            except (ValueError, SyntaxError, DAPError, KeyError, IndexError) as exc:
                if request["action"] not in ("set","eval"):
                    raise
                response = dict(error=str(exc), state=session.state)
            print(json.dumps(response), flush=True)
    finally:
        session.close()


if __name__ == "__main__":
    main()
