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
from pathlib import Path, PurePosixPath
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


def project_options(args, parser):
    """Parse argv, never run the supplied command through a shell."""
    path = PurePosixPath if args.ssh else Path
    if not path(args.root).is_absolute():
        parser.error("--root must be absolute on the target")
    project = dict(root=args.root, cwd=args.cwd, bp={}, launch={})
    if args.check or args.sync:
        return project
    argv = list(args.command)
    if argv[:1] == ["--"]:
        argv.pop(0)
    if not argv or not re.fullmatch(r"python(?:\d+(?:\.\d+)?)?(?:\.exe)?", path(argv[0]).name, re.I):
        parser.error("expected -- python script.py ... or -- python -m pkg ...")
    exe = argv.pop(0)
    if not args.python and (path(exe).is_absolute() or (args.ssh and exe != "python")):
        args.python = exe
    flags = []
    while argv and argv[0] in ("-u","-B","-O","-OO"):
        flags.append(argv.pop(0))
    module = argv[:1] == ["-m"]
    if module:
        argv.pop(0)
    if not argv or argv[0].startswith("-"):
        parser.error("missing entry or unsupported Python option")
    entry = argv.pop(0)
    env = {}
    for item in args.env:
        key, sep, value = item.partition("=")
        if not sep or not key.isidentifier():
            parser.error("--env requires KEY=VALUE")
        env[key] = value
    project["launch"] = {"module" if module else "program": entry,
                         "args": argv, "env": env, "pythonArgs": flags}
    for item in args.break_at:
        name, _, line = item.rpartition(":")
        name = path(name)
        if not line.isdecimal() or int(line) < 1 or name.is_absolute() or ".." in name.parts:
            parser.error("--break-at needs project-relative file:line")
        project["bp"].setdefault(name.as_posix(), []).append(int(line))
    return project


def ssh(host):
    if not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.@-]*", host):
        raise ValueError("请指定 SSH 别名")
    return ["ssh", "-T", "-oBatchMode=yes", "-oConnectTimeout=12",
            "-oServerAliveInterval=30", "-oClearAllForwardings=yes", host]


def archive(project=False):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as out:
        for name, data in PAYLOAD.items():
            if project and name != "worker.py":
                continue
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
    def __init__(self, host=None, python=None, project=None):
        self.proc = None
        self.host = host
        self.python = python or ("python3" if host else sys.executable)
        self.project = project
        self.state = dict(status="就绪", frames=[], output="", target="train", pid=None,
                          bp={"train.py":[12],"serve.py":[15]}, sources=SOURCES,
                          host=host or "本机", revision=0)
        if project:
            self.state.update(project=True, target="project", sources={}, bp=project["bp"],
                              entries=[], label=project["root"].replace("\\","/").rstrip("/").split("/")[-1])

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
            cmd = [self.python, "-B", "-u", str(BASE/"worker.py")]
        if self.project:
            if self.host:
                cmd[-1] += " --project"
            else:
                cmd.append("--project")
        self.responses = Queue()
        self.proc = subprocess.Popen(cmd, cwd=EXAMPLE, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        threading.Thread(target=read_replies, args=(self.proc,self.responses), daemon=True).start()
        if self.project:
            self.send(self.project)
        info = self.receive()
        for name, data in PAYLOAD.items():
            if self.project and name != "worker.py":
                continue
            if info["hashes"].get(Path(name).name) != hashlib.sha256(data).hexdigest():
                raise RuntimeError(f"{name} 版本不同，请同步后重启服务")
        self.state.update(python=info["python"], debugpy=info["debugpy"])
        if self.project:
            self.state["entries"] = info["entries"]

    def send(self, data):
        self.proc.stdin.write(json.dumps(data).encode()+b"\n")
        self.proc.stdin.flush()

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
        self.send(dict(action="record", target=target))
        reply = self.receive(timeout=600)
        trace = reply["result"]
        if not trace:
            raise RuntimeError("没有可记录的暂停点")
        text = json.dumps(dict(version=1, target=target, sources=reply.get("sources", SOURCES),
                               trace=trace, output=reply["state"]["output"]), ensure_ascii=False)
        if path.suffix.lower() == ".html":
            template = (BASE/"walkthrough.html").read_text(encoding="utf-8")
            text = template.replace("<!-- CAPTURE -->", '<script id="capture" type="application/json">'
                                    + text.replace("<", "\\u003c") + "</script>", 1)
        with path.open("x", encoding="utf-8") as out:
            out.write(text)
        print(path, len(trace), "steps")

    def act(self, action, data):
        data = dict(data, action=action)
        if action == "state":
            return self.state
        if action == "browse" and self.project:
            if not self.proc:
                self.connect()
            self.send(dict(action="browse", path=data["path"]))
            return self.receive()
        if action in ("stop","shutdown"):
            self.close()
            return self.state
        if action == "start":
            if self.project:
                data = dict(action="start", target="project")
                self.state["sources"] = {}
            elif data["target"] not in ("train","serve"):
                raise ValueError("未知任务")
            self.close()
            self.connect()
            data["bp"] = self.state["bp"]
        elif action == "bp":
            name, n = data["file"], data["line"]
            if type(n) is not int or n < 1 or (not self.project and
                    (name not in SOURCES or n > len(SOURCES[name]))):
                raise ValueError("无效断点")
            if not self.state["frames"]:
                if self.project and (not self.proc or not isinstance(name, str)):
                    raise ValueError("请先打开源码")
                lines = self.state["bp"].setdefault(name, [])
                if n in lines:
                    lines.remove(n)
                else:
                    lines.append(n)
                return self.state
        elif action not in ("stepIn","stepOut","next","continue","eval","set") or not self.state["frames"]:
            raise ValueError("请先启动任务")
        if action in ("eval","set") and data.get("pause") != self.state.get("pause"):
            raise ValueError("暂停位置已改变，请刷新页面")
        self.send(data)
        reply = self.receive(timeout=610 if self.project else 45)
        self.state["sources"].update(reply.pop("sources", {}))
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
    parser.add_argument("--python", help="target Python executable")
    parser.add_argument("--root", help="absolute project path on the target; auto-starts debugging")
    parser.add_argument("--cwd", default=".", help="working directory relative to root")
    parser.add_argument("--break-at", action="append", default=[], metavar="FILE:LINE")
    parser.add_argument("--env", action="append", default=[], metavar="KEY=VALUE")
    parser.add_argument("--port", type=int, default=18761)
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--sync", action="store_true", help="upload worker and examples, then check")
    actions.add_argument("--check", action="store_true", help="check worker, debugpy and file hashes")
    actions.add_argument("--record", choices=["train","serve","project"], help="capture step-in snapshots")
    parser.add_argument("--output", type=Path, help="new .steps.json or standalone .html file")
    parser.add_argument("command", nargs=argparse.REMAINDER, help="-- python script.py ... or -- python -m pkg ...")
    args = parser.parse_args()
    project = None
    if args.root:
        if args.record and args.record != "project":
            parser.error("use --record project with --root")
        project = project_options(args, parser)
    elif args.command or args.record == "project" or args.break_at or args.env:
        parser.error("project launch options require --root")
    if args.sync:
        if not args.ssh:
            parser.error("--sync requires --ssh HOST")
        subprocess.run(ssh(args.ssh)+[f"umask 077; mkdir -p {REMOTE} && tar -xzf - -C {REMOTE}"],
                       input=archive(bool(project)), check=True)
    session = Session(args.ssh, args.python, project)
    try:
        if args.record:
            session.record(args.record, args.output or Path(args.record+".steps.json"))
        elif args.sync or args.check:
            session.connect()
            print("OK", session.state["host"], session.state["python"], session.state["debugpy"])
        else:
            with ThreadingHTTPServer(("127.0.0.1",args.port),Handler) as server:
                server.host = f"127.0.0.1:{server.server_port}"
                if project:
                    state = session.act("start", {})
                    if not state["frames"]:
                        raise SystemExit("未命中断点，程序已退出。\n"+state["output"])
                print(f"http://{server.host}/", flush=True)
                server.serve_forever()
    finally:
        session.close()
