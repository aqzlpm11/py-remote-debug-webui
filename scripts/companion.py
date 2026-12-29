"""Wait for one web question, optionally delivering a previous answer from stdin."""
import argparse
import json
import os
import sys
import time
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.request import Request, urlopen


def exchange(base, data):
    failures = 0
    while True:
        req = Request(base.rstrip("/") + "/chat", json.dumps(data, ensure_ascii=False).encode(),
                      {"Content-Type": "application/json"})
        try:
            with urlopen(req, timeout=35) as res:
                result = json.load(res)
        except HTTPError as exc:
            raise SystemExit(f"HTTP {exc.code}，请检查调试链接") from None
        except (OSError, HTTPException, ValueError):
            if failures >= 3:
                raise SystemExit("调试服务连接中断，请检查服务后重新连接") from None
            time.sleep(2 ** failures)
            failures += 1
            continue  # Retry with the same reply_to, even if the response was lost.
        if "error" in result:
            raise SystemExit(result["error"])
        if result.get("status") != "timeout":
            return result
        data = {"wait": True}  # The server has already accepted the answer.
        failures = 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reply-to", help="question id, read the answer from UTF-8 stdin")
    parser.add_argument("--stop", action="store_true", help="leave companion mode after replying")
    args = parser.parse_args()
    base = os.environ.get("DEBUG_WEB_URL")
    if not base:
        parser.error("请将完整网页链接放入 DEBUG_WEB_URL")
    data = {"wait": not args.stop}
    if args.reply_to:
        data.update(reply_to=args.reply_to, answer=sys.stdin.buffer.read().decode("utf-8-sig").strip())
    result = exchange(base, data)
    sys.stdout.buffer.write(json.dumps(result, ensure_ascii=False).encode("utf-8") + b"\n")
