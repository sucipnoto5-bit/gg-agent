"""自写 mock pan-engine：只按 protocol.json 形状回话，覆盖错误形态。"""

import json
import sys

for line in sys.stdin:
    req = json.loads(line)
    rid, m, p = req["id"], req["method"], req.get("params", {})

    def send(obj):
        print(json.dumps(obj, ensure_ascii=False), flush=True)

    if m == "ping":
        send({"id": rid, "result": "1.1.0"})
    elif m == "detect":
        text = p.get("text", "")
        shares = (
            [
                {
                    "provider": "quark",
                    "providerName": "夸克网盘",
                    "pwd": "ab12",
                    "id": "demo",
                    "url": "https://pan.quark.cn/s/demo",
                }
            ]
            if "quark" in text
            else []
        )
        send({"id": rid, "result": {"shares": shares, "direct": [], "unknown": []}})
    elif m == "openShare":
        if p.get("pwd") == "expired":
            send({"id": rid, "error": "登录失效", "code": "login_expired"})
        else:
            send(
                {
                    "id": rid,
                    "result": {
                        "sessionId": "s1",
                        "provider": "quark",
                        "entries": [
                            {"id": "f1", "name": "game.zip", "size": 100, "isDir": False},
                            {"id": "d1", "name": "extra", "size": 0, "isDir": True},
                        ],
                    },
                }
            )
    elif m == "addShareTasks":
        send(
            {
                "event": "progress",
                "data": {
                    "items": [{"id": "t2", "size": 100, "downloaded": 50, "speed": 10, "conns": 2}],
                    "totalSpeed": 10,
                    "running": 1,
                },
            }
        )
        send(
            {
                "id": rid,
                "result": {
                    "added": [
                        {
                            "id": "t2",
                            "provider": "quark",
                            "name": "game.zip",
                            "status": "queued",
                            "batchId": "t2",
                            "batchSize": 1,
                        }
                    ],
                    "errors": [],
                },
            }
        )
    elif m == "pendingCaptchas":
        send({"id": rid, "result": [{"id": "c1", "expiresAt": 9999999999}]})
    elif m == "listTasks":
        send(
            {
                "id": rid,
                "result": [
                    {
                        "id": "t1",
                        "status": "failed",
                        "error": "登录失效",
                        "code": "login_expired",
                        "needLogin": True,
                    }
                ],
            }
        )
    elif m == "shutdown":
        send({"id": rid, "result": True})
        break
    else:
        send({"id": rid, "result": None})
