"""stdio MCP server（D9）：JSON-RPC 2.0，一行一条。

cleanup 只暴露计划+执行已确认计划，确认 token 必须来自本地 CLI，
外部 agent 没有直接删的通道。商业客户端实测待人工，协议层用自写客户端验。

#167 补全：工具描述写「什么时候用、参数怎么填、副作用、返回什么」（中英
各一句）、inputSchema 逐参数带 description、tools/list 带 MCP 标准标注
（readOnlyHint/destructiveHint/idempotentHint/openWorldHint），initialize
按客户端协议版本协商；工具报错转人话并给下一步，不外露 Python 类名。
"""

from __future__ import annotations

import json
import sys

from gg_agent.agent.tools import ConfirmationRequired, ToolRegistry

# 服务端能应答的协议版本：客户端 initialize 给了且认识就回同一个，
# 不认识（或没给）就回自己实现所依据的版本。
SUPPORTED_PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
DEFAULT_PROTOCOL_VERSION = "2024-11-05"


def _annotations(ro: bool, destr: bool, idem: bool, world: bool) -> dict:
    """MCP 标准工具标注；客户端据此决定弹不弹确认、能否自动放行。"""
    return {
        "readOnlyHint": ro,
        "destructiveHint": destr,
        "idempotentHint": idem,
        "openWorldHint": world,
    }


# AI 分析卸载残留时只用这一组只读工具，下载/解压/部署/备份/写文件都不挂。
READ_ONLY_TOOLS = frozenset(
    {
        "search_resources",
        "cleanup_plan",
        "library_games",
        "quarantine_list",
        "save_locations",
        "uninstall_scan",
        "uninstall_inspect",
        "locale_tools",
        "translate_status",
    }
)


# 每个工具：什么时候用、参数怎么填、副作用与返回（中英各一句）+ 标注。
# 与 ToolRegistry 的 destructive 标记一致：只有 cleanup_execute 是破坏性。
_TOOL_SPECS: dict[str, dict] = {
    "search_resources": {
        "description": (
            "按标题在 VNDB 搜索游戏条目与资源信息（联网查询，只读）。"
            "Search VNDB by game title for entry/resource info (network, read-only)."
        ),
        "annotations": _annotations(ro=True, destr=False, idem=True, world=True),
        "schema": {
            "type": "object",
            "properties": {
                "title": {
                    "type": "string",
                    "description": "游戏标题，日文原题或中文译名均可 / Game title",
                },
            },
            "required": ["title"],
        },
    },
    "download": {
        "description": (
            "把分享文案或直链下载到工作区 downloads/（产生新文件，访问外部网络）。"
            "Download a share text or direct URL into downloads/ (creates files, network)."
        ),
        "annotations": _annotations(ro=False, destr=False, idem=False, world=True),
        "schema": {
            "type": "object",
            "properties": {
                "text": {
                    "type": "string",
                    "description": (
                        "整段分享文案或单个 http(s) 直链；直链直接下载，"
                        "网盘文案需已配置网盘引擎 / Full share text or one direct URL"
                    ),
                },
            },
            "required": ["text"],
        },
    },
    "extract": {
        "description": (
            "解压压缩包到工作区 extracted/<名称>/（产生新文件，不删除源包）。"
            "Extract an archive into extracted/<name>/ (creates files, keeps the source)."
        ),
        "annotations": _annotations(ro=False, destr=False, idem=False, world=False),
        "schema": {
            "type": "object",
            "properties": {
                "archive": {
                    "type": "string",
                    "description": "压缩包路径，相对工作区根或绝对路径 / Archive path",
                },
            },
            "required": ["archive"],
        },
    },
    "deploy": {
        "description": (
            "把 extract 的产物目录复制入库为 games/<game_name>/（重名会被拒绝，"
            "不覆盖）。Copy an extracted directory into games/<game_name>."
        ),
        "annotations": _annotations(ro=False, destr=False, idem=False, world=False),
        "schema": {
            "type": "object",
            "properties": {
                "extracted": {
                    "type": "string",
                    "description": "extract 返回的解压目录 / Directory returned by extract",
                },
                "game_name": {
                    "type": "string",
                    "description": "入库游戏名，不能含路径分隔符 / Game name, no path separators",
                },
            },
            "required": ["extracted", "game_name"],
        },
    },
    "cleanup_plan": {
        "description": (
            "生成下载/解压区可清理文件的计划（默认不含源压缩包），只列不删。"
            "Plan cleanup candidates under downloads//extracted/ (lists, deletes nothing)."
        ),
        "annotations": _annotations(ro=True, destr=False, idem=False, world=False),
        "schema": {"type": "object", "properties": {}},
    },
    "cleanup_execute": {
        "description": (
            "执行已确认的清理计划：文件移入隔离区（可复原）。confirmation_token "
            "必须由本地 CLI 生成，外部 Agent 拿不到就先让用户在本地确认。"
            "Execute a confirmed cleanup plan; the token only comes from the local CLI."
        ),
        "annotations": _annotations(ro=False, destr=True, idem=False, world=False),
        "schema": {
            "type": "object",
            "properties": {
                "plan": {
                    "type": "object",
                    "description": (
                        "cleanup_plan 返回的计划对象，原样传入"
                        "（篡改会被哈希校验拒绝） / Plan object from cleanup_plan"
                    ),
                },
                "confirmation_token": {
                    "type": "string",
                    "description": (
                        "本地 CLI 生成的一次性确认 token / One-time token from the local CLI"
                    ),
                },
            },
            "required": ["plan", "confirmation_token"],
        },
    },
    "library_games": {
        "description": (
            "列出已入库游戏（名称/路径/体积/存档/版本），只读。"
            "List installed games with path/size/save info (read-only)."
        ),
        "annotations": _annotations(ro=True, destr=False, idem=True, world=False),
        "schema": {"type": "object", "properties": {}},
    },
    "quarantine_list": {
        "description": (
            "列出隔离区条目（原位置/大小/是否过期），只读。"
            "List quarantined entries with size and expiry (read-only)."
        ),
        "annotations": _annotations(ro=True, destr=False, idem=True, world=False),
        "schema": {"type": "object", "properties": {}},
    },
    "save_locations": {
        "description": (
            "探测某游戏的存档位置（按已知存档目录规则），只读。"
            "Discover save-game locations for one game (read-only)."
        ),
        "annotations": _annotations(ro=True, destr=False, idem=True, world=False),
        "schema": {
            "type": "object",
            "properties": {
                "game_name": {
                    "type": "string",
                    "description": "已入库的游戏名（见 library_games）/ Installed game name",
                },
            },
            "required": ["game_name"],
        },
    },
    "save_backup": {
        "description": (
            "把某游戏的存档打包备份到 backups/（zip+SHA256，产生新文件，不删东西）。"
            "Back up one game's saves into backups/ (zip+SHA256, creates files)."
        ),
        "annotations": _annotations(ro=False, destr=False, idem=False, world=False),
        "schema": {
            "type": "object",
            "properties": {
                "game_name": {
                    "type": "string",
                    "description": "已入库的游戏名 / Installed game name",
                },
                "label": {
                    "type": "string",
                    "description": "备份标签（可选）/ Optional backup label",
                },
            },
            "required": ["game_name"],
        },
    },
    "uninstall_scan": {
        "description": (
            "只读排查某游戏可能的卸载关联目录（存档/配置/隐藏目录/其他盘），"
            "不会删除或移动任何文件；可与用户/AI 给出的 manual_paths 合并。"
            "Read-only scan of related game data directories for uninstall."
        ),
        "annotations": _annotations(ro=True, destr=False, idem=False, world=False),
        "schema": {
            "type": "object",
            "properties": {
                "game_name": {
                    "type": "string",
                    "description": "已入库的游戏名（见 library_games）/ Installed game name",
                },
                "manual_paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "用户/AI 指定的额外候选目录（绝对路径，可空）/ Extra candidate paths"
                    ),
                },
            },
            "required": ["game_name"],
        },
    },
    "uninstall_inspect": {
        "description": (
            "只读查看一个候选外部目录的顶层结构（名称/类型/大小），"
            "不读文件内容、不修改；用于 AI 判断某个残留目录是否属于该游戏。"
            "Inspect one validated external directory structure (read-only)."
        ),
        "annotations": _annotations(ro=True, destr=False, idem=True, world=False),
        "schema": {
            "type": "object",
            "properties": {
                "game_name": {
                    "type": "string",
                    "description": "已入库的游戏名（见 library_games）/ Installed game name",
                },
                "path": {
                    "type": "string",
                    "description": (
                        "要查看的外部目录绝对路径（不能是盘根/公共根/系统目录/工作区）"
                        " / Validated external directory path"
                    ),
                },
            },
            "required": ["game_name", "path"],
        },
    },
    "locale_tools": {
        "description": (
            "探测本机转区启动工具（Locale Emulator/LR/Ntleas）可用性，只读。"
            "Detect locale-emulation launchers availability (read-only)."
        ),
        "annotations": _annotations(ro=True, destr=False, idem=True, world=False),
        "schema": {"type": "object", "properties": {}},
    },
    "translate_status": {
        "description": (
            "查询 Luna 原文通道（WebSocket）状态，只读。"
            "Report LunaTranslator origin-channel status (read-only)."
        ),
        "annotations": _annotations(ro=True, destr=False, idem=True, world=False),
        "schema": {"type": "object", "properties": {}},
    },
}


def _humanize_tool_error(e: Exception) -> str:
    """工具报错转人话并给下一步，不外露 Python 类名（#167 第 5 条）。"""
    if isinstance(e, ConfirmationRequired):
        return (
            f"需要用户确认：{e}。先调 cleanup_plan 出计划，"
            "再由用户在存储与清理页确认后拿确认 token，才可重试。"
        )
    if isinstance(e, FileNotFoundError):
        return f"文件或目录不存在：{e}。先用 library_games 确认路径，再重试。"
    if isinstance(e, PermissionError):
        return f"没有权限访问：{e}。检查文件是否被占用或所在盘是否可用。"
    if isinstance(e, ValueError):
        return f"参数不合法：{e}。修正输入后重试。"
    return f"执行出错：{e}。请检查输入与工作区状态后重试；反复失败请到对应页面手动操作。"


def handle(
    reg: ToolRegistry, msg: dict, allowed_tools: frozenset[str] | None = None
) -> dict | None:
    method, rid = msg.get("method"), msg.get("id")
    if rid is None:
        return None  # notification
    try:
        if method == "initialize":
            client_pv = (msg.get("params") or {}).get("protocolVersion")
            protocol_version = (
                client_pv
                if isinstance(client_pv, str) and client_pv in SUPPORTED_PROTOCOL_VERSIONS
                else DEFAULT_PROTOCOL_VERSION
            )
            result = {
                "protocolVersion": protocol_version,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "gg-agent", "version": "0.1.0.dev0"},
            }
        elif method == "tools/list":
            tools = []
            for t in reg.list_tools():
                if allowed_tools is not None and t["name"] not in allowed_tools:
                    continue
                spec = _TOOL_SPECS.get(t["name"])
                if spec is None:
                    # 注册表里有、描述表没有（新增工具忘写 spec）：兜底不崩，
                    # 但保留破坏性文字提示。
                    tools.append(
                        {
                            "name": t["name"],
                            "description": f"GG-Agent {t['name']}"
                            + ("（破坏性，需确认 token）" if t["destructive"] else ""),
                            "inputSchema": {"type": "object", "properties": {}},
                        }
                    )
                    continue
                tools.append(
                    {
                        "name": t["name"],
                        "description": spec["description"],
                        "inputSchema": spec["schema"],
                        "annotations": dict(spec["annotations"]),
                    }
                )
            result = {"tools": tools}
        elif method == "tools/call":
            p = msg.get("params", {})
            name = p.get("name")
            if name not in reg.tools or (allowed_tools is not None and name not in allowed_tools):
                return {
                    "jsonrpc": "2.0",
                    "id": rid,
                    "error": {"code": -32602, "message": f"unknown tool {name}"},
                }
            out = reg.call(name, **p.get("arguments", {}))
            result = {"content": [{"type": "text", "text": json.dumps(out, ensure_ascii=False)}]}
        elif method == "ping":
            result = {}
        else:
            return {
                "jsonrpc": "2.0",
                "id": rid,
                "error": {"code": -32601, "message": f"unknown method {method}"},
            }
    except Exception as e:
        return {
            "jsonrpc": "2.0",
            "id": rid,
            "result": {
                "isError": True,
                "content": [{"type": "text", "text": _humanize_tool_error(e)}],
            },
        }
    return {"jsonrpc": "2.0", "id": rid, "result": result}


def serve(
    reg: ToolRegistry,
    stdin=None,
    stdout=None,
    allowed_tools: frozenset[str] | None = None,
) -> None:
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    # JSON-RPC 按协议就是 UTF-8。Windows runner 的管道默认 cp1252，
    # 工具描述里的中文一写就 UnicodeEncodeError 杀掉 server（CI 红因之一，
    # Linux 上用 PYTHONIOENCODING=cp1252 复现过）。真流才 reconfigure，
    # 测试注入的 StringIO 没这方法就跳过。
    for stream in (stdin, stdout):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    for line in stdin:
        if not line.strip():
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            reply = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": "parse error"},
            }
            stdout.write(json.dumps(reply) + "\n")
            stdout.flush()
            continue
        reply = (
            handle(reg, msg, allowed_tools)
            if isinstance(msg, dict)
            else {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32600, "message": "invalid request"},
            }
        )
        if reply is not None:
            stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
            stdout.flush()
