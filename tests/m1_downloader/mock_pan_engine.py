"""自写 mock pan-engine：只按 protocol.json 形状回话，覆盖错误形态。"""

import json
import os
import sys
import time

# protocol.json 是 UTF-8 JSON 行。Windows 管道默认 cp1252 时，
# 父进程按 utf-8 发的中文文案在这里直接 UnicodeDecodeError（CI 红因之一）。
sys.stdin.reconfigure(encoding="utf-8")
sys.stdout.reconfigure(encoding="utf-8")

# 一张真能扫的占位二维码（内容是 GG-Agent mock QR，扫了也登不了任何账号）：
# 真引擎 startQR 回的就是这种 PNG dataURL，GUI 检查和截图用。
MOCK_QR_PNG = (
    "iVBORw0KGgoAAAANSUhEUgAAAGQAAABkAQAAAABYmaj5AAAAkElEQVR42r2UwQ3AMAwCURdg/y3Z"
    "IIXkk1cl/KgVKfIDEZ/tYF0h/JABoMh9PbjjK8Pi8gFzdTprFEP2usREh4lf6lNfX0BywPMEd1cq"
    "PzdRaUWr8/tcWtCU7zx+UutnrQ9LLtjDYrPV8wzNnksGhlmNel4AYTKfljJIe13Y9DqzJAf77sUV"
    "2PPc8nJe/v0HX7cVVJM8r234AAAAAElFTkSuQmCC"
)
qr_polls = 0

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
    elif m == "startQR":
        # GG_MOCK_QR_DELAY 模拟 123 盘慢出码（真机 1–2 分钟，测试里缩短）。
        # 形状照真引擎 QRView：id / image（PNG dataURL，可能为空）/ hint。
        time.sleep(float(os.environ.get("GG_MOCK_QR_DELAY", "0")))
        send(
            {
                "id": rid,
                "result": {
                    "id": "qr1",
                    "image": "data:image/png;base64," + MOCK_QR_PNG,
                    "hint": "打开网盘 App 扫一扫",
                },
            }
        )
    elif m == "pollQR":
        # GG_MOCK_QR_STATES：逗号分隔的状态序列，每次轮询取一个，用完停在最后一个；
        # 不设一直是 waiting。真引擎只有 waiting/scanned/confirmed/expired/rejected。
        if p.get("qrId") != "qr1":
            send({"id": rid, "error": "二维码不存在或已过期", "code": "qr_not_found"})
            continue
        states = [s.strip() for s in os.environ.get("GG_MOCK_QR_STATES", "waiting").split(",")]
        state = states[min(qr_polls, len(states) - 1)]
        qr_polls += 1
        result = {"state": state}
        if state == "confirmed":
            result["account"] = {
                "provider": p.get("provider"),
                "providerName": "mock 网盘",
                "loggedIn": True,
                "nickname": "mock-user",
            }
        if state == "rejected":
            result["message"] = "手机上取消了登录"
        send({"id": rid, "result": result})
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
