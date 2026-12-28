# Python Web Debug

在项目根目录用项目的 Python 启动调试器，打开终端打印的 HTTP 链接。默认停在入口，点击行号设置断点。

```sh
python -m pip install debugpy
python /path/to/python-web-debug/scripts train.py --epochs 1
```

- 指定断点时，在脚本名前加 `-b model.py:42`。模块入口用 `-m pkg.train`。
- 未捕获异常会自动暂停。点击变量展开对象或修改标量，展开 Tensor 和 NumPy 数组时可输入各维起点，每次最多读取 4 × 4 个值。
- 源码默认不换行。用 `A−` / `A+` 调整字号，点击字号恢复默认，点击“换行”切换长行显示。
- 在脚本名前加 `--record run.html` 录制，打开文件即可回退或跳转。回放只保存变量摘要。程序异常退出时请同时检查录制文件和退出码。
- 只监听 `127.0.0.1`。持有链接的人可执行 Python 表达式，录制文件包含源码和变量，请勿公开。

Agent 使用 [SKILL.md](SKILL.md)。单文件版可用 `python -m zipapp scripts -c -o python-web-debug.pyz` 生成，启动时用它替换上面的 `scripts` 路径。
