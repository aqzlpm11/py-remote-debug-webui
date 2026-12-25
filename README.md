# Python Remote Debug WebUI

在浏览器里单步运行本机或 SSH 主机上的 Python 项目。实时模式可以打断点、查看变量、切换调用栈、求值和临时改值。离线模式可以向前走，也可以往回看。

界面用原生 HTML、CSS、JavaScript 编写，后端使用 Python 标准库和 debugpy。项目模式下，Agent 负责启动，用户打开链接就能调试。仓库也附带训练和 HTTP 推理示例。

## 让 Agent 交付一个调试链接

提供已授权的 SSH 别名、项目绝对路径、Python 解释器路径和原启动命令。可以指定断点，省略时停在入口。例如「用 my-server 的 /srv/model 和 /opt/venv/bin/python 运行 python train.py --epochs 1，停在 train.py 第 42 行，给我网页链接」。

Agent 在工具目录执行以下命令。先确认目标环境已有 debugpy 和项目依赖。首次使用或助手更新时同步，项目模式只上传 worker.py，业务代码使用目标机上已有的版本。

```sh
python live.py --ssh my-server --python /opt/venv/bin/python --root /srv/model --sync
python live.py --ssh my-server --python /opt/venv/bin/python --root /srv/model --port 0 --break-at train.py:42 -- python train.py --epochs 1
```

保持进程运行，将首次暂停后打印的本机 URL 交给用户。`--port 0` 自动选空闲端口。需要离线回看时，可将上面第二行换成下面的命令，交付单个 HTML。录制会另行执行一次程序。

```sh
python live.py --ssh my-server --python /opt/venv/bin/python --root /srv/model --record project --output run.steps.html -- python train.py --epochs 1
```

- 本机项目省略 `--ssh` 和同步步骤。模块入口写作 `-- python -m package.train ...`。原命令参数放在最后，按参数传递，不执行 Shell 拼接、管道或重定向。只支持单进程 Python 脚本和模块。
- 用 `--cwd subdir` 指定工作目录，脚本相对工作目录，断点相对项目根目录。可重复使用 `--break-at path/to/file.py:42` 和 `--env KEY=value`。避免在命令行传递密钥。
- 页面按需展开目录，读取上限 2 MB 的文本，跳过符号链接。调试器显示项目内的栈帧。离线记录只含执行过的源码和停点快照。请勿公开含业务代码和变量的记录。

## 选一种方式开始

| 使用场景 | 操作 |
| --- | --- |
| 直接看效果 | 下载并打开 [walkthrough.html](walkthrough.html)，内置一段 29 步的离线记录 |
| 本机实时调试 | 安装 debugpy，运行 `python live.py` |
| 远程实时调试 | 先同步示例，再运行 `python live.py --ssh my-server` |
| 保存完整步骤 | `python live.py --record train`，生成 `train.steps.json` |

## 键盘操作

在线和离线均可按 `1` 继续、`2` 进入、`3` 跳过、`4` 跳出。点击源码选行后按 `5` 切换断点，未选行时使用当前高亮行。按 `?` 查看功能键和其他操作。

在线按 `/` 聚焦表达式框，`Enter` 提交，`Esc` 退出输入或取消编辑。离线用 `←` / `→` 回退或前进一帧，`Home` 回到开头。输入、编辑变量、选中文本、操作下拉框或进度条时暂停调试快捷键。按住数字键不会连续执行。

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
