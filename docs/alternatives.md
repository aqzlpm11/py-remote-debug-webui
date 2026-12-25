# 网页 IDE 选型调研（历史方案）

本文对比现成 IDE。文中的条件断点、Watch 和附加端口属于 VS Code 工作流。当前轻量版见[项目首页](../README.md)和[使用说明](remote.md)。

**建议先用 code-server + Python Debugger（debugpy）。** 让网页 IDE 和 Python 在同一个已分配的工作区运行，浏览器只访问一个经过认证的 HTTPS 地址。这样能在网页里打开整个项目、给尚未导入的模块打断点、启动训练或服务、跨文件单步、切换调用栈和查看变量。第一版无需编写自己的调试器。

[体验 29 个实测暂停点](../walkthrough.html) · [运行配置](../.vscode/launch.json) · [训练入口](../example/demo/train.py) · [推理入口](../example/demo/serve.py)

用浏览器打开 `walkthrough.html` 即可离线试用。先点「继续」到第 2 轮，再点「单步进入」和「单步跳过」，观察 `prediction`。录制数据来自这个目录下的 CPU 训练示例。回放只覆盖执行过的行和选定的数值变量，按钮按记录的调用栈导航，不会启动 Python 或连接机器。

## 先根据网络入口选方案

| 已有条件 | 首选方案 | 需要平台提供什么 |
| --- | --- | --- |
| 有内网 HTTPS、应用网关或平台提供的 Web 端口映射 | [code-server](https://coder.com/docs/code-server/guide) | 为每个用户提供隔离的运行环境、认证入口和 WebSocket 转发。可私有部署。 |
| 唯一入口是 JupyterLab 或 JupyterHub | [Jupyter Server Proxy](https://jupyter-server-proxy.readthedocs.io/en/stable/) + [jupyter-code-server](https://github.com/pc2/jupyter-code-server) | 在用户工作区预装 code-server 和代理插件。用户在 JupyterLab 启动器里点开 Web IDE，可保留原有平台入口。 |
| 个人开发机不能开放入站端口，允许外连微软隧道服务 | [VS Code Remote Tunnels](https://code.visualstudio.com/docs/remote/tunnels) + vscode.dev | 授权的主机端启动 `code tunnel`，同一 GitHub 或 Microsoft 账号认证后打开输出的网址。需允许 Azure 隧道出站，主机端进程要持续运行。 |
| 只有一个普通静态网页，没有运行任务、安装服务或接入计算节点的途径 | 先由平台提供执行入口 | 纯静态页面不能启动远程解释器。需要一次性配置镜像、作业模板或获准运行的服务，以及浏览器可达的通道。 |

**用户侧可以从头到尾只点网页。** 服务端仍要有一次部署权限。单独打开 [vscode.dev](https://code.visualstudio.com/docs/remote/vscode-web) 只能获得浏览器版的部分功能，调试远端 Python 需要接入后端。微软对 [VS Code Server 的使用范围](https://code.visualstudio.com/docs/remote/vscode-server) 有明确说明，适合个人连接，不用于提供共享托管服务。微软的 VS Code Server 与 Coder 的 code-server 是两个项目。

### 其他可复用的工具

| 工具 | 适用场景 | 选型判断 |
| --- | --- | --- |
| [OpenVSCode Server](https://github.com/gitpod-io/openvscode-server) | 已有平台负责身份认证和隔离 | 同样能在浏览器使用 VS Code 风格工作区。官方镜像默认不要求连接令牌，需要自行配置访问保护并验证 Python 扩展。 |
| [JupyterLab Debugger](https://jupyterlab.readthedocs.io/en/stable/user/debugger.html) | 执行主要在 Notebook 或支持调试的内核中完成 | 支持断点、调用栈和变量。若程序通常由 `python -m`、服务启动器或调度器启动，优先使用网页 IDE。 |
| [Debugium](https://github.com/Algiras/debugium) | 偏好独立调试面板，尤其希望查看历史停点 | 项目文档列有 debugpy、远程附加、多文件源码和停点时间线。完整项目树、从网页独立启动任务和权限隔离仍需实测。 |
| [Web-PDB](https://github.com/romanvm/python-web-pdb) | 在已知位置临时停下查看状态 | 可以在浏览器使用 PDB。项目文件管理和多套运行配置仍需要另外解决。 |

## 推荐架构

```text
浏览器
  │ HTTPS + WebSocket
  ▼
平台网关或 JupyterHub  ── 登录、工作区授权、连接超时
  │ 仅转发 Web IDE
  ▼
单用户隔离环境（使用实际分配的 CPU / GPU）
  ├─ code-server ── 项目树、搜索、编辑器、调试工具栏
  │    └─ Python Debugger 扩展 ── DAP ── debugpy ── Python 进程
  ├─ /workspace/project      同步后的代码和 .vscode 配置，可只读挂载
  └─ /workspace/output       日志、缓存和检查点，单独可写
```

[VS Code 工作区](https://code.visualstudio.com/docs/editing/workspaces/workspaces)负责文件树和项目搜索，[Python Debugger](https://github.com/microsoft/vscode-python-debugger)负责解释 Python 调试配置，通过[调试适配器协议 DAP](https://microsoft.github.io/debug-adapter-protocol/overview)控制执行。文件浏览独立于调用栈，所以启动前就能打开其他模块并预设断点。打开项目根目录，检查文件读取权限和 `files.exclude`，避免把数据集、权重目录一起纳入搜索索引。

关键是**把扩展、代码和目标进程放对位置**。网页内的 `127.0.0.1` 调试地址由服务端扩展使用，指向它所在的网络命名空间。若 IDE 在登录节点，训练在另一台计算节点，单靠共享磁盘无法附加。优先让调度器在计算节点的同一作业环境中启动 Web IDE 与 Python。跨容器场景需要另行设计受控通信，且只有源码路径不同才需要 `pathMappings`。路径映射无法解决网络不通或代码版本不一致。

### 平台一次性准备

以下是给镜像或作业模板的示例。假设 Linux、单人工作区、网关与 Web IDE 共享回环网络，且已按[安装说明](https://coder.com/docs/code-server/install)准备好 code-server 和目标 Python 环境。用户日常不用输入命令。

```bash
# 预装扩展，确保运行时用户能看到它们
code-server --install-extension ms-python.python
code-server --install-extension ms-python.debugpy

# 工作区的启动命令，网关只代理此 Web 服务
code-server --bind-addr 127.0.0.1:8080 --auth password --disable-proxy /workspace/project
```

- 通过平台的密钥管理机制提供登录凭据，别写入仓库或分享链接。网关需支持 HTTPS 和 WebSocket 升级。网关在另一台主机或独立网络时，需要平台提供仅网关可访问的私有路由。Jupyter 集成可由插件接管启动，避免重复启动两个实例。[访问配置](https://coder.com/docs/code-server/guide)
- code-server 默认使用 Open VSX。已查到 [Python](https://open-vsx.org/extension/ms-python/python) 和 [Python Debugger](https://open-vsx.org/extension/ms-python/debugpy) 条目。构建时验证平台架构、编辑器版本、Python 版本与扩展兼容性，再固定通过验收的组合。离线环境可在构建时安装匹配的 VSIX。[扩展与端口代理说明](https://coder.com/docs/code-server/FAQ)
- 仅在本地修改源码和配置，经授权同步后再运行。可将项目只读挂载，给用户目录、缓存和输出目录保留写权限。断点由 IDE 管理，不需要在源码里插入 `breakpoint()`。调试期间不要覆盖正在运行的源码。
- Web IDE 内含终端，调试控制台也可以执行表达式。按可执行代码的权限管理访问，使用独立低权限账号和隔离容器，不把不同用户放在同一调试网络里。禁用不必要的端口代理，避免转发调试端口。[debugpy 官方安全提示](https://github.com/microsoft/debugpy#debugging-a-script-file)
- 调试任务使用独立输出路径和资源配额。平台保留停止任务的网页按钮及超时回收策略。单独验证刷新、断网、再连接和停止后的行为，避免浏览器关闭后仍有任务长期占用 GPU。

### 用户每天怎么用

1. 浏览器登录工作区，在资源管理器打开包含 `.vscode/launch.json` 的项目根目录。通过 **Python: Select Interpreter** 选择装有项目依赖的解释器。部署时也可在配置的 `python` 字段固定环境路径。
2. 在源文件的行号左侧点击添加断点。右键可设条件，例如 `step == 2`。切到“运行和调试”，选目标配置，点击绿色启动按钮。
3. 暂停后看执行行、局部变量和调用栈。在监视面板添加表达式，选择上层栈帧查看调用者的变量。工具栏可继续、暂停、单步进入、单步跳过、单步跳出和停止。浏览器可能占用 F5 或 F11，直接点按钮即可。[调试操作](https://code.visualstudio.com/docs/debugtest/debugging) · [Python 运行配置](https://code.visualstudio.com/docs/python/debugging)
4. 需要修改程序时，在本地改好并同步，再启动新会话。训练任务使用单独的调试配置，避免误覆盖正式检查点。

## 两种启动模式

**Launch 适合从网页直接启动。** 选择本目录的[示例配置](../.vscode/launch.json)即可。普通独立脚本用“当前 Python 文件”，会在入口暂停。包含相对导入的包使用对应模块配置。将真实项目的命令转换为以下字段并在本地保存配置。

| 原运行方式 | 对应字段 |
| --- | --- |
| `python train.py --epochs 1` | `"program": "${workspaceFolder}/train.py"`，`"args": ["--epochs", "1"]` |
| `python -m package.train --config small.yaml` | `"module": "package.train"`，`"args": ["--config", "small.yaml"]` |
| `python -m uvicorn app:app --workers 1` | `"module": "uvicorn"`，`"args": ["app:app", "--workers", "1"]`。单进程调试时关闭热重载。 |
| 想跟进第三方 Python 包 | 将 `justMyCode` 设为 `false`。C++ 或 CUDA 内核需要相应的原生调试工具。 |

**Attach 适合调度器启动的任务。** 让任务模板使用下列入口，目标环境需要安装 `debugpy`。用户在网页上提交任务、设置断点，再选择“附加到任务”。本例使用与服务端扩展共享的本机回环地址。

```bash
cd example
python -m debugpy --listen 127.0.0.1:45678 --wait-for-client --configure-subProcess false -m demo.train --steps 3
```

`--wait-for-client` 让程序在执行用户代码前等候连接，附加后按断点运行。去掉它可立即开始，但可能错过初始化。普通 Python 进程不会自动提供这个端口。附加模式下原任务的输出通常在作业日志，断开调试器和结束作业要分开处理。每个并发任务应使用隔离环境或不同端口。[debugpy 命令行参考](https://github.com/microsoft/debugpy/wiki/Command-Line-Reference)

## 从小样例验收

| 场景 | 具体操作 | 应观察到的结果 |
| --- | --- | --- |
| 项目树和断点 | 先打开 `example/demo/model.py`，再到 `example/demo/train.py` 第 12 行设条件 `step == 2`，运行“训练示例” | 第一轮正常执行，第二轮停在调用前，`weight = 1.5`。监视 `weight + step` 得到 `3.5`。 |
| 跨文件单步 | 点“进入”，再点“跳过” | 从 `train.py:12` 进入 `model.py:6`，到第 7 行看到 `prediction = 3.0`。切换到 `train` 栈帧可以看到 `step`。 |
| 函数返回 | 点“跳出”，若仍停在调用行，再点“跳过” | 到 `train.py:13` 看到 `weight = 2.25`。继续后最终权重为 `2.625`。 |
| HTTP 推理 | 给 `example/demo/serve.py` 第 15 行打断点，运行“推理示例” | 自动发送一次回环请求，能进入 `model.py` 的 `predict`，得到 `10.5`，响应完成后服务退出。无需暴露推理端口。 |
| 调度任务 | 在同一环境通过上述 Attach 入口运行，网页中选“附加到任务” | 能命中同一条件断点。若无法连接，先检查工作区与任务的位置、端口和进程状态。 |

**验证范围。** 本机 Windows、Python 3.11.15、debugpy 1.8.20。通过 DAP 实际运行了两个模块，验证了启动、附加、条件断点、调用栈、局部变量、表达式求值、单步和继续。离线页用 Edge 验证了桌面和窄屏交互。本机无法绑定常见的 5678，示例选用已验证的 45678。未连接远程主机，尚未在目标环境验证 code-server、扩展、网关、GPU 或断线恢复。

## 训练、推理与历史记录的边界

- **训练**先用小批量、少量迭代、单卡单进程和 `num_workers=0`。PyTorch 的[单进程数据加载](https://docs.pytorch.org/docs/stable/data.html)有助于排查问题。DDP 中一个 rank 长时间暂停，其他 rank 可能在集合通信处超时。若问题只在分布式环境复现，需要为各进程协调暂停或改用条件日志点。[PyTorch 分布式文档](https://docs.pytorch.org/docs/stable/distributed.html)
- **推理**用独立调试实例和可重放请求。真实服务可配一个网页触发的测试任务向本机服务发请求。避免暂停生产流量中的进程，注意网关超时与健康检查。
- **每一步**有两种含义。交互单步会在每次暂停时显示现场，点击继续后会直接运行到下个断点或结束。若还需要事后回看，可先评估 Debugium 的停点时间线，或在扩展中记录每次暂停的文件、行号、栈摘要和少量脱敏变量。自动收集每条执行语句和恢复历史进程状态是额外需求，标准单步不会提供全程录像或逆向执行。
- **值得定制界面的时机**是必须隐藏终端、只允许白名单任务或需要多人只读观察时。建议先做平台启动页，选择项目、环境和运行预设后跳转到现成 IDE。若有严格权限隔离要求，需在后端限制文件、进程与表达式求值能力，仅隐藏按钮无法限制执行权限。
