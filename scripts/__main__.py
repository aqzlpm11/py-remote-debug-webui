"""Run a Python script or module in the current project directory."""
import argparse
import json
import secrets
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.util import find_spec
from pathlib import Path

from session import Session, browse, resolve


def page():
    # Directory launches and zipapps expose the same resource loader.
    return __spec__.loader.get_data(str(Path(__file__).with_name("ui.html")))


def record(session, dest):
    if dest.exists():
        raise ValueError(f"文件已存在，拒绝覆盖 {dest}")
    trace, sources = [], {}
    session.start()
    while True:
        while session.state["status"] == "running":
            session.poll(1)
        frames = session.state["frames"]
        if session.state["status"] == "finished":
            break
        if not frames:
            raise ValueError("暂停位置不在项目目录内，请从项目根目录录制")
        if len(trace) >= 2000:
            raise ValueError("录制超过 2000 步，请缩短输入或用 -b 指定起点")
        trace.append(frames)
        for frame in frames:
            name = frame["file"]
            if name not in sources:
                sources[name] = browse(name)
        session.resume("continue" if session.state["exception"] else "stepIn")
    code = session.state.get("exitCode")
    if code is None:
        raise ValueError("未收到程序退出码")
    if not trace:
        print("没有录到项目代码，请检查入口或断点\n" + session.state["output"], file=sys.stderr)
        return code or 2
    payload = json.dumps(dict(version=1, label=session.state["label"], sources=sources,
                              trace=trace, exitCode=code, output=session.state["output"]), ensure_ascii=False)
    if dest.suffix.lower() == ".html":
        data = '<script id="capture" type="application/json">' + payload.replace("<", r"\u003c") + "</script>"
        payload = page().decode().replace("<!-- CAPTURE -->", data)
    with dest.open("x", encoding="utf-8") as f:
        f.write(payload)
    print(f"{dest.resolve()} ({len(trace)} steps, exit {code})")
    if code:
        print(session.state["output"][-2000:], file=sys.stderr)
    return code


def serve(session, port):
    prefix = "/" + secrets.token_urlsafe(24) + "/"
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, body, mime):
            self.send_response(200)
            self.send_header("Content-Type", mime + "; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Frame-Options", "DENY")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.headers.get("Host") != host or self.path != prefix:
                return self.send_error(404)
            self.reply(page(), "text/html")

        def do_POST(self):
            if (self.headers.get("Host") != host or self.path != prefix + "api"
                    or self.headers.get("Origin", origin) != origin
                    or self.headers.get_content_type() != "application/json"):
                return self.send_error(403)
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 16384:
                    raise ValueError()
                data = json.loads(self.rfile.read(size))
                action = data["action"]
            except (ValueError, KeyError, TypeError):
                return self.send_error(400)
            with lock:
                try:
                    if action == "browse":
                        response = dict(items=browse(data["path"]))
                    else:
                        result = session.act(data)
                        response = (dict(result=result) if action == "expand"
                                    else dict(session.state, result=result))
                except (OSError, EOFError, ValueError, RuntimeError, SyntaxError,
                        KeyError, IndexError, TypeError) as exc:
                    response = dict(session.state, error=str(exc))
                body = json.dumps(response).encode()
            self.reply(body, "application/json")
            if action == "shutdown":
                self.server.shutdown()

    with ThreadingHTTPServer(("127.0.0.1", port), Handler) as server:
        host = f"127.0.0.1:{server.server_port}"
        origin = "http://" + host
        session.start()
        session.poll(0.5)
        print(origin + prefix, flush=True)
        server.serve_forever()


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--port", type=int, default=0, help="HTTP port on 127.0.0.1 (default: automatic)")
    mode.add_argument("--record", type=Path, metavar="FILE", help="save a replay (.html or .json)")
    parser.add_argument("-b", "--break-at", action="append", default=[], metavar="FILE:LINE",
                        help="pause here instead of at entry (repeatable)")
    parser.add_argument("-m", action="store_true", help="run a module instead of a script")
    parser.add_argument("command", nargs=argparse.REMAINDER, metavar="entry",
                        help="project script or module followed by its arguments")
    args = parser.parse_args()
    if args.command[:1] == ["--"]:
        args.command.pop(0)
    if not args.command:
        parser.error("请指定项目脚本或模块")
    if not 0 <= args.port <= 65535:
        parser.error("端口必须在 0 到 65535 之间")
    if args.record and args.record.suffix.lower() not in (".html", ".json"):
        parser.error("--record 需要 .html 或 .json 文件名")
    if find_spec("debugpy") is None:
        parser.error("请在当前 Python 环境安装 debugpy（python -m pip install debugpy）")
    try:
        # Keep interpreter switches separate from program arguments (including '--').
        flags = (sys.orig_argv[1:-len(sys.argv)] if hasattr(sys, "orig_argv")
                 else subprocess._args_from_interpreter_flags())
        if flags[-1:] == ["--"]:
            flags.pop()
        entry, *arguments = args.command
        launch = dict(args=arguments, pythonArgs=flags)
        if args.m:
            launch["module"] = entry
        else:
            script = resolve(entry)
            if not script.is_file():
                parser.error("请指定项目中的脚本文件")
            launch["program"] = str(script)
        points = {}
        for spec in args.break_at:
            name, _, line = spec.rpartition(":")
            if not name or not line.isdecimal() or not name.endswith(".py"):
                parser.error(f"断点格式应为 file.py:line，收到 {spec}")
            name = resolve(name).relative_to(Path.cwd().resolve()).as_posix()
            if not 1 <= int(line) <= len(browse(name)):
                parser.error(f"断点超出源码范围 {spec}")
            points.setdefault(name, []).append(int(line))
        session = Session(launch, points, recording=bool(args.record))
        try:
            if args.record:
                return record(session, args.record)
            else:
                serve(session, args.port)
        finally:
            session.close()
    except (OSError, EOFError, ValueError, RuntimeError, SyntaxError) as exc:
        parser.error(str(exc))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
