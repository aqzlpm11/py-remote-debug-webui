# Python Remote Debug WebUI

在浏览器里单步运行本机或 SSH 主机上的 Python 示例。实时模式可以打断点、查看变量、切换调用栈、求值和临时改值。离线模式从 JSON 回看一次运行，可以向前走，也可以往回看。

界面用原生 HTML、CSS、JavaScript 编写，后端使用 Python 标准库和 debugpy。不需要 Node.js、桌面 IDE 或远端 Web 端口。当前提供训练和 HTTP 推理两个固定入口，适合学习和验证调试流程。

## 选一种方式开始

| 使用场景 | 操作 |
| --- | --- |
| 直接看效果 | 下载并打开 [walkthrough.html](walkthrough.html)，内置一段 29 步的离线记录 |
| 本机实时调试 | 安装 debugpy，运行 `python live.py` |
| 远程实时调试 | 先同步示例，再运行 `python live.py --ssh my-server` |
| 保存完整步骤 | `python live.py --record train`，生成 `train.steps.json` |

### 本机试用

使用 Python 3.10 以上，在项目根目录执行。建议使用独立虚拟环境。

```sh
python -m pip install debugpy
python live.py --check
python live.py
```

打开 [本机 WebUI](http://127.0.0.1:18761/)，选择「训练示例」，点击「启动」。示例只用 CPU。首次命中 `train.py:12` 时，可以尝试以下操作。

1. 输入 `x + target` 点击「求值」，应得到 `8.0`。求值使用当前选中的栈帧。
2. 点击右侧的 `weight`，输入 `10.0` 并点「应用修改」。执行一次「单步跳过」，新的权重是 `6.5`。重启后初值恢复为 `0.0`。
3. 点「继续」进入第二轮，点「单步进入」跟到 `model.py`。在第 8 行添加断点，再点「继续」。选择调用栈里的 `train`，可查看上层的 `step`。
4. 切换到推理示例，重新启动。程序会自动向回环地址发出请求，无需外部客户端。

**表达式会在目标进程内执行 Python，函数调用可能产生副作用。** 只运行可信表达式。修改变量支持数字、布尔值、带引号的字符串和字节串。改动只作用于当前进程，产生的文件或其他外部副作用不会自动撤销。

### SSH 调试

将 `my-server` 替换为已授权的 SSH 别名。远端需要 Python、debugpy 和 tar。本机仅需 Python 和 OpenSSH。同步只覆盖远端 `~/py-remote-debug-webui-live/` 中的助手和四份示例源码，执行前确认目录可用。

```sh
python live.py --ssh my-server --sync
python live.py --ssh my-server
```

仍使用本机浏览器访问相同地址。启动会核对源码摘要。关闭标签页会保留会话，「停止」结束任务，「关闭服务」同时退出本机服务。请勿把单用户服务暴露到公网，也不要在不可信的共享电脑上运行。

### 离线回放

```sh
python live.py --record train
python live.py --ssh my-server --record serve --output inference.steps.json
```

用浏览器打开 [walkthrough.html](walkthrough.html)，点击「打开记录」选择生成的文件。浏览器在本地读取数据。可拖动进度条、点击「上一帧」、设置回放断点和切换栈帧。离线页无法执行命令或改变原进程。更多细节见[录制格式与限制](docs/replay.md)。

## 项目地图

- [运行和排障](docs/remote.md) · [示例说明](example/README.md) · [迭代规划](PLAN.md)
- [网页](live.html) · [启动入口和 HTTP 服务](live.py) · [调试助手](worker.py) · [本机集成测试](tests/test_live.py)
- [其他 IDE 方案](docs/alternatives.md) · [可选的 VS Code 配置](.vscode/launch.json)

本机安装 debugpy 后执行 `python -m unittest discover -s tests -v`。测试启动实际 Python 子进程，使用本机回环网络，不连接 SSH。
