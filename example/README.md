# 两个可以直接运行的示例

从项目根目录进入 `example`，用模块方式运行以支持相对导入。示例仅依赖 Python 标准库。

```powershell
cd example
python -m demo.train --steps 3
python -m demo.serve
```

[训练循环](demo/train.py)使用单个样本拟合 y = 3x。[模型函数](demo/model.py)更新权重，三轮依次为 1.5、2.25、2.625。[推理程序](demo/serve.py)在本机回环随机端口处理一次自发请求，然后退出。它使用固定权重 2.625，无需先训练。

在[实时页面](http://127.0.0.1:18761/)中可先打开 model.py，给第 8 行打断点，再启动训练。第一轮应看到 error 为 -6.0。在调用栈中选择 train 查看调用者的 step。
