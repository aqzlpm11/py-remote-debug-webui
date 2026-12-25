# 远端准备与工作原理

本机使用 Python 3.10 以上、OpenSSH 和 tar。远端是已授权的 Linux 主机 h200，需能免交互登录，提供 tar、sha256sum、/usr/bin/python3 和 debugpy。以下命令在本机项目根目录执行，仅在获准使用该主机时运行。

```powershell
ssh -T -o BatchMode=yes h200 '/usr/bin/python3 -m pip show debugpy'
ssh -T h200 'umask 077; mkdir -p ~/py-remote-debug-webui-live'
tar -czf - -C example demo/__init__.py demo/train.py demo/model.py demo/serve.py | ssh -T h200 'tar -xzf - -C ~/py-remote-debug-webui-live'
python live.py
```

二进制管道使用 PowerShell 7.4 以上。首次实测 h200 已有 Python 3.10.12 和 debugpy 1.8.17。缺依赖时先由环境维护者准备对应解释器。源码只在本地修改，停止当前会话后再同步，重启本机服务重读文件。

## 点击单步后发生什么

浏览器加载 live.html。原生 JavaScript 用 fetch 向本机 /api 发送 JSON。Python 标准库 HTTP 服务检查 Host、Origin 和会话令牌，以锁串行处理按钮操作。网页从返回的状态绘制源码高亮、变量、调用栈和输出。

点击启动后本机通过 ssh -T 进入远端目录，读取物理路径和文件 SHA-256，启动 python3 -m debugpy.adapter。调试适配器通过 SSH 标准流收发 DAP 消息。无需手动开监听端口或另起训练进程。

启动顺序是 initialize、launch、等待 initialized、按文件提交整组断点、configurationDone。收到 stopped 后按线程查询 stackTrace、scopes 和 variables。单步按钮对应 stepIn、next、stepOut，继续对应 continue。刷新页面读取服务内存中的会话。

## 排障

- SSH 失败时检查别名和认证，禁止自动换机器。远端非交互 shell 的标准输出不能夹杂问候语。
- 摘要不一致时检查目录层级和换行符，重新同步。远端根目录下应直接是 demo 文件夹。
- 页面失联时确认本机服务仍在运行，使用 127.0.0.1 地址重新加载。服务重启会更换令牌。
- 单步操作会等待多次 SSH 往返。工具只在暂停或结束后返回结果，未提供运行中异步中断功能。
