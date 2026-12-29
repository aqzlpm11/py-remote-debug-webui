"""Read-only project information. No model client or project imports."""
import ast
import json
import os
import re
import time
from pathlib import Path

from session import browse, resolve


def files():
    """Called only when opening quick search or resolving a cross-file import."""
    paths = []
    skip = {".git", ".hg", ".svn", ".venv", "venv", "__pycache__", "node_modules",
            ".mypy_cache", ".pytest_cache", ".tox", ".ruff_cache"}
    for root, dirs, names in os.walk("."):
        base = Path(root)
        dirs[:] = [d for d in dirs if d not in skip and not (base / d).is_symlink()]
        for name in names:
            path = base / name
            if not path.is_symlink():
                paths.append(path.as_posix())
    return sorted(paths, key=str.casefold)


def symbols(path, lines):
    """Small, per-file index shared by live navigation and standalone replays."""
    definitions, imports = [], {}
    try:
        tree = ast.parse("\n".join(lines))
    except (SyntaxError, ValueError, RecursionError):
        return dict(defs=[], imports={})

    # Each occurrence carries its lexical scope. Columns use the browser's UTF-16
    # offsets, while Python's AST counts UTF-8 bytes.
    scopes = [["<module>", 1, len(lines)]]
    refs = {}

    def occurrence(node, name, scope, role):
        source = lines[node.lineno - 1]
        col = node.col_offset
        if not source.isascii():
            prefix = source.encode()[:col].decode()
            col = len(prefix.encode("utf-16-le")) // 2
        refs.setdefault(name, []).append([node.lineno, col, scope, role])

    def visit(node, scope=0, prefix=""):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            prefix += node.name
            definitions.append([prefix, node.lineno, node.end_lineno])
            prefix += "."
            scope = len(scopes)
            scopes.append([node.name, node.lineno, node.end_lineno])
            if not isinstance(node, ast.ClassDef):
                args = node.args
                for arg in [*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg]:
                    if arg:
                        occurrence(arg, arg.arg, scope, "param")
            for stmt in node.body:
                visit(stmt, scope, prefix)
            return
        if isinstance(node, (ast.Lambda, ast.ListComp, ast.DictComp, ast.SetComp, ast.GeneratorExp)):
            scope = len(scopes)
            scopes.append(["", node.lineno, node.end_lineno])
        if isinstance(node, ast.Name):
            occurrence(node, node.id, scope, "write" if isinstance(node.ctx, ast.Store) else "read")
        elif isinstance(node, ast.Import):
            for part in node.names:
                base = part.name.split(".")[0]
                imports[part.asname or base] = part.name if part.asname else base
        elif isinstance(node, ast.ImportFrom):
            parts = list(Path(path).parts[:-node.level]) if node.level else []
            if node.module:
                parts.append(node.module)
            for part in node.names:
                imports[part.asname or part.name] = ".".join([*parts, part.name])
        for child in ast.iter_child_nodes(node):
            visit(child, scope, prefix)

    try:
        visit(tree)
    except RecursionError:
        return dict(defs=[], imports={})
    return dict(defs=definitions, imports=imports, scopes=scopes, refs=refs)


def read_route(path):
    entries = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(entries, list) or not entries:
        raise ValueError("路线应为非空 JSON 数组")
    result = []
    for item in entries:
        if (not isinstance(item, dict) or not isinstance(item.get("file"), str)
                or type(item.get("line")) is not int or not isinstance(item.get("note"), str)):
            raise ValueError("路线中的每一项需要 file、line 和 note")
        name = resolve(item["file"]).relative_to(Path.cwd().resolve()).as_posix()
        if not name.endswith(".py") or not 1 <= item["line"] <= len(browse(name)):
            raise ValueError(f"无效的路线位置 {name}:{item['line']}")
        result.append(dict(file=name, line=item["line"], note=item["note"][:400]))
    return result


PRIVATE = re.compile(r"passw(?:or)?d|secret|token\b|api[_-]?key|authorization|credential|private[_-]?key", re.I)


def safe(text, size=300):
    return "[redacted]" if PRIVATE.search(text) else text[:size]


def scalar(name, value):
    if PRIVATE.search(name):
        return "[redacted]"
    return "[string]" if value.startswith(("'", '"', "b'", 'b"')) else safe(value)


def check_frame(state, data):
    if state["status"] != "paused" or data.get("revision") != state["revision"]:
        raise ValueError("暂停位置已改变，请重新获取现场")
    index = data["frame"]
    if type(index) is not int or not 0 <= index < len(state["frames"]):
        raise ValueError("无效栈帧")
    return state["frames"][index]


def interval(pair, limit=2_000_001):
    first, last = pair
    if type(first) is not int or type(last) is not int or not 1 <= first <= last <= limit:
        raise ValueError("无效行号范围")
    return [first, last]


def destination(state, view, data):
    """Resolve a single navigation request without touching the debuggee."""
    current = view if view and view["revision"] == state["revision"] else {}
    index = data.get("frame", current.get("frame", 0))
    target = dict(frame=index, revision=data.get("revision", state["revision"]))
    frame = check_frame(state, target)
    if "file" not in data and "frame" not in data:
        raise ValueError("请指定 file 或 frame")
    path = resolve(data.get("file", frame["file"]))
    if not path.is_file():
        raise ValueError("请指定项目内的文本文件")
    name = path.relative_to(Path.cwd().resolve()).as_posix()
    size = len(browse(name))
    line = data.get("line", frame["line"] if "file" not in data else 1)
    interval([line, line], size)
    first, last = interval(data.get("highlight", [line, line]), size)
    if not first <= line <= last or last - first >= 200:
        raise ValueError("高亮范围应包含目标行，最多 200 行")
    return dict(target, file=name, line=line, highlight=[first, last])


def view_at(state, data):
    """Copy only bounded, explicitly shared page fields, never editor drafts."""
    check_frame(state, data)
    name = resolve(data["file"]).relative_to(Path.cwd().resolve()).as_posix()
    line = data["line"]
    interval([line, line])
    view = dict(frame=data["frame"], file=name, line=line, revision=state["revision"], updated=time.time())
    for key in ("visible", "highlight"):
        if data.get(key):
            view[key] = interval(data[key])
    if type(data.get("navigation")) is int:
        view["navigation"] = data["navigation"]
    focus = data.get("focus") or {}
    info = dict(type=safe(focus.get("type", "line"), 32))
    for key in ("name", "text"):
        if key in focus:
            info[key] = safe(focus[key], 1200 if key == "text" else 240)
    if "lines" in focus:
        info["lines"] = interval(focus["lines"])
    for key in ("index", "start", "path"):
        if key in focus:
            parts = focus[key][:65]
            if key == "path" and parts:
                parts[0] = safe(parts[0])
            if all(type(n) is int and n >= 0 for n in (parts[1:] if key == "path" else parts)):
                info[key] = parts
    view["focus"] = info
    view["expanded"] = [safe(label, 240) for label in data.get("expanded", [])[:40]]
    view["slices"] = {safe(label, 240): start for label, start in list(data.get("slices", {}).items())[:20]
                      if isinstance(start, list) and len(start) <= 64 and all(type(n) is int and n >= 0 for n in start)}
    return view


def interaction(action, frame, data, result, revision):
    info = dict(file=frame["file"], line=frame["line"], frame=data["frame"], revision=revision)
    if action == "set":
        name = data["name"]
        return dict(info, name=name, before=scalar(name, frame["vars"][name]),
                    after=scalar(name, result.partition(" = ")[2]))
    expression = safe(data["expression"], 600)
    return dict(info, expression=expression, result=scalar(expression, result)
                if expression != "[redacted]" else "[redacted]")


def location(name, line):
    result = dict(file=name, line=line)
    if not name.endswith(".py"):
        return result
    try:
        lines = browse(name)
    except (OSError, ValueError, SyntaxError):
        return result
    start = max(1, line - 3)
    result["firstLine"] = start
    result["source"] = [safe(s) for s in lines[start - 1:line + 3]]
    return result


def context(state, view, recent, interactions):
    """Small snapshot of a single revision, never a dump of the control API."""
    out = dict(status=state["status"], revision=state["revision"], exitCode=state.get("exitCode"),
               breakpoints={k: v for k, v in state["bp"].items() if v})
    if state["status"] != "paused":
        return out
    frames = state["frames"]
    out["reason"] = state["reason"]
    if state.get("exception"):
        message = state["exception"]
        out["exception"] = "[redacted]" if PRIVATE.search(message) else message[:400]
    if not frames:
        return out
    out.update(interactions)
    out["stack"] = [{k: f[k] for k in ("file", "line", "name")} for f in frames[:50]]
    top = frames[0]
    out["execution"] = dict(location(top["file"], top["line"]), function=top["name"])
    current = view and view["revision"] == state["revision"]
    out["view"] = None
    if current:
        out["view"] = dict(view, **location(view["file"], view["line"]))
        out["focus"] = out["view"].pop("focus")
    out["recent"] = recent[-5:]
    index = view["frame"] if current else 0
    out["frame"] = index
    selected = frames[index]
    values = {**selected.get("vars", {}), **selected.get("objects", {})}
    focus_name = (out.get("focus") or {}).get("name")
    if focus_name in values:
        values = {focus_name: values[focus_name], **values}
    out["variables"] = {k: scalar(k, v) for k, v in list(values.items())[:80]}
    return out
