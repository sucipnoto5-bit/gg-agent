"""解读说明驱动的存档数值编辑引擎（#260 D1）。

边界（如实）：
- 只改明文 JSON 存档：RPG Maker MV/MZ 的 ``.rpgsave``（base64+zlib 包 JSON）
  和任意通用 JSON 存档。二进制/专有格式（Ren'Py ``.save``、Ruby Marshal、
  自定义打包）不做盲扫盲改——解析不了就如实报错，绝不猜。
- 定位完全按用户给的「解读说明」映射（显示标签 → 真实存储路径 → 类型/换算），
  引擎不猜路径、不静默跳过：找不到键 / 类型对不上 / 出范围，全部如实报错。
- 只改数据段：JSON 存档整个文件就是数据；二进制（可能含代码段）根本不碰。
- 写回四步（备份 → 原子写入 → SHA256 校验 → 失败回滚）全部复用 core.safety
  的 guarded_write / rollback，不重造轮子；全程写 op_log（core.db），可追溯，
  备份留在工作区 ``backups/value-engine/`` 下，事后可按 SHA256 精确还原。
- 确认门在 server 层：先出计划卡（只读预览），用户在界面确认拿到一次性
  确认码才落盘（复用 core.agent_plans 的计划文件与确认码机制）。

换算语义：字段可声明 ``scale``（显示值 = 存储值 × scale）。用户请求里的
数值一律按「显示值」给，引擎换算回存储值再写入；换算不整除就拒绝，不瞎舍入。
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import uuid
import zlib
from pathlib import Path
from typing import Any

from gg_agent.core import db
from gg_agent.core.safety import Backup, guarded_write, rollback, sha256_file
from gg_agent.m4_gamedata import save_inspect

# 硬限制（与 save_inspect 同口径：能读的才谈得上改）
MAX_CHANGES = 64
MAX_FIELDS = 512

FIELD_TYPES = ("int", "float", "str", "bool")
OPS = ("set", "add")
WRAPPERS = ("plain", "base64_zlib")

# 备份落在工作区 backups/<这个目录名>/ 下，rollback 按这里的相对路径找
BACKUP_DIR_NAME = "value-engine"

_SHA256_RE = re.compile(r"[0-9a-f]{64}")


class ValuesError(RuntimeError):
    """带稳定 code 的数值编辑错误，server 直接映射到错误信封。"""

    def __init__(self, code: str, message: str, *, status: int = 422):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


# ---------------------------------------------------------------------------
# 解读说明：加载与校验（格式不设死，但引擎只按声明的映射干活）
# ---------------------------------------------------------------------------


def load_spec(source: dict | str | Path) -> dict:
    """加载并严格校验一份解读说明。source 是 JSON 对象或文件路径。"""
    if isinstance(source, dict):
        raw = source
    elif isinstance(source, (str, Path)):
        path = Path(source)
        if not path.is_file():
            raise ValuesError("spec_missing", f"解读说明文件不存在: {path}", status=404)
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise ValuesError(
                "spec_unreadable", f"解读说明读不了或不是 JSON：{type(e).__name__}"
            ) from e
    else:
        raise ValuesError("spec_invalid", "解读说明要传 JSON 对象或文件路径")
    return _validate_spec(raw)


def _validate_spec(raw: Any) -> dict:
    if not isinstance(raw, dict):
        raise ValuesError("spec_invalid", "解读说明顶层要是 JSON 对象")
    game = raw.get("game")
    if not isinstance(game, str) or not game.strip():
        raise ValuesError("spec_invalid", "解读说明缺 game（游戏名，给人看的标识）")
    fields_raw = raw.get("fields")
    if not isinstance(fields_raw, list) or not fields_raw:
        raise ValuesError(
            "spec_invalid",
            "解读说明缺 fields：至少要一条「标签 → 存储路径」映射，引擎只按映射定位，绝不猜",
        )
    if len(fields_raw) > MAX_FIELDS:
        raise ValuesError("spec_invalid", f"解读说明字段太多：{len(fields_raw)} > {MAX_FIELDS}")
    fields: list[dict] = []
    labels: set[str] = set()
    for idx, item in enumerate(fields_raw, 1):
        field = _validate_field(item)
        if field["label"] in labels:
            raise ValuesError(
                "spec_invalid", f"解读说明第 {idx} 条：标签 {field['label']!r} 重复，标签是唯一键"
            )
        labels.add(field["label"])
        fields.append(field)

    out: dict[str, Any] = {"game": game.strip(), "fields": fields}

    wrapper = raw.get("wrapper")
    if wrapper is not None:
        if wrapper not in WRAPPERS:
            raise ValuesError(
                "spec_invalid", f"wrapper 只认 {'/'.join(WRAPPERS)}，收到 {wrapper!r}"
            )
        out["wrapper"] = wrapper

    save_file = raw.get("save_file")
    if save_file is not None:
        if (
            not isinstance(save_file, str)
            or not save_file.strip()
            or "/" in save_file
            or "\\" in save_file
            or save_file in (".", "..")
        ):
            raise ValuesError(
                "spec_invalid",
                "save_file 要是单个文件名（不带路径分隔符），它和 save_dir 拼出存档位置",
            )
        out["save_file"] = save_file

    templates_raw = raw.get("templates")
    if templates_raw is not None:
        type_by_label = {f["label"]: f["type"] for f in fields}
        out["templates"] = _validate_templates(templates_raw, type_by_label)
    return out


def _validate_field(item: Any) -> dict:
    if not isinstance(item, dict):
        raise ValuesError(
            "spec_invalid", "字段条目要是对象 {label, path, type?, scale?, min?, max?}"
        )
    label = item.get("label")
    if not isinstance(label, str) or not label.strip():
        raise ValuesError("spec_invalid", "字段缺 label（显示标签，非空字符串）")
    path = item.get("path")
    if not isinstance(path, str):
        raise ValuesError("spec_invalid", f"{label} 字段缺 path（存档里的真实键路径）")
    _parse_path(path)  # 语法不对在这里就拦
    ftype = item.get("type", "int")
    if ftype not in FIELD_TYPES:
        raise ValuesError(
            "spec_invalid", f"{label} 的 type 只认 {'/'.join(FIELD_TYPES)}，收到 {ftype!r}"
        )
    scale = item.get("scale", 1)
    if isinstance(scale, bool) or not isinstance(scale, (int, float)) or scale <= 0:
        raise ValuesError(
            "spec_invalid", f"{label} 的 scale 要是大于 0 的数字（显示值 = 存储值 × scale）"
        )
    if ftype in ("str", "bool") and scale != 1:
        raise ValuesError("spec_invalid", f"{label} 是 {ftype}，不参与换算，scale 必须是 1")
    out: dict[str, Any] = {"label": label.strip(), "path": path, "type": ftype, "scale": scale}
    bounds: dict[str, Any] = {}
    for name in ("min", "max"):
        if item.get(name) is not None:
            value = item[name]
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValuesError("spec_invalid", f"{label} 的 {name} 要是数字（存储值口径）")
            if ftype in ("str", "bool"):
                raise ValuesError("spec_invalid", f"{label} 是 {ftype}，不收 {name} 数值范围")
            bounds[name] = value
    if "min" in bounds and "max" in bounds and bounds["min"] > bounds["max"]:
        raise ValuesError("spec_invalid", f"{label} 的 min 大于 max")
    out.update(bounds)
    note = item.get("note")
    if note is not None:
        if not isinstance(note, str):
            raise ValuesError("spec_invalid", f"{label} 的 note 要是字符串")
        out["note"] = note
    return out


def _validate_templates(raw: Any, type_by_label: dict[str, str]) -> dict:
    if not isinstance(raw, dict):
        raise ValuesError("spec_invalid", "templates 要是对象 {模板名: {set/add: {标签: 值}}}")
    out: dict[str, dict] = {}
    for name, body in raw.items():
        if not isinstance(name, str) or not name.strip():
            raise ValuesError("spec_invalid", "模板名要是非空字符串")
        if not isinstance(body, dict):
            raise ValuesError("spec_invalid", f"模板 {name} 要是对象，只收 set/add 两个键")
        setmap = body.get("set", {})
        addmap = body.get("add", {})
        if not isinstance(setmap, dict) or not isinstance(addmap, dict):
            raise ValuesError("spec_invalid", f"模板 {name} 的 set/add 要是对象 {{标签: 值}}")
        if not setmap and not addmap:
            raise ValuesError("spec_invalid", f"模板 {name} 什么都没改（set/add 都空）")
        for label in (*setmap, *addmap):
            if label not in type_by_label:
                raise ValuesError("spec_invalid", f"模板 {name} 里的标签 {label!r} 不在 fields 里")
        for label, value in setmap.items():
            ftype = type_by_label[label]
            if ftype in ("int", "float"):
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    raise ValuesError("spec_invalid", f"模板 {name}：{label} 的值要是数字")
            elif ftype == "bool" and not isinstance(value, bool):
                raise ValuesError("spec_invalid", f"模板 {name}：{label} 的值要是布尔")
            elif ftype == "str" and not isinstance(value, str):
                raise ValuesError("spec_invalid", f"模板 {name}：{label} 的值要是字符串")
        for label, value in addmap.items():
            ftype = type_by_label[label]
            if (
                ftype not in ("int", "float")
                or isinstance(value, bool)
                or not isinstance(value, (int, float))
            ):
                raise ValuesError(
                    "spec_invalid", f"模板 {name}：add 只对数字字段生效，{label} 的值要是数字"
                )
        out[name.strip()] = {"set": dict(setmap), "add": dict(addmap)}
    return out


# ---------------------------------------------------------------------------
# 存档读写：wrapper（plain JSON / base64+zlib）
# ---------------------------------------------------------------------------


def detect_wrapper(path: str | Path, spec: dict) -> str:
    """包装方式：解读说明显式声明优先，否则按后缀认 .rpgsave。"""
    wrapper = spec.get("wrapper")
    if wrapper is None:
        wrapper = "base64_zlib" if Path(path).suffix.lower() == ".rpgsave" else "plain"
    if wrapper not in WRAPPERS:
        raise ValuesError("spec_invalid", f"wrapper 只认 {'/'.join(WRAPPERS)}，收到 {wrapper!r}")
    return wrapper


def read_save(path: str | Path, wrapper: str) -> Any:
    """按 wrapper 解出 JSON 结构。解不出就如实报错，绝不盲改。"""
    path = Path(path)
    raw = path.read_bytes()
    if len(raw) > save_inspect.MAX_FILE_SIZE:
        raise ValuesError(
            "save_too_big",
            f"存档 {path.name} 有 {len(raw)} 字节，超过解析上限 {save_inspect.MAX_FILE_SIZE}，不动",
        )
    try:
        if wrapper == "base64_zlib":
            decoded = base64.b64decode(raw, validate=False)
            try:
                text = zlib.decompress(decoded).decode("utf-8")
            except (zlib.error, UnicodeDecodeError):
                text = decoded.decode("utf-8")  # 明文 JSON 塞进 .rpgsave 的做法也存在
        else:
            text = raw.decode("utf-8")
        data = json.loads(text)
    except (UnicodeDecodeError, ValueError) as e:
        raise ValuesError(
            "save_unreadable",
            f"存档 {path.name} 按 wrapper={wrapper} 解不出 JSON（{type(e).__name__}）。"
            "二进制/专有格式本轮不做盲改",
        ) from e
    if not isinstance(data, (dict, list)):
        raise ValuesError("save_unreadable", "存档顶层不是 JSON 对象/数组，结构不认识，不动")
    return data


def dump_save(data: Any, wrapper: str) -> bytes:
    """把 JSON 结构按 wrapper 编回字节。注意：重序列化不保留原有排版，
    游戏自己会重读重写存档所以没有影响；回滚靠备份逐字节还原。"""
    text = json.dumps(data, ensure_ascii=False)
    blob = text.encode("utf-8")
    if wrapper == "base64_zlib":
        blob = base64.b64encode(zlib.compress(blob))
    return blob


# ---------------------------------------------------------------------------
# 路径定位：与 save_inspect 的 fields 键口径一致（a.b[0].c）
# ---------------------------------------------------------------------------


class _Miss(Exception):
    def __init__(self, path_text: str):
        super().__init__(path_text)
        self.path_text = path_text


def _parse_path(raw: str) -> list:
    """解析 `gold` / `actors[0].hp` / `items[1][2]` 形状的路径。

    语法不对（空段、连续点、悬空括号、非数字索引、`.[]` 错位）一律报错：
    路径是解读说明的核心，宁可拒改也不能猜。
    """
    s = raw.strip()
    if not s:
        raise ValuesError("spec_invalid", "路径是空的")
    tokens: list = []
    i, n = 0, len(s)
    need_sep = False  # 已读过一段，下一段必须以 . 或 [ 开头（或结束）
    while i < n:
        ch = s[i]
        if need_sep:
            if ch == "[":
                pass
            elif ch == ".":
                i += 1
                if i >= n or s[i] in ".[":
                    raise ValuesError("spec_invalid", f"路径不合法: {raw!r}（有空段或错位）")
                ch = s[i]
            else:
                raise ValuesError(
                    "spec_invalid", f"路径不合法: {raw!r}（段与段之间要 . 或 [索引]）"
                )
        if ch == "[":
            j = s.find("]", i)
            if j < 0 or not s[i + 1 : j].isdigit():
                raise ValuesError("spec_invalid", f"路径不合法: {raw!r}（[ ] 里要是非负整数）")
            tokens.append(int(s[i + 1 : j]))
            i = j + 1
        else:
            j = i
            while j < n and s[j] not in ".[":
                j += 1
            name = s[i:j]
            if not name or name != name.strip():
                raise ValuesError(
                    "spec_invalid", f"路径不合法: {raw!r}（键名不能为空或带首尾空格）"
                )
            tokens.append(name)
            i = j
        need_sep = True
    return tokens


def _locate(data: Any, tokens: list) -> tuple[Any, Any, Any]:
    """沿路径走到目标：返回 (容器, 最后一个键, 当前值)。缺失抛 _Miss。

    只定位已存在的键：往存档里造新键不在 D1 范围（造出来的结构游戏不认）。"""
    node = data
    for token in tokens[:-1]:
        if isinstance(node, dict) and isinstance(token, str):
            if token not in node:
                raise _Miss(_path_text(tokens))
            node = node[token]
        elif isinstance(node, list) and isinstance(token, int) and 0 <= token < len(node):
            node = node[token]
        else:
            raise _Miss(_path_text(tokens))
    last = tokens[-1]
    if isinstance(node, dict) and isinstance(last, str) and last in node:
        return node, last, node[last]
    if isinstance(node, list) and isinstance(last, int) and 0 <= last < len(node):
        return node, last, node[last]
    raise _Miss(_path_text(tokens))


def _path_text(tokens: list) -> str:
    out = ""
    for token in tokens:
        if isinstance(token, int):
            out += f"[{token}]"
        else:
            out += f".{token}" if out else token
    return out


# ---------------------------------------------------------------------------
# 计划：定位 + 校验 + 换算（只读，不动文件）
# ---------------------------------------------------------------------------


def resolve_template(spec: dict, name: str) -> list[dict]:
    """把解读说明里的模板展开成 changes 列表（数据驱动，不硬编码）。"""
    templates = spec.get("templates") or {}
    template = templates.get(name)
    if template is None:
        known = "、".join(sorted(templates)) or "（没定义任何模板）"
        raise ValuesError("template_unknown", f"解读说明里没有模板 {name!r}，可用的有：{known}")
    changes = [
        {"label": label, "value": value, "op": "set"}
        for label, value in (template.get("set") or {}).items()
    ]
    changes += [
        {"label": label, "value": value, "op": "add"}
        for label, value in (template.get("add") or {}).items()
    ]
    return changes


def plan_changes(save_path: str | Path, spec: dict, changes: list[dict]) -> list[dict]:
    """按解读说明在当前存档内容里逐条定位并校验，返回逐字段计划。

    一条不过就收集所有问题一次性报出来（不静默跳过、也不 fail-fast 藏问题）。
    """
    save_path = Path(save_path)
    if not save_path.is_file():
        raise ValuesError("save_missing", f"存档文件不存在: {save_path}", status=404)
    if not isinstance(changes, list) or not changes:
        raise ValuesError("changes_empty", "changes 要是非空列表（或用 template 名）")
    if len(changes) > MAX_CHANGES:
        raise ValuesError("changes_too_many", f"一次最多改 {MAX_CHANGES} 处，收到 {len(changes)}")
    spec = load_spec(spec)  # 传进来的是原始 dict 时也按同一套校验走
    wrapper = detect_wrapper(save_path, spec)
    data = read_save(save_path, wrapper)
    return plan_changes_data(spec, data, changes)


def plan_changes_data(spec: dict, data: Any, changes: list[dict]) -> list[dict]:
    """对已解析的存档结构出计划（plan_changes 的内核，apply 也复用）。

    一条不过就把所有问题收集齐一次性报出来（不静默跳过、也不 fail-fast
    藏问题）；只有一处问题时保留它的具体错误码，方便上层对人话。
    """
    errors: list[ValuesError] = []
    resolved: list[dict] = []
    seen: set[str] = set()
    for idx, change in enumerate(changes, 1):
        try:
            row = _resolve_one(spec, data, change)
            if row["label"] in seen:
                raise ValuesError(
                    "changes_conflict",
                    f"{row['label']} 在同一次请求里出现了两次，请合并成一条",
                )
            seen.add(row["label"])
            resolved.append(row)
        except ValuesError as e:
            label = change.get("label") if isinstance(change, dict) else None
            errors.append(
                ValuesError(e.code, f"第 {idx} 条（{label}）：{e.message}", status=e.status)
            )
    if errors:
        if len(errors) == 1:
            raise errors[0]
        raise ValuesError(
            "changes_invalid",
            f"共 {len(errors)} 处对不上：" + "；".join(e.message for e in errors),
        )
    return resolved


def _resolve_one(spec: dict, data: Any, change: Any) -> dict:
    if not isinstance(change, dict):
        raise ValuesError("change_invalid", "改动条目要是对象 {label, value, op?}")
    label = change.get("label")
    if not isinstance(label, str) or not label:
        raise ValuesError("change_invalid", "改动条目缺 label")
    field = _field_by_label(spec, label)
    op = change.get("op", "set")
    if op not in OPS:
        raise ValuesError("op_invalid", f"op 只认 {'/'.join(OPS)}，收到 {op!r}")
    if "value" not in change:
        raise ValuesError("value_missing", f"{label} 缺 value（按显示值给，引擎按 scale 换算）")
    tokens = _parse_path(field["path"])
    try:
        _, _, old_stored = _locate(data, tokens)
    except _Miss as e:
        raise ValuesError(
            "field_missing",
            f"存档里找不到 {label} 对应的键 {e.path_text}：实际存档和解读说明对不上，"
            "不猜不跳过。确认解读说明是不是这个游戏这个版本的",
        ) from None
    _check_type(field, old_stored)
    new_stored = _compute_stored(field, old_stored, op, change["value"])
    _check_range(field, new_stored)
    scale = field["scale"]
    return {
        "label": field["label"],
        "path": field["path"],
        "type": field["type"],
        "op": op,
        "old_stored": old_stored,
        "new_stored": new_stored,
        "old_display": old_stored * scale,
        "new_display": new_stored * scale,
    }


def _field_by_label(spec: dict, label: str) -> dict:
    for field in spec["fields"]:
        if field["label"] == label:
            return field
    known = "、".join(f["label"] for f in spec["fields"])
    raise ValuesError("label_unknown", f"解读说明里没有标签 {label!r}，定义了的标签有：{known}")


def _type_name(value: Any) -> str:
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int"
    if isinstance(value, float):
        return "float"
    if isinstance(value, str):
        return "str"
    return type(value).__name__


def _check_type(field: dict, stored: Any) -> None:
    actual = _type_name(stored)
    if field["type"] != actual:
        raise ValuesError(
            "type_mismatch",
            f"{field['label']} 的解读说明写的是 {field['type']}，存档里实际是 {actual}"
            f"（{field['path']} = {stored!r}）。类型对不上不动手",
        )


def _compute_stored(field: dict, old_stored: Any, op: str, display_value: Any) -> Any:
    label = field["label"]
    ftype = field["type"]
    scale = field["scale"]
    if ftype in ("int", "float"):
        if isinstance(display_value, bool) or not isinstance(display_value, (int, float)):
            raise ValuesError(
                "value_type", f"{label} 的修改值要是数字（显示值口径），收到 {display_value!r}"
            )
        base = display_value / scale
        new = old_stored + base if op == "add" else base
        if ftype == "int":
            if isinstance(new, float) and not new.is_integer():
                raise ValuesError(
                    "scale_mismatch",
                    f"{label} 按换算率 scale={scale} 换算后不是整数：显示值 {display_value} → "
                    f"存储值 {new}。换算语义对不上，不做四舍五入",
                )
            return int(new)
        return float(new)
    if ftype == "bool":
        if op == "add":
            raise ValuesError("op_type", f"{label} 是布尔值，只支持 set")
        if not isinstance(display_value, bool):
            raise ValuesError("value_type", f"{label} 的修改值要是布尔，收到 {display_value!r}")
        return display_value
    # str
    if op == "add":
        raise ValuesError("op_type", f"{label} 是字符串，只支持 set")
    if not isinstance(display_value, str):
        raise ValuesError("value_type", f"{label} 的修改值要是字符串，收到 {display_value!r}")
    return display_value


def _check_range(field: dict, new_stored: Any) -> None:
    low = field.get("min")
    high = field.get("max")
    if low is not None and new_stored < low:
        raise ValuesError(
            "range_violation",
            f"{field['label']} 的合理范围是 [{low}, {high}]（存储值口径），{new_stored} 出界",
        )
    if high is not None and new_stored > high:
        raise ValuesError(
            "range_violation",
            f"{field['label']} 的合理范围是 [{low}, {high}]（存储值口径），{new_stored} 出界",
        )


def make_card(spec: dict, save_label: str, resolved: list[dict]) -> dict:
    """计划卡：改哪个游戏哪个字段、从什么改成什么（存储值 + 显示值都给）。"""
    lines = [
        f"{r['label']}（{r['path']}）：{r['old_display']} → {r['new_display']}" for r in resolved
    ]
    summary = f"修改 {spec['game']} 的存档 {save_label}，共 {len(resolved)} 处：{'；'.join(lines)}"
    return {
        "game": spec["game"],
        "save": save_label,
        "summary": summary,
        "fields": resolved,
        "warnings": [
            "写入会重排 JSON 排版（内容语义不变）；原文件先备份到 backups/value-engine/，"
            "失败或后悔都能按 SHA256 逐字节还原"
        ],
    }


def plan_id(params: dict) -> str:
    """计划指纹：参数逐字一致才放行执行（防篡改口径同 agent/tools）。"""
    raw = json.dumps(params, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------------------
# 执行：备份 → 写入 → SHA256 校验 → 失败回滚（core.safety 四步）+ op_log
# ---------------------------------------------------------------------------


def _log(
    db_path: Path | None,
    action: str,
    *,
    target: str = "",
    backup_path: str | None = None,
    status: str = "started",
    detail: str | None = None,
    operation_id: str | None = None,
) -> str:
    """全程操作日志：复用 core.db 的 op_log（append-only）。"""
    op = operation_id or uuid.uuid4().hex[:12]
    if db_path is None:
        return op
    with db.connect(db_path) as conn:
        db.log_op(
            conn,
            "m4",
            action,
            target=target,
            backup_path=backup_path,
            status=status,
            detail=detail,
            operation_id=op,
        )
    return op


def _changes_detail(resolved: list[dict]) -> str:
    return json.dumps(
        [
            {"label": r["label"], "op": r["op"], "old": r["old_stored"], "new": r["new_stored"]}
            for r in resolved
        ],
        ensure_ascii=False,
    )


def apply_changes(
    save_path: str | Path,
    spec: dict,
    changes: list[dict],
    *,
    backup_dir: str | Path,
    db_path: str | Path | None = None,
    operation_id: str | None = None,
) -> dict:
    """写回四步：备份 → guarded_write 原子写入 → SHA256 前后校验 → 失败自动回滚。

    执行时对「当前文件内容」重新定位与校验（计划之后存档可能被游戏改过），
    对不上就以现状如实报错，绝不按过期计划硬写。
    """
    save_path = Path(save_path)
    if not save_path.is_file():
        raise ValuesError("save_missing", f"存档文件不存在: {save_path}", status=404)
    op = _log(
        db_path,
        "values_apply",
        target=str(save_path),
        operation_id=operation_id,
        status="started",
    )
    spec = load_spec(spec)  # 传进来的是原始 dict 时也按同一套校验走
    wrapper = detect_wrapper(save_path, spec)
    try:
        data = read_save(save_path, wrapper)
        resolved = plan_changes_data(spec, data, changes)
        for row in resolved:
            _mutate(spec, data, row)
        new_bytes = dump_save(data, wrapper)
    except ValuesError as e:
        _log(
            db_path,
            "values_apply",
            target=str(save_path),
            status="failed",
            detail=e.message,
            operation_id=op,
        )
        raise
    bak = guarded_write(save_path, new_bytes, backup_dir)
    try:
        _post_verify(save_path, wrapper, spec, resolved)
    except ValuesError as e:
        rollback(bak)  # 备份原样还原 + SHA256 复验（core.safety）
        detail = f"写后复验失败，已从备份还原：{e.message}"
        _log(
            db_path,
            "values_apply",
            target=str(save_path),
            backup_path=str(bak.backup_path),
            status="rolled_back",
            detail=detail,
            operation_id=op,
        )
        raise ValuesError(
            "post_verify_failed", f"写入后复验没过，已从备份原样还原，存档保持原样：{e.message}"
        ) from e
    sha_after = sha256_file(save_path)
    _log(
        db_path,
        "values_apply",
        target=str(save_path),
        backup_path=str(bak.backup_path),
        status="success",
        detail=_changes_detail(resolved),
        operation_id=op,
    )
    return {
        "operation_id": op,
        "applied": resolved,
        "save": str(save_path),
        "backup": {
            "original": str(save_path),
            "backup_path": str(bak.backup_path),
            "sha256_before": bak.sha256,
            "sha256_after": sha_after,
        },
        "rolled_back": False,
    }


def _mutate(spec: dict, data: Any, row: dict) -> None:
    """把一条已校验的改动落到解析后的结构上（写前再定位再核一遍类型）。"""
    field = _field_by_label(spec, row["label"])
    tokens = _parse_path(field["path"])
    try:
        container, key, old = _locate(data, tokens)
    except _Miss as e:
        raise ValuesError(
            "field_missing", f"写入时找不到 {row['label']} 对应的键 {e.path_text}"
        ) from None
    _check_type(field, old)
    container[key] = row["new_stored"]


def _post_verify(save_path: Path, wrapper: str, spec: dict, resolved: list[dict]) -> None:
    """落盘后把文件重新读回来逐字段核对；对不上就交给上层回滚。"""
    data = read_save(save_path, wrapper)
    for row in resolved:
        field = _field_by_label(spec, row["label"])
        tokens = _parse_path(field["path"])
        try:
            _, _, now = _locate(data, tokens)
        except _Miss as e:
            raise ValuesError(
                "post_verify_mismatch", f"{row['label']} 写入后找不到键 {e.path_text}"
            ) from None
        if _type_name(now) != field["type"] or now != row["new_stored"]:
            raise ValuesError(
                "post_verify_mismatch",
                f"{row['label']} 写入后读回来是 {now!r}，不是计划里的 {row['new_stored']!r}",
            )


def restore_backup(
    save_path: str | Path,
    backup_path: str | Path,
    sha256_before: str,
    *,
    db_path: str | Path | None = None,
    operation_id: str | None = None,
) -> dict:
    """按记录的 SHA256 从备份精确还原存档（撤销一次 apply）。"""
    save_path = Path(save_path)
    backup_path = Path(backup_path)
    if not save_path.is_file():
        raise ValuesError("save_missing", f"存档文件不存在: {save_path}", status=404)
    if not backup_path.is_file():
        raise ValuesError("backup_missing", f"备份文件不存在: {backup_path}", status=404)
    if not isinstance(sha256_before, str) or not _SHA256_RE.fullmatch(sha256_before):
        raise ValuesError(
            "sha_invalid", "sha256_before 要是 64 位十六进制（apply 返回的 backup.sha256_before）"
        )
    actual = sha256_file(backup_path)
    if actual != sha256_before:
        raise ValuesError(
            "backup_mismatch",
            f"备份内容对不上申请回滚时记录的原文件（备份 SHA256 {actual[:12]}…，"
            f"记录 {sha256_before[:12]}…）。不拿对不上的备份覆盖存档",
        )
    op = _log(
        db_path,
        "values_rollback",
        target=str(save_path),
        backup_path=str(backup_path),
        operation_id=operation_id,
        status="started",
    )
    try:
        rollback(Backup(original=save_path, backup_path=backup_path, sha256=sha256_before))
    except Exception as e:  # SafetyError / OSError：还原失败必须如实报
        _log(
            db_path,
            "values_rollback",
            target=str(save_path),
            backup_path=str(backup_path),
            status="failed",
            detail=str(e),
            operation_id=op,
        )
        raise ValuesError("rollback_failed", f"还原失败：{e}") from e
    _log(
        db_path,
        "values_rollback",
        target=str(save_path),
        backup_path=str(backup_path),
        status="success",
        operation_id=op,
    )
    return {
        "operation_id": op,
        "restored": str(save_path),
        "sha256": sha256_file(save_path),
    }
