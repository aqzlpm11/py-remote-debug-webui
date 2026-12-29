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

from chat import Chat
from project import context, destination, files, interaction, read_route, symbols, view_at
from session import Session, browse, resolve


def page():
    # Directory launches and zipapps expose the same resource loader.
    return __spec__.loader.get_data(str(Path(__file__).with_name("ui.html")))


def record(session, dest, route):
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
    index = {name: symbols(name, lines) for name, lines in sources.items()}
    payload = json.dumps(dict(version=1, label=session.state["label"], sources=sources,
                              symbols=index, route=[p for p in route if p["file"] in sources],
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


def serve(session, port, route):
    prefix = "/" + secrets.token_urlsafe(24) + "/"
    reader = "/context/" + secrets.token_urlsafe(24)
    view = None
    recent, interactions = [], {}
    lock = threading.Condition()
    # A single pending command, not a log. Browser steps never wake the listener.
    event = dict(version=0, change=0, navigation=None)
    inspect = {"files", "symbols", "browse", "locals", "definition", "expand", "eval"}
    control = {"setBreakpoints", "stepIn", "next", "stepOut", "continue", "pause",
               "set", "restart", "start", "stop", "shutdown"}

    def publish(target=None):
        event["version"] += 1
        if target:
            target["id"] = event["version"]
        else:
            event["change"] = event["version"]
        event["navigation"] = target
        lock.notify_all()

    def chat_changed():
        # Wake the existing page listener without triggering a debug state refresh.
        event["version"] += 1
        event["chatVersion"] = event["version"]
        lock.notify_all()

    chat = Chat(lock, chat_changed)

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
            try:
                self.wfile.write(body)
            except ConnectionError:
                pass  # The tab closed during a long poll.

        def do_GET(self):
            if self.headers.get("Host") != host:
                return self.send_error(404)
            if self.path in (reader, prefix + "context"):
                with lock:
                    session.poll(0.01)
                    body = json.dumps(context(session.state, view, recent, interactions), ensure_ascii=False).encode()
                return self.reply(body, "application/json")
            if self.path in (prefix + "answers.js", prefix + "bridge.js", prefix + "vendor/markdown.js", prefix + "vendor/diagram.js"):
                asset = Path(__file__).parent / self.path[len(prefix):]
                return self.reply(__spec__.loader.get_data(str(asset)), "text/javascript")
            if self.path != prefix:
                return self.send_error(404)
            self.reply(page(), "text/html")

        def dispatch(self, action, data):
            nonlocal view
            if action == "files":
                return dict(files=files())
            if action == "symbols":
                index = symbols(data["path"], browse(data["path"]))
                if not data.get("bindings"):
                    index.pop("refs", None)
                    index.pop("scopes", None)
                return index
            if action == "browse":
                return dict(items=browse(data["path"]))
            with lock:
                state = session.state
                if action == "watch":
                    since = data["since"]
                    lock.wait_for(lambda: event["version"] != since or chat.closed, timeout=15)
                    update = event.copy()
                    if event.get("chatVersion", 0) > since:
                        update["chat"] = chat.snapshot()
                    return update
                if action == "chat":
                    return chat.exchange(data, self.connection)
                if action == "ask":
                    def capture():
                        if data["revision"] != state["revision"] or data["status"] != state["status"]:
                            raise ValueError("调试现场已改变，请确认后重新发送")
                        current = view_at(state, data["view"]) if data.get("view") else view
                        return context(state, current, recent, interactions)
                    return chat.ask(data, capture)
                if action == "cancelQuestion":
                    chat.finish(data["id"], None)
                    chat_changed()
                    return dict(ok=True)
                if action == "navigate":
                    target = destination(state, view, data)
                    publish(target)
                    return target
                if action == "view":
                    view = view_at(state, data)
                    if event["navigation"] and view.get("navigation") == event["navigation"]["id"]:
                        event["navigation"] = None
                    spot = {k: view[k] for k in ("file", "line", "frame", "revision")}
                    if not recent or spot != recent[-1]:
                        recent[:] = recent[-4:] + [spot]
                    return dict(ok=True)
                if action == "context":
                    return context(state, view_at(state, data), recent, interactions)
                frames = state["frames"]
                result = session.act(data)
                if action in ("expand", "definition"):
                    return dict(result=result)
                if action in ("start", "restart"):
                    recent.clear()
                    interactions.clear()
                if action in ("eval", "set"):
                    kind = "last_evaluation" if action == "eval" else "last_edit"
                    interactions[kind] = interaction(action, frames[data["frame"]], data, result, state["revision"])
                if action == "shutdown":
                    event["closed"] = chat.closed = True
                    lock.notify_all()
                if (action in control or action in ("eval", "bp")) and not data.get("browser"):
                    publish()
                return dict(state, result=result, route=route, change=event["change"])

        def do_POST(self):
            endpoint = self.path.removeprefix(prefix)
            if (self.headers.get("Host") != host or not self.path.startswith(prefix)
                    or endpoint not in ("api", "navigate", "inspect", "control", "chat")
                    or self.headers.get("Origin", origin) != origin
                    or self.headers.get_content_type() != "application/json"):
                return self.send_error(403)
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 65536:
                    raise ValueError()
                data = json.loads(self.rfile.read(size))
                action = endpoint if endpoint in ("navigate", "chat") else data["action"]
                if (not isinstance(action, str) or not isinstance(data, dict)
                        or endpoint == "inspect" and action not in inspect
                        or endpoint == "control" and action not in control):
                    raise ValueError()
            except (ValueError, KeyError, TypeError):
                return self.send_error(400)
            try:
                response = self.dispatch(action, data)
                # Keep agent replies small. The web app uses /api for rendering.
                if endpoint in ("control", "inspect") and "frames" in response:
                    if action == "locals":
                        response["result"] = response["frames"][data["frame"]]
                    if action == "setBreakpoints":
                        response["result"] = response["bp"]
                    response = {k: response[k] for k in ("status", "revision", "result")}
            except (OSError, EOFError, ValueError, RuntimeError, SyntaxError,
                    KeyError, IndexError, TypeError, AttributeError) as exc:
                if endpoint != "api" or action in ("files", "symbols", "browse", "view", "context",
                                                      "expand", "definition", "navigate", "watch",
                                                      "chat", "ask", "cancelQuestion"):
                    response = dict(error=str(exc))
                else:
                    with lock:
                        response = dict(session.state, error=str(exc), route=route, change=event["change"])
            body = json.dumps(response).encode()
            self.reply(body, "application/json")
            if action == "shutdown" and "error" not in response:
                self.server.shutdown()

    with ThreadingHTTPServer(("127.0.0.1", port), Handler) as server:
        host = f"127.0.0.1:{server.server_port}"
        origin = "http://" + host
        session.start()
        session.poll(0.5)
        print(origin + prefix, flush=True)
        print("Context " + origin + reader, flush=True)
        server.serve_forever()


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--port", type=int, default=0, help="HTTP port on 127.0.0.1 (default: automatic)")
    mode.add_argument("--record", type=Path, metavar="FILE", help="save a replay (.html or .json)")
    parser.add_argument("--route", type=Path, help="annotated breakpoints from a JSON file")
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
        route = read_route(args.route) if args.route else []
        points = {}
        for stop in route:
            points.setdefault(stop["file"], []).append(stop["line"])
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
                return record(session, args.record, route)
            else:
                serve(session, args.port, route)
        finally:
            session.close()
    except (OSError, EOFError, ValueError, RuntimeError, SyntaxError) as exc:
        parser.error(str(exc))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
