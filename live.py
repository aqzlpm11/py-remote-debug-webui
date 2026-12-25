"""Single-user, loopback-only web bridge for the example debugger."""
import argparse
import hashlib
import io
import json
import re
import secrets
import shlex
import subprocess
import sys
import tarfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from queue import Empty, Queue

from worker import FILES

BASE = Path(__file__).resolve().parent
EXAMPLE = BASE / "example"
PAYLOAD = {"worker.py": (BASE / "worker.py").read_bytes()}
PAYLOAD.update({"demo/"+n: (EXAMPLE/"demo"/n).read_bytes() for n in FILES})
SOURCES = {n: PAYLOAD["demo/"+n].decode().splitlines() for n in FILES}
REMOTE = "~/py-remote-debug-webui-live"
TOKEN = secrets.token_hex(24)
LOCK = threading.Lock()


def ssh(host):
    if not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.@-]*", host):
        raise ValueError("请指定 SSH 别名")
    return ["ssh", "-T", "-oBatchMode=yes", "-oConnectTimeout=12",
            "-oServerAliveInterval=30", "-oClearAllForwardings=yes", host]


def archive():
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as out:
        for name, data in PAYLOAD.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o600
            out.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def read_replies(proc, q):
    try:
        for line in proc.stdout:
            q.put(json.loads(line))
    finally:
        q.put(None)


class Session:
    def __init__(self, host=None, python="python3"):
        self.proc = None
        self.host = host
        self.python = python
        self.state = dict(status="就绪", frames=[], output="", target="train", pid=None,
                          bp={"train.py":[12],"serve.py":[15]}, sources=SOURCES,
                          host=host or "本机", revision=0)

    def receive(self, timeout=45):
        try:
            msg = self.responses.get(timeout=timeout)
        except Empty:
            raise TimeoutError("等待调试助手超时")
        if msg is None:
            raise ConnectionError("助手已断开。请检查 SSH、同步版本及 Python 环境。")
        return msg

    def connect(self):
        if self.host:
            cmd = ssh(self.host) + [
                f"cd {REMOTE} && exec {shlex.quote(self.python)} -B -u worker.py"]
        else:
            cmd = [sys.executable, "-B", "-u", str(BASE/"worker.py")]
        self.responses = Queue()
        self.proc = subprocess.Popen(cmd, cwd=EXAMPLE, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        threading.Thread(target=read_replies, args=(self.proc,self.responses), daemon=True).start()
        info = self.receive()
        for name, data in PAYLOAD.items():
            if info["hashes"].get(Path(name).name) != hashlib.sha256(data).hexdigest():
                raise RuntimeError(f"{name} 版本不同，请同步后重启服务")
        self.state.update(python=info["python"], debugpy=info["debugpy"])

    def close(self):
        if self.proc:
            try:
                self.proc.stdin.close()
                self.proc.wait(timeout=6)
            except (OSError,subprocess.TimeoutExpired):
                self.proc.kill()
                self.proc.wait()
            self.proc.stdout.close()
            self.proc = None
        self.state.update(status="已停止", frames=[], pid=None)

    def record(self, target, path):
        if path.exists():
            raise FileExistsError(path)
        self.connect()
        self.proc.stdin.write(json.dumps(dict(action="record", target=target)).encode()+b"\n")
        self.proc.stdin.flush()
        reply = self.receive(timeout=600)
        trace = reply["result"]
        if not trace:
            raise RuntimeError("没有可记录的暂停点")
        with path.open("x", encoding="utf-8") as out:
            json.dump(dict(version=1, target=target, sources=SOURCES, trace=trace,
                           output=reply["state"]["output"]), out, ensure_ascii=False)
        print(path, len(trace), "steps")

    def act(self, action, data):
        data = dict(data, action=action)
        if action == "state":
            return self.state
        if action in ("stop","shutdown"):
            self.close()
            return self.state
        if action == "start":
            if data["target"] not in ("train","serve"):
                raise ValueError("未知任务")
            self.close()
            self.connect()
            data["bp"] = self.state["bp"]
        elif action == "bp":
            name, n = data["file"], data["line"]
            if name not in SOURCES or type(n) is not int or not 1 <= n <= len(SOURCES[name]):
                raise ValueError("无效断点")
            if not self.proc:
                lines = self.state["bp"].setdefault(name, [])
                if n in lines:
                    lines.remove(n)
                else:
                    lines.append(n)
                return self.state
        elif action not in ("stepIn","stepOut","next","continue","eval","set") or not self.proc:
            raise ValueError("请先启动任务")
        if action in ("eval","set") and data.get("pause") != self.state.get("pause"):
            raise ValueError("暂停位置已改变，请刷新页面")
        self.proc.stdin.write(json.dumps(data).encode()+b"\n")
        self.proc.stdin.flush()
        reply = self.receive()
        self.state.update(reply.pop("state"))
        if action != "bp":
            self.state["pause"] = secrets.token_hex(8)
        if not self.state["frames"]:
            self.close()
            self.state["status"] = "已完成"
        return dict(self.state, **reply)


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
        if self.headers.get("Host") != self.server.host or self.path != "/":
            return self.send_error(404)
        self.reply((BASE/"live.html").read_bytes().replace(b"__TOKEN__",TOKEN.encode()),"text/html")

    def do_POST(self):
        if (self.path != "/api" or self.headers.get("Host") != self.server.host or
                self.headers.get("Origin") != "http://"+self.server.host or self.headers.get("X-Session") != TOKEN):
            return self.send_error(403)
        length = int(self.headers.get("Content-Length", "0"))
        if not 0 < length < 8192:
            return self.send_error(400)
        try:
            data = json.loads(self.rfile.read(length))
            action = data["action"]
        except (ValueError, KeyError, TypeError):
            return self.send_error(400)
        with LOCK:
            try:
                result = session.act(action, data)
            except (ValueError, KeyError, IndexError, TypeError) as exc:
                result = dict(session.state, error=str(exc))
            except Exception as exc:
                session.close()
                result = dict(session.state, error=str(exc))
        self.reply(json.dumps(result).encode(),"application/json")
        if action == "shutdown":
            self.server.shutdown()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ssh", help="SSH host alias (default: local execution)")
    parser.add_argument("--python", default="python3", help="remote Python executable")
    parser.add_argument("--port", type=int, default=18761)
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--sync", action="store_true", help="upload worker and examples, then check")
    actions.add_argument("--check", action="store_true", help="check worker, debugpy and file hashes")
    actions.add_argument("--record", choices=["train","serve"], help="capture step-in snapshots")
    parser.add_argument("--output", type=Path, help="new .steps.json file")
    args = parser.parse_args()
    if args.sync:
        if not args.ssh:
            parser.error("--sync requires --ssh HOST")
        subprocess.run(ssh(args.ssh)+[f"umask 077; mkdir -p {REMOTE} && tar -xzf - -C {REMOTE}"],
                       input=archive(), check=True)
    session = Session(args.ssh, args.python)
    try:
        if args.record:
            session.record(args.record, args.output or Path(args.record+".steps.json"))
        elif args.sync or args.check:
            session.connect()
            print("OK", session.state["host"], session.state["python"], session.state["debugpy"])
        else:
            with ThreadingHTTPServer(("127.0.0.1",args.port),Handler) as server:
                server.host = f"127.0.0.1:{server.server_port}"
                print(f"http://{server.host}/", flush=True)
                server.serve_forever()
    finally:
        session.close()
