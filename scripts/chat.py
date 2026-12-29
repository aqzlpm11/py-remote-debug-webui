"""One in-memory conversation per debugger. Called under the server's condition."""
import select
import socket
import time


def disconnected(connection):
    # While a long poll is idle an EOF means the client has gone away.
    try:
        return bool(select.select([connection], [], [], 0)[0]) and not connection.recv(1, socket.MSG_PEEK)
    except OSError:
        return True


class Chat:
    def __init__(self, condition, notify):
        self.condition = condition
        self.notify = notify
        self.turns = []
        self.pending = None
        self.waiter = None
        self.closed = False

    def snapshot(self):
        status = "pending" if self.pending else "ready" if self.waiter else "offline"
        return dict(status=status, turns=self.turns[:])

    def ask(self, data, capture):
        key, question = data["id"], data["question"]
        if (not isinstance(key, str) or not 1 <= len(key) <= 64
                or not isinstance(question, str) or not 1 <= len(question.strip()) <= 2000):
            raise ValueError("请提供问题编号和 1 至 2000 字的问题")
        for turn in self.turns:
            if turn["id"] == key:
                if turn["question"] != question:
                    raise ValueError("问题编号重复")
                return dict(ok=True)
        if not self.waiter or self.pending:
            raise ValueError("Agent 当前未在等待提问，草稿已保留")
        ctx = capture()
        spot = ctx.get("view") or ctx.get("execution") or {}
        self.pending = dict(status="question", id=key, question=question, context=ctx)
        self.turns = self.turns[-9:] + [dict(id=key, question=question, revision=ctx["revision"],
                                           file=spot.get("file"), line=spot.get("line"), sent=time.time())]
        self.notify()
        return dict(ok=True)

    def finish(self, key, answer):
        if not self.pending or key != self.pending["id"]:
            # A retry after a lost HTTP response must never answer a different question.
            if answer and any(t["id"] == key and t.get("answer") == answer for t in self.turns):
                return False
            raise ValueError("问题已取消、已回答或编号不匹配")
        self.turns[-1] = dict(self.turns[-1], answer=answer)
        self.pending = None
        self.waiter = None
        return True

    def exchange(self, data, connection):
        wait, timeout = data.get("wait", True), data.get("timeout", 25)
        if type(wait) is not bool or type(timeout) is not int or not 1 <= timeout <= 300:
            raise ValueError("wait 应为布尔值，timeout 应为 1 至 300 秒的整数")
        if "answer" in data or "reply_to" in data:
            answer = data.get("answer")
            if not isinstance(answer, str) or not 1 <= len(answer.strip()) <= 8000:
                raise ValueError("回答需要 1 至 8000 字")
            if not self.finish(data["reply_to"], answer) and not wait:
                return dict(status="answered")
        if self.pending and wait:
            return self.pending

        # A reconnect replaces the previous poll. The condition releases the
        # debugger lock while the HTTP request sleeps.
        ticket = object() if wait else None
        self.waiter = ticket
        self.notify()
        if not wait:
            return dict(status="offline")
        deadline = time.monotonic() + timeout
        try:
            while self.waiter is ticket and not self.closed:
                if self.pending:
                    return self.pending
                remaining = deadline - time.monotonic()
                if remaining <= 0 or disconnected(connection):
                    return dict(status="timeout")
                self.condition.wait(min(remaining, 1))
            return dict(status="closed" if self.closed else "replaced")
        finally:
            if self.waiter is ticket:
                self.waiter = None
                if not self.pending:
                    self.notify()
