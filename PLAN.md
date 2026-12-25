# h200 网页实时调试规划

目标是从这台 Windows 电脑的浏览器启动 h200 上的 Python 进程，实际控制执行。仅使用 SSH 别名 h200。远端已有 Python 3.10.12 和 debugpy 1.8.17，未发现 code-server 命令。这个示例复用现有网页布局，增加本地调试服务，避免为演示安装整套 IDE。

1. 在本地维护 example/demo 包。同步到 h200 独立目录 ~/py-remote-debug-webui-live，启动时比对源文件摘要，防止显示错误版本。项目只包含 demo 下的四份源码。
2. 本机浏览器 → 本机回环 HTTP 服务 → SSH 标准输入输出 → h200 的 debugpy.adapter → 远端训练或推理进程。远端不发布 Web 或调试端口。仅允许两个固定模块，使用 CPU 小样例，不改已有环境。
3. 网页提供项目文件、行断点、继续、进入、跳过、跳出、变量、栈帧、输出、重启和停止。一次只维护一个会话，刷新共享当前进度。网页服务依赖这台 Windows 电脑和已有的 SSH 身份。
4. 验收时训练应停在 train.py 第 12 行。进入 model.py 第 6 行，返回并执行赋值，首次权重为 1.5，第三次为 2.625。切换推理任务，在 serve.py 第 15 行进入 predict，最终看到 10.5。验证动态断点、停止与重启，交付时留在首个训练断点。
5. 需要扩展到任意项目、多人或跨设备浏览时，再评估带认证的 code-server 和独立工作区。当前示例不开放命令行、自由求值或文件写入。

## 操作

在 Windows 项目根目录运行 `python live.py`，打开 [实时页面](http://127.0.0.1:18761/)，点击启动。点“停止”结束远端调试任务，点“关闭服务”同时退出本机服务。关闭网页不会立即结束任务。若改过示例，先经授权重新同步，再重新启动本机服务。

PowerShell 7.4 以上可以在已创建的目标目录上执行以下同步，覆盖同名示例文件。

```powershell
tar -czf - -C example demo/__init__.py demo/train.py demo/model.py demo/serve.py | ssh h200 'tar -xzf - -C ~/py-remote-debug-webui-live'
```
