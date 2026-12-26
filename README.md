# Python Web Debug

在项目根目录用项目的 Python 启动调试器，打开终端打印的 HTTP 链接。默认停在入口，点击行号设置断点。

```sh
python -m pip install debugpy
python /path/to/python-web-debug/scripts train.py --epochs 1
```

- 指定断点时，在脚本名前加 `-b model.py:42`。模块入口用 `-m pkg.train`。
- 离线回放时，在脚本名前加 `--record run.html`。直接打开生成的文件即可回退或跳转。
- 只监听 `127.0.0.1`。持有链接的人可执行 Python 表达式，录制文件包含源码和变量，请勿公开。

Agent 使用 [SKILL.md](SKILL.md)。单文件版可用 `python -m zipapp scripts -c -o python-web-debug.pyz` 生成，启动时用它替换上面的 `scripts` 路径。
