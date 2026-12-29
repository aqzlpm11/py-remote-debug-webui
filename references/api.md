# 在线调试 HTTP 接口

用终端第一行的完整网页链接作为 `base`，保留末尾的 `/`。路径相对项目根目录，行号从 1 开始，栈帧和变量索引从 0 开始。POST 发送 JSON，检查 HTTP 状态和响应中的 `error`。以下示例只用 Python 标准库。

```python
import json, os, time
from urllib.request import Request, urlopen

base = os.environ["DEBUG_WEB_URL"].rstrip("/") + "/"

def call(endpoint="context", **data):
    body = json.dumps(data).encode() if data else None
    req = Request(base + endpoint, body, {"Content-Type": "application/json"})
    with urlopen(req, timeout=35) as response:
        reply = json.load(response)
    if "error" in reply:
        raise RuntimeError(reply["error"])
    return reply

ctx = call()
```

`DEBUG_WEB_URL` 供示例与陪伴助手读取链接。服务无需额外配置。链接是凭据，不要提交到仓库或发到公共日志。

## Observe · GET context

也可以直接 GET 终端第二行 `Context` 后面的独立链接。它只允许读取同一份摘要，不能拼接其他接口。

- `status` 为 `running`、`paused`、`finished` 或 `stopped`。`revision` 标识现场版本，`breakpoints` 是按文件划分的断点。暂停时查看 `reason` 和可能存在的 `exception`。
- `execution` 是实际暂停的项目栈顶。`stack` 最多返回 50 帧。`frame` 是网页选中的帧，缺省为 0。`variables` 是该帧已加载的最多 80 个摘要。
- `view` 是本次暂停收到的最近一次网页快照，含 `file`、`line`、可见范围 `visible`、`frame`、展开项 `expanded`、切片起点 `slices` 和 Unix 秒数 `updated`。`line` 是定位行，滚动后可能在可见区外。`view` 为空时没有该版本的网页回报。建议仅打开一个调试标签页，多页共用最近一次回报。
- `focus` 表示最近一次明确操作。代码选区有 `lines` 和 `text`，变量有 `name` 和可用于展开的 `path`，Tensor 还可有起点 `start` 和点击坐标 `index`。`recent` 最多保留五个位置。`last_evaluation` 和 `last_edit` 是最近成功操作，注意各自的版本。
- 浏览更新合并约 100 ms。页面不上传未提交的输入。代码片段、选区和求值结果仅做有限遮盖，仍可能含敏感内容。

## Navigate · POST navigate

在暂停时发送文件和目标行，或只发送 `frame` 跳到对应调用点。也可同时指定文件、行和变量面板使用的帧。`highlight` 是包含目标行的闭区间，最长 200 行，默认只标出目标行。一次只保留最新导航。

```python
cmd = call("navigate", revision=ctx["revision"], file="model.py",
           line=42, highlight=[40, 44])
for _ in range(10):
    time.sleep(0.15)
    current = call()
    if current["revision"] != ctx["revision"]:
        break
    if (current.get("view") or {}).get("navigation") == cmd["id"]:
        print("网页已定位")
        break
```

收到 `id` 表示服务已接收。只有回读匹配的 `view.navigation` 才能确认网页已应用。未确认时检查页面和当前版本。导航不推进执行。

## Inspect · POST inspect

| action | 其他字段 | 返回内容 |
| --- | --- | --- |
| `files` | 无 | `files` 为快速查找列表，跳过常见依赖和缓存目录 |
| `browse` | `path`，根目录用空字符串 | `items` 为目录项或文本行，文件上限 2 MB |
| `symbols` | `path` | 静态 `defs` 和 `imports` |
| `definition` | `revision, frame, file, symbol` | `result` 为该帧内符号的项目定义或空值 |
| `locals` | `revision, frame` | `result.vars` 和 `result.objects` |
| `expand` | `revision, frame, path`，可选 `offset, start` | `result` 为子项、切片或说明 |
| `eval` | `revision, frame, expression` | `result` 为 Python 表达式结果，可能有副作用 |

```python
ctx = call()
here = dict(revision=ctx["revision"], frame=ctx["frame"])
tile = call("inspect", action="expand", path=["features"], start=[1, 2, 1], **here)
```

对象每页最多 20 项，`items` 每项为 `[标签, 摘要, 可展开]`。路径以变量名开头，后续为成员序号（`offset + 页内下标`），例如 `["box", 0, 2]`。Tensor 和 NumPy 数组用各维起点 `start`，默认全零，返回末两维最多 4 × 4 的 `rows`。

## Control · POST control

- `setBreakpoints` 用 `file` 和 `lines` **替换单个文件的全部断点**。保留用户原有断点时先取并集，清空用 `[]`。检查 `result` 中实际生效的行。
- `stepIn`、`next`、`stepOut`、`continue` 需要暂停时的 `revision`，始终推进执行线程。
- `set` 需要 `revision, frame, name, expression`，只接受局部标量和 Python 字面量。字符串值要带 Python 引号。
- `pause` 暂停运行，`stop` 结束任务，`restart` 用当前断点重新启动，`shutdown` 同时关闭服务。

```python
ctx = call()
points = set(ctx["breakpoints"].get("model.py", []))
call("control", action="setBreakpoints", file="model.py", lines=sorted(points | {42}))
```

每次停止到新位置、成功求值或改值后重新读取 `context`。若返回 `running`，稍后按需查询。遇到版本变化或超时先核实状态，避免重复执行。

## Chat · POST chat

仅使用完整网页链接。每个调试服务支持一位等待的 Agent 和一个未回答问题。面板默认收起。对话不进入只读摘要或离线录制。

```python
question = call("chat", wait=True, timeout=25)
if question["status"] == "question":
    # 示例回答。实际使用时先根据 question["question"] 和 question["context"] 完成分析。
    following = call("chat", reply_to=question["id"], answer="请看 model.py:42 的赋值。", wait=True)
```

- `wait` 默认 `true`。没有未回答问题时，网页变为可发送，请求挂起。返回 `status=question` 时包含 `id`、`question` 和冻结的 `context`。提问最多 2000 字。单步或重启被调试程序后，旧快照仍对应原版本。
- `reply_to` 和 `answer` 一起发送。回答最多 8000 字，支持基础 Markdown、表格和代码块。网页将原始 HTML 当作文本显示。回答提交后立即通知网页。默认继续等下一问，设置 `wait=false` 则返回并退出陪伴。单独发送 `{"wait":false}` 可结束当前等待。服务仍可继续调试。
- `timeout` 为 1–300 秒，默认 25 秒。客户端超时应更长。收到 `timeout` 说明本次请求已处理，用新的等待请求续等。等待进程断开或超时后发送按钮停用，网页中的未发送草稿保留到页面关闭或刷新。
- 网络故障后重连同一地址，尚未回答的问题按原编号重新交付。回传结果不确定时重试相同编号和回答，服务会在最近 10 轮内去重。已撤回或编号不匹配的回答会返回 `error`。撤回无法中断 Agent 已经开始的操作。
- 新等待取代旧等待，旧请求返回 `replaced`，关闭服务时返回 `closed`。这两种情况都应停止续等。Agent 分析问题时没有挂起的 HTTP 连接，网页只能显示等待回复。长时间无回复时可重连或撤回。
- 对话仅在本次服务进程的内存中保存。刷新网页会恢复最近 10 轮，关闭服务后清空。完整调试链接的持有者能读取和回复问题，请妥善保管。

### 可点击的源码和图解

正文或行内代码中的 `src/model.py:12` 和 `src/model.py:12-18` 可以点击。路径相对项目根目录，建议用正斜杠，引用与中文正文用空格隔开。点击只改变网页位置，不推进调试。

使用带 `mermaid` 标签的代码块绘制基础 `flowchart` 或 `graph`，支持 LR、RL、TD、TB、BT，推荐 LR。节点标签内的第一个源码引用作为跳转目标。行号范围上限 200 行。图表上限 40 个节点、72 条边、5000 字符。省略样式和交互指令。复杂子图、其他图表类型和解析失败的内容按源码显示。示例见 [Skill](../SKILL.md#阅读和讲解代码)。

只在网页显示回答时从本机加载 Markdown 与图表组件。当前调试现场仍通过 `context` 读取。新录制的回放包含文件的静态作用域和变量索引，可以悬停和跳转，不包含在线对话。
