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
from gg_agent.m3_translator.pipeline import PipelineError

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


# 每个工具：什么时候用、参数怎么填、副作用与返回（中英各一句）+ 标注。
# 与 ToolRegistry 的 destructive 标记一致：execute 类（download/extract/
# deploy_execute、cleanup_execute）是破坏性，必须带界面签发的一次性确认码；
# plan 类只读零落盘（#179 两段式）。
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
    "download_plan": {
        "description": (
            "出下载计划卡：识别分享文案/直链的来源类型与落盘位置，不产生任何文件。"
            "用户在 GG-Agent 界面确认后拿到一次性确认码，再调 download_execute。"
            "Plan a download (source type + target path, zero writes). "
            "After user confirmation in the GG-Agent UI, call download_execute"
            " with the one-time code."
        ),
        "annotations": _annotations(ro=True, destr=False, idem=True, world=True),
        "schema": {
            "type": "object",
            "properties": {
                "text": {
                    "type": "string",
                    "description": (
                        "整段分享文案或单个 http(s)/magnet 链接"
                        " / Full share text or one direct/magnet URL"
                    ),
                },
            },
            "required": ["text"],
        },
    },
    "download_execute": {
        "description": (
            "两段式第二步：执行已确认的下载计划。confirmation_token 只能来自本地确认，"
            "外部 Agent 拿不到就先让用户在本地确认。"
            "Execute a confirmed download plan; the token only comes from the local GUI/CLI."
        ),
        "annotations": _annotations(ro=False, destr=True, idem=False, world=True),
        "schema": {
            "type": "object",
            "properties": {
                "plan": {
                    "type": "object",
                    "description": (
                        "download_plan 返回的计划卡，原样传入（篡改会被哈希校验拒绝）"
                        " / Plan card from download_plan"
                    ),
                },
                "confirmation_token": {
                    "type": "string",
                    "description": (
                        "本地签发的一次性确认 token / One-time token from the local GUI/CLI"
                    ),
                },
                "confirmation_code": {
                    "type": "string",
                    "description": (
                        "用户在界面确认后拿到的一次性确认码（agent_plans 体系，原样传入）"
                        " / One-time code issued after the user confirmed in the UI"
                    ),
                },
            },
            "required": ["plan", "confirmation_token"],
        },
    },
    "list_skills": {
        "description": (
            "列出随包 Skill（翻译/下载解压入库/电脑控制/故障排查），只读；"
            "做对应任务前先 read_skill 读全文。List bundled skills (read-only)."
        ),
        "annotations": _annotations(ro=True, destr=False, idem=True, world=False),
        "schema": {"type": "object", "properties": {}},
    },
    "read_skill": {
        "description": ("读某个 Skill 全文（流程与确认门规矩），只读。Read one skill by name."),
        "annotations": _annotations(ro=True, destr=False, idem=True, world=False),
        "schema": {
            "type": "object",
            "properties": {
                "skill_name": {
                    "type": "string",
                    "description": "Skill 名（见 list_skills）/ Skill name",
                },
            },
            "required": ["skill_name"],
        },
    },
    "resource_catalog": {
        "description": (
            "合法资源目录：VNDB/itch.io/Ren'Py/DLsite/Steam 等官方/社区索引入口"
            "（只给元数据与跳转，不分发本体；实验条目仅链接），只读。"
            "List legal resource catalog entries (metadata/links only)."
        ),
        "annotations": _annotations(ro=True, destr=False, idem=True, world=False),
        "schema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "可选：填入各站搜索链接的关键词 / Search keyword",
                },
            },
        },
    },
    "extract_plan": {
        "description": (
            "出解压计划卡：检查压缩包、条目数、是否需要密码与目标目录，不解压任何文件"
            "（密码只留服务端，卡面不回显）。确认后调 extract_execute。"
            "Plan an extraction (inspection only, no writes; the password stays server-side"
            " and is never echoed). After user confirmation call extract_execute."
        ),
        "annotations": _annotations(ro=True, destr=False, idem=True, world=False),
        "schema": {
            "type": "object",
            "properties": {
                "archive": {
                    "type": "string",
                    "description": "压缩包路径（相对工作区根或绝对路径） / Archive path",
                },
                "password": {
                    "type": "string",
                    "description": (
                        "解压密码（可选）；只存服务端供执行用，不会出现在计划卡里"
                        " / Optional password; kept server-side, never shown on the card"
                    ),
                },
            },
            "required": ["archive"],
        },
    },
    "deploy_plan": {
        "description": (
            "出入库计划卡：游戏名、来源目录、入库位置与体积条目数；重名会被拒绝，"
            "不覆盖已有游戏。确认后调 deploy_execute。"
            "Plan a deploy (name, source, target, size; same-name targets are refused,"
            " nothing is overwritten). After user confirmation call deploy_execute."
        ),
        "annotations": _annotations(ro=True, destr=False, idem=True, world=False),
        "schema": {
            "type": "object",
            "properties": {
                "extracted": {
                    "type": "string",
                    "description": "extract 产物目录 / Directory returned by extract",
                },
                "game_name": {
                    "type": "string",
                    "description": "入库游戏名，不能含路径分隔符 / Game name, no path separators",
                },
            },
            "required": ["extracted", "game_name"],
        },
    },
    "extract_execute": {
        "description": (
            "执行已确认的解压计划：解压到 extracted/<名称>/（保留源包）。"
            "confirmation_code 必须来自用户在界面确认 extract_plan 后签发的码。"
            "Run a confirmed extraction into extracted/<name>/ (source kept); the"
            " one-time code comes only from the GG-Agent UI."
        ),
        "annotations": _annotations(ro=False, destr=True, idem=False, world=False),
        "schema": {
            "type": "object",
            "properties": {
                "plan_id": {
                    "type": "string",
                    "description": "extract_plan 返回的计划 ID / Plan id from extract_plan",
                },
                "confirmation_code": {
                    "type": "string",
                    "description": (
                        "用户在界面确认后拿到的一次性确认码（原样传入）"
                        " / One-time code issued after the user confirmed in the UI"
                    ),
                },
            },
            "required": ["plan_id", "confirmation_code"],
        },
    },
    "deploy_execute": {
        "description": (
            "执行已确认的入库计划：复制进 games/<game_name>/ 并登记游戏库"
            "（重名直接拒绝，不覆盖）。confirmation_code 必须来自用户在界面确认"
            " deploy_plan 后签发的码。"
            "Run a confirmed deploy into games/<game_name> (same-name refused);"
            " the one-time code comes only from the GG-Agent UI."
        ),
        "annotations": _annotations(ro=False, destr=True, idem=False, world=False),
        "schema": {
            "type": "object",
            "properties": {
                "plan_id": {
                    "type": "string",
                    "description": "deploy_plan 返回的计划 ID / Plan id from deploy_plan",
                },
                "confirmation_code": {
                    "type": "string",
                    "description": (
                        "用户在界面确认后拿到的一次性确认码（原样传入）"
                        " / One-time code issued after the user confirmed in the UI"
                    ),
                },
            },
            "required": ["plan_id", "confirmation_code"],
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
    "localize_preview": {
        "description": (
            "读取 Ren'Py 游戏已生成的空翻译模板（game/tl/<模板语言>/），返回待译条目"
            "（id、原文、说话人），只读。Read a generated Ren'Py translation template and "
            "return its units to translate (read-only)."
        ),
        "annotations": _annotations(ro=True, destr=False, idem=True, world=False),
        "schema": {
            "type": "object",
            "properties": {
                "project": {
                    "type": "string",
                    "description": (
                        "工作区内的游戏目录（含 game/），如 games/某游戏 / "
                        "Game directory inside the workspace"
                    ),
                },
                "template": {
                    "type": "string",
                    "description": (
                        "已生成的模板语言标识（game/tl/<template> 的目录名）/ Template language id"
                    ),
                },
            },
            "required": ["project", "template"],
        },
    },
    "localize_apply": {
        "description": (
            "用译文安装 Ren'Py 语言补丁 game/tl/gga_<target>/localization.rpy：先校验占位符、"
            "标签和条目完整性，再写入新目录；不改原脚本，已有目录拒绝覆盖。Install a validated "
            "Ren'Py language patch from translated units (creates a new tl directory only)."
        ),
        "annotations": _annotations(ro=False, destr=True, idem=False, world=False),
        "schema": {
            "type": "object",
            "properties": {
                "project": {
                    "type": "string",
                    "description": (
                        "工作区内的游戏目录（含 game/）/ Game directory inside the workspace"
                    ),
                },
                "template": {
                    "type": "string",
                    "description": (
                        "localize_preview 用的模板语言标识 / Template language id "
                        "used in localize_preview"
                    ),
                },
                "target": {
                    "type": "string",
                    "description": (
                        "目标语言标识，写入 game/tl/gga_<target>/，如 zh_hans / Target language id"
                    ),
                },
                "translations": {
                    "type": "object",
                    "description": (
                        "id 到译文的映射：id 来自 localize_preview，必须覆盖全部条目，"
                        "保留占位符和标签 / Map of unit id to translated text"
                    ),
                    "additionalProperties": {"type": "string"},
                },
            },
            "required": ["project", "template", "target", "translations"],
        },
    },
    "unity_localize_preview": {
        "description": (
            "读 Unity Localization 字符串表（Addressables bundle）的待译条目：不给 table 只列"
            "各表行数；给了 table 返回 offset/limit 那一段（id、原文），只读。Read a Unity "
            "Localization string table slice to translate (read-only)."
        ),
        "annotations": _annotations(ro=True, destr=False, idem=True, world=False),
        "schema": {
            "type": "object",
            "properties": {
                "project": {
                    "type": "string",
                    "description": (
                        "工作区内的游戏目录（含 *_Data/StreamingAssets/aa/）/ "
                        "Game directory inside the workspace"
                    ),
                },
                "locale": {
                    "type": "string",
                    "description": "语言标识：en、ja、ko、zh-CN、zh-TW / Locale code",
                },
                "table": {
                    "type": "string",
                    "description": (
                        "表名（如 UI、Keyword、Rin）；不传只返回表清单 / Table base name"
                    ),
                },
                "offset": {"type": "integer", "description": "起始行，默认 0 / Start row"},
                "limit": {
                    "type": "integer",
                    "description": "本段最多返回多少行（1–200，默认 80）/ Rows per slice",
                },
            },
            "required": ["project", "locale"],
        },
    },
    "unity_localize_apply": {
        "description": (
            "把译文按 id 写回 Unity Localization 字符串表的 m_Localized（只改这一张表的这一语言"
            "的对应条目，保存后重载校验；占位符与标签必须保留）。Write translated strings back "
            "into a Unity Localization string table (validates placeholders/tags, reload-checks)."
        ),
        "annotations": _annotations(ro=False, destr=True, idem=False, world=False),
        "schema": {
            "type": "object",
            "properties": {
                "project": {
                    "type": "string",
                    "description": (
                        "工作区内的游戏目录（含 *_Data/StreamingAssets/aa/）/ Game directory"
                    ),
                },
                "locale": {
                    "type": "string",
                    "description": (
                        "要写入的语言标识（与 preview 用的同一个）/ Locale code to write"
                    ),
                },
                "table": {
                    "type": "string",
                    "description": "表名（如 UI）；必须是 preview 读过的表 / Table base name",
                },
                "translations": {
                    "type": "object",
                    "description": (
                        "id 到译文的映射，id 来自 unity_localize_preview；单次最多 200 条，"
                        "保留 {占位符} 与 <标签> / Map of entry id to translated text"
                    ),
                    "additionalProperties": {"type": "string"},
                },
            },
            "required": ["project", "locale", "table", "translations"],
        },
    },
    "translate_pipeline_preview": {
        "description": (
            "整包翻译前的只读盘点：Ren'Py 引擎识别、翻译模板列表、条目数、预计批次、"
            "翻译后端配置现状，不写任何东西。Read-only inventory before a full-game"
            " translation: engine, templates, unit counts, estimated batches, backend"
            " status (writes nothing)."
        ),
        "annotations": _annotations(ro=True, destr=False, idem=True, world=False),
        "schema": {
            "type": "object",
            "properties": {
                "game": {
                    "type": "string",
                    "description": (
                        "工作区内 games/ 或 extracted/ 下的游戏相对路径，如 games/某游戏 / "
                        "Game directory relative to the workspace (games/ or extracted/)"
                    ),
                },
            },
            "required": ["game"],
        },
    },
    "translate_pipeline_start": {
        "description": (
            "启动整包翻译流水线（长任务，后台跑）：先 action_plan 出计划卡，用户确认拿到"
            "一次性 token 再调用；立即返回 run_id，用 translate_pipeline_status 汇报进度。"
            "只新增 game/tl/gga_<目标>/ 补丁目录，不改原脚本。Start the full-game"
            " translation pipeline in the background after plan card + one-time token;"
            " returns run_id immediately, never touches original scripts."
        ),
        "annotations": _annotations(ro=False, destr=True, idem=False, world=False),
        "schema": {
            "type": "object",
            "properties": {
                "game": {
                    "type": "string",
                    "description": (
                        "工作区内 games/ 或 extracted/ 下的游戏相对路径 / Game directory"
                        " relative to the workspace"
                    ),
                },
                "template": {
                    "type": "string",
                    "description": (
                        "翻译模板语言标识（game/tl/<template> 的目录名）；只有一个模板时可留空"
                        " / Template language id; leave empty when there is exactly one"
                    ),
                },
                "target": {
                    "type": "string",
                    "description": (
                        "目标语言标识，如 zh_hans（默认）/ Target language id, e.g. zh_hans"
                    ),
                },
                "backend": {
                    "type": "string",
                    "description": (
                        "翻译后端 kind（translate_pipeline_preview 里看到的已启用项之一）/ "
                        "Backend kind, one of the enabled entries in translate_pipeline_preview"
                    ),
                },
                "plan": {
                    "type": "object",
                    "description": (
                        "action_plan 出的计划卡，原样传入 / Plan card from action_plan"
                    ),
                },
                "confirmation_token": {
                    "type": "string",
                    "description": (
                        "本地签发的一次性确认 token / One-time token from the local GUI/CLI"
                    ),
                },
            },
            "required": [
                "game",
                "template",
                "target",
                "backend",
                "plan",
                "confirmation_token",
            ],
        },
    },
    "translate_pipeline_status": {
        "description": (
            "查整包翻译流水线进度：状态/阶段/已翻/失败/警告与随机抽检样本，只读，"
            "供在对话里汇报。Report pipeline progress and spot-check samples"
            " (read-only)."
        ),
        "annotations": _annotations(ro=True, destr=False, idem=True, world=False),
        "schema": {
            "type": "object",
            "properties": {
                "run_id": {
                    "type": "string",
                    "description": (
                        "流水线 run_id（translate_pipeline_start 返回的）；不传默认最新一条 / "
                        "Run id from translate_pipeline_start; defaults to the latest run"
                    ),
                },
            },
        },
    },
    "translate_pipeline_cancel": {
        "description": (
            "取消在跑的整包翻译流水线（协作式，当前批次翻完就停，进度不丢）：先 action_plan"
            " 出计划卡、拿一次性 token 再调用。Cancel a running pipeline (cooperative,"
            " finished progress is kept); requires plan card + one-time token."
        ),
        "annotations": _annotations(ro=False, destr=True, idem=False, world=False),
        "schema": {
            "type": "object",
            "properties": {
                "run_id": {
                    "type": "string",
                    "description": (
                        "要取消的 run_id；不传默认当前在跑的那条 / Run id to cancel;"
                        " defaults to the currently running one"
                    ),
                },
                "plan": {
                    "type": "object",
                    "description": (
                        "action_plan 出的计划卡，原样传入 / Plan card from action_plan"
                    ),
                },
                "confirmation_token": {
                    "type": "string",
                    "description": (
                        "本地签发的一次性确认 token / One-time token from the local GUI/CLI"
                    ),
                },
            },
            "required": ["run_id", "plan", "confirmation_token"],
        },
    },
    "translate_pipeline_rollback": {
        "description": (
            "回滚整包翻译补丁：把游戏里的 gga_<目标> 目录整体移进工作区备份区（不真删），"
            "游戏回到打补丁前状态；先 action_plan 出计划卡、拿一次性 token 再调用。"
            "Roll a pipeline patch back by moving it into the workspace backup area;"
            " requires plan card + one-time token."
        ),
        "annotations": _annotations(ro=False, destr=True, idem=False, world=False),
        "schema": {
            "type": "object",
            "properties": {
                "run_id": {
                    "type": "string",
                    "description": (
                        "要回滚的 run_id；不传默认最新一条 / Run id to roll back;"
                        " defaults to the latest run"
                    ),
                },
                "plan": {
                    "type": "object",
                    "description": (
                        "action_plan 出的计划卡，原样传入 / Plan card from action_plan"
                    ),
                },
                "confirmation_token": {
                    "type": "string",
                    "description": (
                        "本地签发的一次性确认 token / One-time token from the local GUI/CLI"
                    ),
                },
            },
            "required": ["run_id", "plan", "confirmation_token"],
        },
    },
}


def _humanize_tool_error(e: Exception) -> str:
    """工具报错转人话并给下一步，不外露 Python 类名（#167 第 5 条）。"""
    if isinstance(e, ConfirmationRequired):
        hint = getattr(e, "hint", None) or (
            "先调 cleanup_plan 出计划，再由用户在存储与清理页确认后拿确认 token，才可重试。"
        )
        return f"需要用户确认：{e}。{hint}"
    if isinstance(e, PipelineError):
        # 整包流水线的可预期错误：message 本来就是给人看的，带上错误码方便对账
        return f"{e}（错误码 {e.code}）"
    if isinstance(e, FileNotFoundError):
        return f"文件或目录不存在：{e}。先用 library_games 确认路径，再重试。"
    if isinstance(e, PermissionError):
        return f"没有权限访问：{e}。检查文件是否被占用或所在盘是否可用。"
    if isinstance(e, ValueError):
        return f"参数不合法：{e}。修正输入后重试。"
    return f"执行出错：{e}。请检查输入与工作区状态后重试；反复失败请到对应页面手动操作。"


def handle(reg: ToolRegistry, msg: dict) -> dict | None:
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
            if p.get("name") not in reg.tools:
                return {
                    "jsonrpc": "2.0",
                    "id": rid,
                    "error": {"code": -32602, "message": f"unknown tool {p.get('name')}"},
                }
            out = reg.call(p["name"], **p.get("arguments", {}))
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


def serve(reg: ToolRegistry, stdin=None, stdout=None) -> None:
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
            handle(reg, msg)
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
