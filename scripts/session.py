"""A single local Python launch, shared by interactive debugging and recording."""
import ast
import json
import subprocess
import sys
import threading
import time
import tokenize
from pathlib import Path
from queue import Empty, Queue

# A normal DAP variables request formats every local (including GPU tensors).
# Run one metadata-only query instead. No project imports or sys.path changes.
PROBE = __spec__.loader.get_data(str(Path(__file__).with_name("values.py"))).decode()
# Keep the on-demand slicing and definition helpers out of every normal step.
SUMMARY = PROBE.partition("# On-demand inspection")[0]


def resolve(name):
    root = Path.cwd().resolve()
    path = (root / name).resolve(strict=True)
    if not path.is_relative_to(root):
        raise ValueError("路径超出项目目录")
    return path


def browse(name):
    path = resolve(name)
    if path.is_dir():
        entries = (p.name + ("/" if p.is_dir() else "")
                   for p in path.iterdir() if not p.is_symlink())
        return sorted(entries, key=lambda s: (not s.endswith("/"), s.lower()))
    if not path.is_file() or path.stat().st_size > 2_000_000:
        raise ValueError("仅支持不超过 2 MB 的文本文件")
    with (tokenize.open(path) if path.suffix == ".py" else path.open(encoding="utf-8-sig")) as f:
        text = f.read()
    if "\0" in text:
        raise ValueError("无法显示二进制文件")
    return text.splitlines()


def read_messages(stream, inbox, state):
    """Bound output even when no browser is polling the session."""
    try:
        while True:
            header = stream.readline()
            if not header.startswith(b"Content-Length:"):
                raise EOFError("debugpy 已断开")
            size = int(header.split(b":", 1)[1])
            while stream.readline() not in (b"\r\n", b"\n", b""):
                pass
            message = json.loads(stream.read(size))
            if message.get("event") == "output":
                body = message["body"]
                if body.get("category") in ("stdout", "stderr"):
                    state["output"] = (state["output"] + body["output"])[-65536:]
            else:
                inbox.put(message)
    except (OSError, EOFError, ValueError) as exc:
        inbox.put(exc)


class Session:
    def __init__(self, launch, breakpoints, recording=False):
        self.launch = launch
        self.recording = recording
        self.proc = None
        self.seq = 0
        self.state = dict(status="stopped", frames=[], bp=breakpoints, pid=None,
                          output="", revision=0, label=Path.cwd().name)

    def send(self, command, **args):
        self.seq += 1
        data = json.dumps(dict(seq=self.seq, type="request", command=command,
                               arguments=args)).encode()
        self.proc.stdin.write(b"Content-Length: %d\r\n\r\n" % len(data) + data)
        self.proc.stdin.flush()
        return self.seq

    def receive(self, timeout):
        msg = self.inbox.get(timeout=timeout)
        if isinstance(msg, Exception):
            raise msg
        body = msg.get("body") or {}
        if msg["type"] == "response":
            self.pending[msg["request_seq"]] = msg
            return
        event = msg.get("event")
        if event == "process":
            self.state["pid"] = body.get("systemProcessId")
        elif event == "initialized":
            self.pending[event] = msg
        elif event == "stopped":
            self.halt = body
        elif event == "exited":
            self.state["exitCode"] = body.get("exitCode")
        elif event == "terminated":
            self.halt = {}

    def wait(self, key, timeout=30):
        deadline = time.monotonic() + timeout
        while key not in self.pending:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("等待 debugpy 响应超时")
            try:
                self.receive(remaining)
            except Empty:
                raise TimeoutError("等待 debugpy 响应超时") from None
        msg = self.pending.pop(key)
        if msg.get("success") is False:
            raise ValueError(msg.get("message", "调试请求失败"))
        return msg.get("body") or {}

    def call(self, command, **args):
        return self.wait(self.send(command, **args))

    def set_points(self, name, lines):
        path = resolve(name)
        if not path.is_file() or path.suffix != ".py":
            raise ValueError(f"无效的 Python 源文件 {name}")
        if self.proc:
            reply = self.call("setBreakpoints", source=dict(path=str(path), name=path.name),
                              breakpoints=[dict(line=n) for n in sorted(lines)])
            lines = {b["line"] for b in reply["breakpoints"] if b.get("verified")}
        self.state["bp"][name] = sorted(lines)

    def start(self):
        self.close()
        self.state.update(status="running", output="", exitCode=None, exception=None)
        self.pending, self.inbox, self.halt = {}, Queue(), None
        self.proc = subprocess.Popen([sys.executable, "-B", "-m", "debugpy.adapter"],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        threading.Thread(target=read_messages, args=(self.proc.stdout, self.inbox, self.state),
                         daemon=True).start()
        self.call("initialize", adapterID="debugpy", clientID="python-web",
                  linesStartAt1=True, columnsStartAt1=True, pathFormat="path",
                  supportsRunInTerminalRequest=False)
        points = self.state["bp"]
        # The launch response arrives only after configurationDone.
        launch = self.send("launch", name="Python", type="debugpy", request="launch",
                           cwd=str(Path.cwd()), python=[sys.executable],
                           console="internalConsole", justMyCode=True, subProcess=False,
                           stopOnEntry=not any(points.values()), **self.launch)
        self.wait("initialized")
        for name, lines in points.items():
            self.set_points(name, lines)
            if lines and not points[name]:
                raise ValueError(f"无法在 {name} 设置断点，请选择可执行行")
        self.call("setExceptionBreakpoints", filters=["uncaught"])
        self.call("configurationDone")
        self.wait(launch)

    def poll(self, timeout=0):
        """Wait briefly in HTTP mode. A long continue must not block Stop."""
        if self.state["status"] != "running":
            return
        deadline = time.monotonic() + timeout
        while self.halt is None:
            try:
                self.receive(max(0, deadline - time.monotonic()))
            except Empty:
                return
            if self.halt is None and time.monotonic() >= deadline:
                return
        if not self.halt:
            self.close()
            self.state["status"] = "finished"
            return
        self.thread = self.halt["threadId"]
        self.state.update(status="paused", reason=self.halt["reason"], pause=self.state["revision"] + 1)
        if self.halt["reason"] == "exception":
            details = [self.halt.get("text"), self.halt.get("description")]
            self.state["exception"] = ": ".join(filter(None, details)) or "未捕获异常"
        self.refresh()

    def refresh(self):
        self.refs = []
        frames = []
        stack = self.call("stackTrace", threadId=self.thread)["stackFrames"]
        for frame in stack:
            path = Path((frame.get("source") or {}).get("path") or "")
            if not path.is_absolute() or not path.is_file():
                continue
            try:
                name = path.resolve().relative_to(Path.cwd().resolve()).as_posix()
            except ValueError:
                continue
            self.refs.append(frame["id"])
            frames.append(dict(file=name, line=frame["line"], name=frame["name"]))
        self.state["frames"] = frames
        self.state["revision"] += 1
        if frames and self.state["exception"]:
            frames[0]["exception"] = self.state["exception"]
        # Live callers are loaded on click. Replay needs every frame up front.
        for i in range(len(frames)):
            self.load_locals(i)
            if not self.recording:
                break

    def probe(self, index, path=None, offset=0, start=None):
        # Only literals cross the adapter. The helper's names stay out of the frame.
        source = SUMMARY if path is None else PROBE
        query = (f"(lambda ns, scope: __import__('builtins').exec({source!r}, ns) or "
                 f"ns['inspect_frame'](scope, {path!r}, {offset!r}, {start!r}))"
                 "({}, __import__('builtins').locals())")
        reply = self.call("evaluate", frameId=self.refs[index], context="clipboard",
                          expression=query)
        if reply.get("type", "str") != "str":
            raise ValueError(reply["result"][:200])
        data = json.loads(ast.literal_eval(reply["result"]))
        if "error" in data:
            raise ValueError(data["error"])
        return data

    def load_locals(self, index):
        frame = self.state["frames"][index]
        if "vars" not in frame:
            try:
                frame.update(self.probe(index))
            except (ValueError, SyntaxError) as exc:
                frame.update(vars={}, variableError=str(exc)[:200])

    def definition(self, data):
        index, symbol = data["frame"], data["symbol"]
        if (self.state["frames"][index]["file"] != data["file"]
                or not all(part.isidentifier() for part in symbol.split("."))):
            return None
        try:
            hit = self.probe(index, symbol)
            if hit.get("file"):
                path = resolve(hit["file"])
                if path.suffix == ".py":
                    return dict(file=path.relative_to(Path.cwd().resolve()).as_posix(), line=hit["line"])
        except (ValueError, OSError, SyntaxError):
            pass  # Not bound yet, defined externally, or only resolvable statically.
        return None

    def expand(self, data):
        index, path = data["frame"], data["path"]
        offset, start = data.get("offset", 0), data.get("start", [])
        if (not isinstance(path, list) or not 1 <= len(path) <= 32
                or path[0] not in self.state["frames"][index].get("objects", {})
                or not isinstance(start, list) or len(start) > 64
                or any(type(n) is not int or n < 0 for n in [offset, *start, *path[1:]])):
            raise ValueError("无效的变量路径或索引")
        return self.probe(index, path, offset, start)

    def inspect(self, action, data):
        index = data["frame"]
        ref = self.refs[index]
        text = data["expression"].strip()
        if not 0 < len(text) <= 600:
            raise ValueError("请输入 1 至 600 个字符")
        if action == "eval":
            ast.parse(text, mode="eval")
            result = self.call("evaluate", expression=text, frameId=ref,
                               context="watch")["result"][:2000]
        else:
            name = data["name"]
            if name not in self.state["frames"][index]["vars"]:
                raise ValueError("只能修改当前栈帧中列出的变量")
            value = ast.literal_eval(text)
            if type(value) not in (int, float, bool, str, bytes, type(None)):
                raise ValueError("请输入数字、布尔值、带引号的字符串、字节串或 None")
            scopes = self.call("scopes", frameId=ref)["scopes"]
            local = next((s for s in scopes if s["name"] == "Locals"), None)
            if not local:
                raise ValueError("当前帧没有可修改的局部变量")
            reply = self.call("setVariable", variablesReference=local["variablesReference"],
                              name=name, value=repr(value))
            result = name + " = " + reply["value"]
        self.refresh()
        self.load_locals(index)
        return result

    def act(self, data):
        action = data["action"]
        if action == "state":
            self.poll(0.01)
        elif action in ("start", "restart"):
            self.start()
            self.poll(0.15)
        elif action in ("stop", "shutdown"):
            self.close()
        elif action in ("bp", "setBreakpoints"):
            name = resolve(data["file"]).relative_to(Path.cwd().resolve()).as_posix()
            lines = [data["line"]] if action == "bp" else data["lines"]
            size = len(browse(name))
            if not isinstance(lines, list) or any(type(n) is not int or not 1 <= n <= size for n in lines):
                raise ValueError("无效断点")
            points = set(lines)
            if action == "bp":
                points ^= set(self.state["bp"].get(name, []))
            self.set_points(name, points)
        elif action == "pause" and self.state["status"] == "running":
            self.poll()
            if self.state["status"] == "running":
                threads = self.call("threads")["threads"]
                if threads:
                    self.call("pause", threadId=threads[0]["id"])
                    self.poll(0.15)
        elif self.state["status"] != "paused" or data.get("revision") != self.state["revision"]:
            raise ValueError("暂停位置已改变，请刷新页面")
        elif action in ("stepIn", "stepOut", "next", "continue"):
            self.resume(action)
            self.poll(0.1)
        elif type(data.get("frame")) is not int or not 0 <= data["frame"] < len(self.refs):
            raise ValueError("无效栈帧")
        elif action == "locals":
            self.load_locals(data["frame"])
        elif action == "expand":
            self.load_locals(data["frame"])
            return self.expand(data)
        elif action == "definition":
            return self.definition(data)
        elif action in ("eval", "set"):
            if action == "set":
                self.load_locals(data["frame"])
            return self.inspect(action, data)
        else:
            raise ValueError("无效操作")

    def resume(self, command):
        self.halt = None
        self.call(command, threadId=self.thread)
        self.state.update(status="running", frames=[], exception=None)

    def close(self):
        self.state.update(status="stopped", frames=[], pid=None, exception=None)
        proc = self.proc
        if not proc:
            return
        try:
            if proc.poll() is None:
                self.wait(self.send("disconnect", terminateDebuggee=True), timeout=4)
                # The adapter can still send its final socket event after acknowledging disconnect.
                try:
                    proc.wait(timeout=0.1)
                except subprocess.TimeoutExpired:
                    proc.stdin.close()
                    proc.wait(timeout=4)
        except (OSError, EOFError, ValueError, subprocess.TimeoutExpired):
            if proc.poll() is None:
                proc.kill()
                proc.wait()
        finally:
            proc.stdout.close()
            if not proc.stdin.closed:
                try:
                    proc.stdin.close()
                except OSError:
                    pass
            self.proc = None
