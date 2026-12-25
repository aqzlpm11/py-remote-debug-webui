"""Local, single-user HTTP frontend for a fixed debugpy project on ssh h200."""
import hashlib
import json
import secrets
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from queue import Queue, Empty

BASE = Path(__file__).resolve().parent
FILES = {name: (BASE / "example" / "demo" / name).read_bytes()
         for name in ("train.py", "model.py", "serve.py", "__init__.py")}
SOURCES = {name: data.decode().splitlines() for name, data in FILES.items()}
HOST = "127.0.0.1:18761"
TOKEN = secrets.token_hex(24)
LOCK = threading.Lock()


class Session:
    def __init__(self):
        self.proc = None
        self.seq = 0
        self.bp = {"train.py": [12], "serve.py": [15]}
        self.state = dict(status="就绪", frames=[], output="", target="train", pid=None,
                          bp=self.bp, sources=SOURCES, revision=0)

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
                raise TimeoutError("等待 h200 调试响应超时")
            if isinstance(msg, Exception):
                raise msg
            body = msg.get("body", {})
            if msg["type"] == "response":
                if not msg["success"]:
                    raise RuntimeError(msg.get("message", "调试请求失败"))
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
        res = self.call("setBreakpoints", source=dict(name=name, path=self.root+"/demo/"+name),
                        breakpoints=[dict(line=n) for n in self.bp[name]])
        self.bp[name] = sorted({b["line"] for b in res["breakpoints"] if b.get("verified")})

    def start(self, target):
        if target not in ("train", "serve"):
            raise ValueError("未知任务")
        self.close()
        self.state.update(target=target, output="", pid=None)
        self.inbox, self.pending = Queue(), {}
        command = ("cd ~/py-remote-debug-webui-live && pwd -P && sha256sum demo/*.py && "
                   "exec env PYTHONDONTWRITEBYTECODE=1 python3 -m debugpy.adapter")
        self.proc = subprocess.Popen(
            ["ssh", "-T", "-oBatchMode=yes", "-oConnectTimeout=12", "-oServerAliveInterval=30",
             "-oClearAllForwardings=yes", "h200", command],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.root = self.proc.stdout.readline().decode().strip()
        if not self.root.endswith("/py-remote-debug-webui-live"):
            raise RuntimeError("h200 未连接或项目目录不可用")
        for name in sorted(FILES):
            line = self.proc.stdout.readline().decode().strip()
            if line != hashlib.sha256(FILES[name]).hexdigest()+"  demo/"+name:
                raise RuntimeError("远端文件与本地不一致，请核对同步版本")
        threading.Thread(target=self.pump, args=(self.proc,self.inbox), daemon=True).start()
        self.call("initialize", adapterID="debugpy", clientID="h200-web", linesStartAt1=True,
                  columnsStartAt1=True, pathFormat="path", supportsRunInTerminalRequest=False)
        launch = self.send("launch", name=target, type="debugpy", request="launch",
                           module="demo."+target, cwd=self.root, python=["/usr/bin/python3"],
                           console="internalConsole", justMyCode=True, subProcess=False)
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
        self.tid = event["threadId"]
        frames, scopes, values = [], [], []
        # Pipeline the independent DAP requests for all frames over the same SSH stream.
        for f in self.call("stackTrace", threadId=self.tid)["stackFrames"]:
            path = f.get("source", {}).get("path", "")
            name = path.split("/")[-1]
            if name not in FILES or not path.startswith(self.root+"/demo/"):
                continue
            local = {}
            scopes.append((local,self.send("scopes", frameId=f["id"])))
            frames.append(dict(file=name, line=f["line"], name=f["name"], vars=local))
        for local, seq in scopes:
            for scope in self.wait(seq)["scopes"]:
                if scope["name"] != "Locals":
                    continue
                values.append((local,self.send("variables", variablesReference=scope["variablesReference"])))
        for local, seq in values:
            for item in self.wait(seq)["variables"]:
                if item.get("type") in ("float","int","bool","str","Namespace","bytes"):
                    local[item["name"]] = item["value"][:100]
        if not frames:
            raise RuntimeError("暂停位置不在示例源码内")
        self.state.update(status="断点暂停" if event["reason"]=="breakpoint" else "单步暂停",
                          frames=frames)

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
        if action == "state":
            return
        if action == "bp":
            name, n = data["file"], data["line"]
            if name not in FILES or not isinstance(n,int) or not 1 <= n <= len(SOURCES[name]):
                raise ValueError("无效断点")
            lines = self.bp.setdefault(name, [])
            if n in lines:
                lines.remove(n)
            else:
                lines.append(n)
            if self.proc:
                self.sync(name)
            return
        self.state["revision"] += 1
        if action == "start":
            self.start(data["target"])
        elif action in ("stop","shutdown"):
            self.close()
        elif action in ("stepIn","stepOut","next","continue") and self.proc:
            self.call(action,threadId=self.tid)
            self.inspect()


session = Session()


class Handler(BaseHTTPRequestHandler):
    def reply(self, body, mime):
        self.send_response(200)
        self.send_header("Content-Type",mime+"; charset=utf-8")
        self.send_header("Content-Length",str(len(body)))
        self.send_header("Cache-Control","no-store")
        self.send_header("X-Frame-Options","DENY")
        self.send_header("Cross-Origin-Resource-Policy","same-origin")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.headers.get("Host") != HOST or self.path != "/":
            return self.send_error(404)
        self.reply((BASE/"live.html").read_bytes().replace(b"__TOKEN__",TOKEN.encode()),"text/html")

    def do_POST(self):
        if (self.path != "/api" or self.headers.get("Host") != HOST or
                self.headers.get("Origin") != "http://"+HOST or self.headers.get("X-Session") != TOKEN):
            return self.send_error(403)
        length = int(self.headers.get("Content-Length", "0"))
        if not 0 < length < 1024:
            return self.send_error(400)
        data = json.loads(self.rfile.read(length))
        action = data["action"]
        with LOCK:
            try:
                session.act(action,data)
            except Exception as exc:
                session.close()
                session.state.update(status="连接或调试失败",frames=[])
                session.state["output"] += "\n"+str(exc)
            result = json.dumps(session.state).encode()
        self.reply(result,"application/json")
        if action == "shutdown":
            self.server.shutdown()


if __name__ == "__main__":
    with ThreadingHTTPServer(("127.0.0.1",18761),Handler) as server:
        try:
            server.serve_forever()
        finally:
            session.close()
