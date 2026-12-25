# 启动、通信与排障

## 远端需要什么

本机使用 Python 3.10 以上和 OpenSSH。远端示例面向 Linux，要求该账号可在家目录写入专用目录、运行 Python 并使用 tar。SSH 采用 BatchMode，需要事先完成主机身份验证并配置免交互登录。用已授权主机的 SSH 别名替换下方的 my-server。

```sh
ssh -T my-server 'python3 --version && python3 -m pip show debugpy'
```

若调试环境缺少 debugpy，可在获准的用户虚拟环境中安装。例如下面的命令为演示新建环境。已有合适环境可跳过。

```sh
ssh -T my-server 'python3 -m venv ~/.venvs/web-debug && ~/.venvs/web-debug/bin/python -m pip install debugpy'
```

`--python` 传远端解释器命令名或绝对路径。参数经过 shell 转义，路径中的波浪号和环境变量不会自动展开。下列路径换成实际环境。默认解释器是 python3。

```sh
python live.py --ssh my-server --python /home/me/.venvs/web-debug/bin/python --sync
python live.py --ssh my-server --python /home/me/.venvs/web-debug/bin/python --check
python live.py --ssh my-server --python /home/me/.venvs/web-debug/bin/python --port 18761
```

- `--sync` 在内存中打包 worker.py 和 example/demo 下四个固定文件，通过 SSH 的标准输入交给 tar 解压，随后执行校验。远端层级是 worker.py 和 demo/ 并列。不会上传 Git 历史、记录文件、SSH 密钥或整个工作目录。
- `--check` 只启动助手验证解释器、debugpy 和五个文件的 SHA-256，无需运行训练。
- 不带上述参数时启动本机服务。浏览器点击「启动」才创建 Python 调试任务。程序不依赖 VS Code，也不需要手动运行 debugpy --listen。
- 修改代码时先停止任务，在本地修改，同步后重启本地网页服务。重新加载页面获取新令牌。Windows 和 Linux 检出统一使用 LF。

## 网页怎么做的

```text
浏览器 live.html
  └─ 同源 POST /api → 本机 live.py（127.0.0.1）
       └─ 持久 SSH 标准流，或本机子进程
            └─ worker.py → debugpy.adapter → demo.train 或 demo.serve
```

浏览器用 fetch 发送动作，原生 JavaScript 绘制源码行、执行位置、可点击断点、变量与调用栈。页面的源码来自本机启动时读取的快照。后端使用 ThreadingHTTPServer，检查 Host、Origin 与页面会话令牌，用锁串行执行操作。令牌不提供多用户隔离。本机其他有权限的进程也可能访问此界面。

助手用行分隔 JSON 接收动作，内部用 [DAP](https://microsoft.github.io/debug-adapter-protocol/overview) 的 Content-Length 消息驱动 debugpy。initialize 和 launch 之后等待 initialized，按文件发送完整的 setBreakpoints，最后发 configurationDone。收到 stopped 后依次取 stackTrace、scopes、variables。助手把这些查询留在目标机，单次单步只需要一次 SSH 命令与回复的往返。网页右上角显示最近一次操作耗时，首次登录和创建调试器另有启动开销。

| 网页动作 | DAP 行为 |
| --- | --- |
| 进入、跳过、跳出、继续 | stepIn、next、stepOut、continue |
| 选择调用者 | 切换已取回的栈帧，单步仍从栈顶继续 |
| 表达式求值 | 对选中 frameId 调用 evaluate，刷新变量 |
| 点击变量修改 | 解析字面量，对局部作用域调用 setVariable，刷新变量 |
| 停止 | 关闭助手输入，助手请求 disconnect 并终止目标程序 |

## 限制和排障

- SSH 失败时核对别名和认证。远端非交互 shell 的 stdout 不能输出欢迎语，否则会干扰 JSON。先运行 --check，再试 --sync。
- 摘要不匹配时检查目录和换行符。摘要用于发现版本差异，不能证明远端可信。只连接已授权、可信的环境。
- 服务重启后刷新标签页。访问时使用 127.0.0.1 和启动时打印的端口。刷新保留活跃服务中的暂停状态。网络断开后可能需要重新启动任务。
- 仅支持示例的单进程和单个共享会话。变量面板只展示选定类型的局部变量，长值截断到 100 字符。复杂对象可通过表达式查看。表达式支持函数调用，不能当作只读沙箱。
- 页面会等待程序暂停或结束，不能异步中断长任务。DAP 等待约 30 秒，本机通常等待助手回复最多 45 秒。若启动超时，先检查连接和环境负载再重试。不要在生产任务上试用。
