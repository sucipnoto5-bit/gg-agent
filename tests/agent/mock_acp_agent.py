#!/usr/bin/env python3
"""Mock ACP agent（真子进程，stdio JSON-RPC）：验 gg-agent 的 ACP 客户端。

行为由 prompt 文本触发：
- 普通文本：流式回 agent_message_chunk 两段，stopReason=end_turn。
- 含「权限」：先发 session/request_permission，等结果后报告选了什么。
- 含「越界读」：请求 fs/read_text_file 读工作区外路径，报告被拒。
- 含「写文件」：请求 fs/write_text_file 写工作区内文件。
- 含「慢」：睡到收到 session/cancel，stopReason=cancelled。
session/new 时把 mcpServers 记下来，prompt 含「MCP」时回显其形状。
"""

import json
import sys
import threading
import time

# ACP 是 UTF-8 JSON-RPC；Windows 管道默认 cp1252，中文 chunk 会炸
for _stream in (sys.stdin, sys.stdout):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

_lock = threading.Lock()
_next_id = 1000
_waiters = {}
_cancelled = threading.Event()
_mcp_servers = []
_current_model = "mock-default"
_available_models = [
    {"modelId": "mock-default", "name": "默认模型", "description": "x0.20 credits"},
    {"modelId": "mock-quota", "name": "限流模型", "description": "x0.10 credits"},
    {"modelId": "mock-flash", "name": "Flash 轻量模型", "description": "x0.05 credits"},
]


def _quota_error(rid):
    send(
        {
            "jsonrpc": "2.0",
            "id": rid,
            "error": {
                "code": -32003,
                "message": "Quota exceeded: 429 模型频率限制",
                "data": {"statusCode": 429},
            },
        }
    )


def send(obj):
    with _lock:
        sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
        sys.stdout.flush()


def request(method, params, timeout=30):
    global _next_id
    with _lock:
        _next_id += 1
        rid = _next_id
    event = threading.Event()
    slot = {}
    _waiters[rid] = (event, slot)
    send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
    event.wait(timeout)
    _waiters.pop(rid, None)
    return slot


def update(session_id, upd):
    send(
        {
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {"sessionId": session_id, "update": upd},
        }
    )


def chunk(session_id, text):
    update(
        session_id,
        {
            "sessionUpdate": "agent_message_chunk",
            "content": {"type": "text", "text": text},
        },
    )


def handle_prompt(rid, params):
    session_id = params.get("sessionId")
    text = "".join(p.get("text", "") for p in params.get("prompt", []) if p.get("type") == "text")
    _cancelled.clear()
    # 剥掉技能剧本前缀块（P1-1）：前缀里会出现「慢」「权限」等触发词，
    # 不剥会让 mock 误触发。块以「【技能剧本」开头、尾哨兵行结束。
    sentinel = "—— 技能剧本结束 ——"
    start = text.find("【技能剧本")
    if start >= 0:
        end = text.find(sentinel, start)
        if end >= 0:
            text = text[end + len(sentinel) :].lstrip()
    # 触发判定按「行级子串」：技能前缀块已在上方剥离，不会误触发。
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]

    def hit(word: str) -> bool:
        return any(word in ln for ln in lines)

    if hit("全模型限流"):
        _quota_error(rid)
        return
    if hit("限流切换") and _current_model != "mock-flash":
        _quota_error(rid)
        return
    if hit("只查模型"):
        chunk(session_id, f"当前模型：{_current_model}")
        send({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "end_turn"}})
        return
    if hit("慢"):
        chunk(session_id, "开始慢任务…")
        _cancelled.wait(30)
        send(
            {
                "jsonrpc": "2.0",
                "id": rid,
                "result": {"stopReason": "cancelled" if _cancelled.is_set() else "end_turn"},
            }
        )
        return
    if hit("权限"):
        slot = request(
            "session/request_permission",
            {
                "sessionId": session_id,
                "toolCall": {"toolCallId": "tc1", "title": "删除 downloads/old.zip"},
                "options": [
                    {"optionId": "allow_once", "name": "允许一次", "kind": "allow_once"},
                    {"optionId": "reject_once", "name": "拒绝", "kind": "reject_once"},
                ],
            },
        )
        outcome = (slot.get("result") or {}).get("outcome") or {}
        chunk(session_id, f"权限结果：{json.dumps(outcome, ensure_ascii=False)}")
    elif hit("越界读"):
        slot = request("fs/read_text_file", {"sessionId": session_id, "path": "/etc/passwd"})
        chunk(session_id, f"越界读结果：{'被拒' if 'error' in slot else '居然读到了'}")
    elif hit("写文件"):
        slot = request(
            "fs/write_text_file",
            {
                "sessionId": session_id,
                "path": "downloads/agent-note.txt",
                "content": "云工到此一游",
            },
        )
        chunk(session_id, f"写文件结果：{'失败' if 'error' in slot else '成功'}")
    elif hit("MCP"):
        chunk(session_id, f"mcpServers={json.dumps(_mcp_servers, ensure_ascii=False)}")
    else:
        chunk(session_id, "收到：")
        chunk(session_id, text)
    send({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "end_turn"}})


def main():
    global _current_model
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        method, rid = msg.get("method"), msg.get("id")
        params = msg.get("params") or {}
        if method is None and rid in _waiters:
            event, slot = _waiters[rid]
            if "error" in msg:
                slot["error"] = msg["error"]
            else:
                slot["result"] = msg.get("result")
            event.set()
        elif method == "initialize":
            send(
                {
                    "jsonrpc": "2.0",
                    "id": rid,
                    "result": {
                        "protocolVersion": 1,
                        "agentInfo": {"name": "mock-acp", "version": "0.1"},
                        "agentCapabilities": {"loadSession": False},
                    },
                }
            )
        elif method == "session/new":
            _mcp_servers.clear()
            _mcp_servers.extend(params.get("mcpServers") or [])
            send(
                {
                    "jsonrpc": "2.0",
                    "id": rid,
                    "result": {
                        "sessionId": "mock-session-1",
                        "models": {
                            "currentModelId": _current_model,
                            "availableModels": _available_models,
                        },
                    },
                }
            )
        elif method == "session/set_model":
            import os

            if os.environ.get("MOCK_CONFIG_ONLY_MODELS") == "1":
                # AtomCode 风格：不支持 set_model，回 -32603 + data="unhandled request"
                send(
                    {
                        "jsonrpc": "2.0",
                        "id": rid,
                        "error": {
                            "code": -32603,
                            "message": "Internal error",
                            "data": "unhandled request",
                        },
                    }
                )
                continue
            mid = params.get("modelId")
            if any(m["modelId"] == mid for m in _available_models):
                _current_model = mid
                send({"jsonrpc": "2.0", "id": rid, "result": {"modelId": mid}})
            else:
                send(
                    {"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": "bad model"}}
                )
        elif method == "session/set_config_option":
            mid = params.get("value")
            if params.get("configId") == "model" and any(
                m["modelId"] == mid for m in _available_models
            ):
                _current_model = mid
                send({"jsonrpc": "2.0", "id": rid, "result": {"configOptions": []}})
            else:
                send(
                    {
                        "jsonrpc": "2.0",
                        "id": rid,
                        "error": {"code": -32602, "message": "bad option"},
                    }
                )
        elif method == "session/prompt":
            threading.Thread(target=handle_prompt, args=(rid, params), daemon=True).start()
        elif method == "session/cancel":
            _cancelled.set()
        elif rid is not None:
            send(
                {
                    "jsonrpc": "2.0",
                    "id": rid,
                    "error": {"code": -32601, "message": f"unknown {method}"},
                }
            )
    time.sleep(0.1)


if __name__ == "__main__":
    main()
