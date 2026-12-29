"""Executed in an isolated namespace in the selected debugpy frame."""
import json
import sys
import types
from itertools import islice


def array_kind(value):
    # Do not import either library or probe arbitrary objects for properties.
    for module, name in (("torch", "Tensor"), ("numpy", "ndarray")):
        cls = vars(sys.modules[module]).get(name) if module in sys.modules else None
        if cls is not None and cls in type(value).__mro__:
            return name


def describe(value):
    """Return display text and whether this is a simple editable literal."""
    cls = type(value)
    if cls in (int, float, bool, str, bytes, type(None)):
        if cls is int and value.bit_length() > 2048:
            return f"int ({value.bit_length()} bits)", False
        text = repr(value[:161] if cls in (str, bytes) else value)
        return (text, True) if len(text) <= 160 else (text[:160] + "…", False)
    kind = array_kind(value)
    if kind:
        dims = tuple(value.shape)
        dtype = str(value.dtype).removeprefix("torch.")
        device = f" · {value.device}" if kind == "Tensor" else ""
        if kind == "Tensor" and value.requires_grad:
            device += " · grad"
        return f"{cls.__name__} {dims} · {dtype}{device}", False
    for base in (list, dict, tuple):
        if base in cls.__mro__:
            return f"{cls.__name__} ({base.__len__(value)})", False
    return cls.__name__, False


def summary(scope):
    values, objects, scalar_types = {}, {}, {}
    for name, value in scope.items():
        if not isinstance(name, str) or name.startswith("__") or name.startswith("@"):
            continue
        if type(value) in (types.ModuleType, types.FunctionType, types.BuiltinFunctionType, type):
            continue
        try:
            text, scalar = describe(value)
        except Exception:
            text, scalar = type(value).__name__, False
        (values if scalar else objects)[name] = text
        if scalar:
            scalar_types[name] = type(value).__name__
    return dict(vars=values, objects=objects, scalarTypes=scalar_types)


def inspect_frame(scope, path, offset, start):
    try:
        if isinstance(path, str):
            result = definition(scope, path)
        else:
            result = expand(scope, path, offset, start) if path else summary(scope)
    except Exception as exc:
        result = dict(error=str(exc)[:200] or type(exc).__name__)
    return json.dumps(result, ensure_ascii=False)


# On-demand inspection
def members(value):
    for base in (list, tuple):
        if base in type(value).__mro__:
            return enumerate(base.__iter__(value)), base.__len__(value)
    if dict not in type(value).__mro__:
        try:
            value = object.__getattribute__(value, "__dict__")
        except AttributeError:
            return iter(()), 0
    if not isinstance(value, dict):
        return iter(()), 0
    return iter(dict.items(value)), dict.__len__(value)


def tile(value, kind, start):
    shape = tuple(value.shape)
    if any(n == 0 for n in shape):
        return dict(note="空数组")
    if kind == "Tensor":
        if value.device.type == "meta" or str(value.layout) != "torch.strided":
            return dict(note="此张量没有可直接读取的稠密数据")
        value = value.detach()
    if not start:
        start = [0] * len(shape)
    if len(start) != len(shape) or any(i < 0 or i >= n for i, n in zip(start, shape)):
        raise ValueError("起点需要为每个维度指定一个有效索引")
    # Slice before tolist, including on CUDA and non-contiguous views.
    region = list(start[:-2])
    for i, n in zip(start[-2:], shape[-2:]):
        region.append(slice(i, min(i + 4, n)))
    block = (value[tuple(region)] if region else value).tolist()
    rows = block if len(shape) >= 2 else [block] if shape else [[block]]
    return dict(start=start, rows=[[describe(x)[0] for x in row] for row in rows])


def expand(scope, path, offset, start):
    value = scope[path[0]]
    for index in path[1:]:
        items, _ = members(value)
        value = next(islice(items, index, index + 1))[1]
    kind = array_kind(value)
    if kind:
        return tile(value, kind, start)
    if type(value) in (str, bytes):
        return dict(note=repr(value[:2000]) + ("…" if len(value) > 2000 else ""))
    if "numpy" in sys.modules and isinstance(value, sys.modules["numpy"].generic):
        return dict(note=describe(value.item())[0])
    items, total = members(value)
    rows = []
    for key, child in islice(items, offset, offset + 20):
        label = describe(key)[0] if type(key) is not str else key[:120]
        text, scalar = describe(child)
        rows.append([label, text, not scalar])
    return dict(items=rows, total=total)


def definition(scope, symbol):
    """Resolve names without calling model code, properties or __getattr__."""
    import inspect

    root, *attrs = symbol.split(".")
    obj = scope[root]
    for attr in attrs:
        try:
            obj = inspect.getattr_static(obj, attr)
        except AttributeError:
            # nn.Module registers child layers in _modules.
            obj = object.__getattribute__(obj, "__dict__")["_modules"][attr]
    if isinstance(obj, type):
        return dict(file=inspect.getsourcefile(obj), line=inspect.getsourcelines(obj)[1])
    if isinstance(obj, (classmethod, staticmethod, types.MethodType)):
        obj = obj.__func__
    if not isinstance(obj, types.FunctionType):
        name = "forward" if any(c.__module__ == "torch.nn.modules.module" for c in type(obj).__mro__) else "__call__"
        obj = inspect.getattr_static(type(obj), name)
    if not isinstance(obj, types.FunctionType):
        return {}
    return dict(file=obj.__code__.co_filename, line=obj.__code__.co_firstlineno)
