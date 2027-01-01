"""用 Ren'Py 生成的翻译模板构建独立的 GGA 语言补丁。"""

from __future__ import annotations

import ast
import hashlib
import json
import os
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from gg_agent.core.safety import guarded_write

_LANGUAGE = re.compile(r"[a-z][a-z0-9_]{0,31}")
_HEADER = re.compile(r"translate ([a-z][a-z0-9_]*) ([a-zA-Z_][a-zA-Z_0-9]*):")
_QUOTED = r'"(?:[^"\\]|\\.)*"'
# 台词语句在字符串后还能带属性：nointeract、nvl、立绘属性、id "..."。补丁必须原样带回。
_TAIL = r'(?: [a-zA-Z_][a-zA-Z_0-9]*(?: "[^"\\\n]*")?)*'
_SAY = re.compile(rf"(?:(?P<speaker>[a-zA-Z][a-zA-Z_0-9]*) )?(?P<text>{_QUOTED})(?P<tail>{_TAIL})?")
_STRING = re.compile(rf"(?P<kind>old|new) (?P<text>{_QUOTED})")
# 保证生成的行是对白，而不是形似「词 + 字符串」的 Ren'Py 语句。
_STATEMENTS = frozenset(
    [
        "add",
        "at",
        "call",
        "camera",
        "default",
        "define",
        "else",
        "elif",
        "for",
        "hide",
        "if",
        "image",
        "init",
        "jump",
        "label",
        "menu",
        "nvl",
        "old",
        "new",
        "on",
        "parallel",
        "pass",
        "pause",
        "play",
        "python",
        "queue",
        "return",
        "scene",
        "screen",
        "show",
        "stop",
        "style",
        "transform",
        "translate",
        "voice",
        "while",
        "window",
        "with",
    ]
)
_CONTROL = re.compile(r"\[\[|\{\{|\[[^\[\]\n]+\]|\{[^{}\n]+\}|\\|%\([^)]+\)[a-zA-Z]|%[a-zA-Z%]")
_MAX_TEMPLATE = 8_000_000
_MAX_BATCH_CHARS = 6_000
_MAX_BATCH_ITEMS = 24


class LocalizationError(ValueError):
    pass


@dataclass(frozen=True)
class TextUnit:
    id: str
    text: str
    speaker: str | None


@dataclass(frozen=True)
class _Block:
    label: str
    units: tuple[TextUnit, ...]
    # 与 units 对位，记下每条台词自带的语句属性
    tails: tuple[str, ...]


@dataclass(frozen=True)
class Plan:
    game: Path
    template: str
    blocks: tuple[_Block, ...]
    sources: tuple[tuple[str, str], ...]

    @property
    def units(self) -> tuple[TextUnit, ...]:
        return tuple(unit for block in self.blocks for unit in block.units)


def _literal(token: str) -> str:
    value = ast.literal_eval(token)
    if any(ord(ch) < 32 and ch not in "\n\t" for ch in value):
        raise LocalizationError("模板文本含有不支持的控制字符")
    return value


def _parse(path: str, text: str, language: str) -> list[_Block]:
    blocks: list[_Block] = []
    label: str | None = None
    units: list[TextUnit] = []
    tails: list[str] = []
    comments: list[tuple[str | None, str, str]] = []
    pending: str | None = None

    def finish():
        if pending is not None or (label not in {None, "strings"} and len(comments) != len(units)):
            raise LocalizationError(f"翻译块不完整：{path} ({label})")
        if label is not None:
            if not units:
                raise LocalizationError(f"空翻译块：{path} ({label})")
            blocks.append(_Block(label, tuple(units), tuple(tails)))

    for number, line in enumerate(text.splitlines(), 1):
        value = line.strip()
        if not value:
            continue
        header = _HEADER.fullmatch(line)
        if header is not None and header[1] == language:
            finish()
            label, units, comments = header[2], [], []
            tails = []
            continue
        if value.startswith("#") and (not line.startswith("    # ") or label in {None, "strings"}):
            continue
        if label is None or not line.startswith("    ") or line[4:] != value:
            raise LocalizationError(f"不支持的翻译模板行：{path}:{number}")
        try:
            if label == "strings":
                match = _STRING.fullmatch(value)
                if match is not None:
                    data = _literal(match["text"])
                    if match["kind"] == "old" and pending is None:
                        pending = data
                        continue
                    if match["kind"] == "new" and pending is not None and data in {"", pending}:
                        units.append(TextUnit(f"{path}:{label}:{number}", pending, None))
                        pending = None
                        continue
            else:
                comment = value.startswith("# ")
                match = _SAY.fullmatch(value[2:] if comment else value)
                if match and match["speaker"] not in _STATEMENTS:
                    speaker = match["speaker"]
                    data = _literal(match["text"])
                    tail = match["tail"] or ""
                    if comment and not units:
                        comments.append((speaker, data, tail))
                        continue
                    index = len(units)
                    if not comment and index < len(comments):
                        original_speaker, original, original_tail = comments[index]
                        if (
                            speaker == original_speaker
                            and tail == original_tail
                            and data in {"", original}
                        ):
                            units.append(TextUnit(f"{label}:{index}", original, speaker))
                            tails.append(tail)
                            continue
        except (SyntaxError, ValueError) as exc:
            raise LocalizationError(f"无效的翻译模板文本：{path}:{number}") from exc
        raise LocalizationError(f"不支持的翻译模板行：{path}:{number}")
    finish()
    return blocks


def _check_folder(path: Path) -> Path:
    if path.is_symlink() or path.is_junction() or not path.is_dir():
        raise LocalizationError(f"目录不存在，或不是普通目录：{path}")
    return path


def load_template(game: Path, language: str) -> Plan:
    """game 指向包含 game/ 的项目；只读取官方模板，不运行游戏脚本。"""
    if not _LANGUAGE.fullmatch(language) or language.startswith("gga_"):
        raise LocalizationError("模板语言标识无效，且不能以 gga_ 开头")
    game = game.resolve(strict=True)
    tl = _check_folder(_check_folder(game / "game") / "tl")
    root = _check_folder(tl / language)
    blocks = []
    sources = []
    labels: set[str] = set()
    originals: set[str] = set()
    size = 0
    for directory, dirs, files in os.walk(root, onerror=_raise_walk_error):
        dirs.sort()
        for sub in dirs:
            _check_folder(Path(directory) / sub)
        for filename in sorted(files):
            if not filename.endswith(".rpy"):
                continue
            path = Path(directory) / filename
            relative = path.relative_to(root).as_posix()
            if (
                path.is_symlink()
                or not path.is_file()
                or path.stat().st_size > _MAX_TEMPLATE - size
            ):
                raise LocalizationError(f"模板文件不是普通文件或已超出大小上限：{relative}")
            with path.open("rb") as stream:
                data = stream.read(_MAX_TEMPLATE - size + 1)
            size += len(data)
            if size > _MAX_TEMPLATE:
                raise LocalizationError("模板文件已超出大小上限")
            sources.append((relative, hashlib.sha256(data).hexdigest()))
            try:
                text = data.decode("utf-8-sig")
            except UnicodeError as exc:
                raise LocalizationError(f"模板不是 UTF-8：{relative}") from exc
            for block in _parse(relative, text, language):
                if block.label != "strings":
                    if block.label in labels:
                        raise LocalizationError(f"重复的对白块：{block.label}")
                    labels.add(block.label)
                else:
                    for unit in block.units:
                        if unit.text in originals:
                            raise LocalizationError(f"重复的字符串条目：{relative}")
                        originals.add(unit.text)
                blocks.append(block)
    if not blocks:
        raise LocalizationError("没有找到可翻译的 Ren'Py 模板文本")
    return Plan(game, language, tuple(blocks), tuple(sources))


def _raise_walk_error(exc: OSError) -> None:
    raise exc


def _controls(text: str) -> tuple[Counter[str], str]:
    return Counter(_CONTROL.findall(text)), _CONTROL.sub("", text)


def validate_translation(unit: TextUnit, translation: str) -> None:
    original, _ = _controls(unit.text)
    if not isinstance(translation, str) or not translation.strip() or len(translation) > 12_000:
        raise LocalizationError(f"空译文或长度超限：{unit.id}")
    if any(ord(ch) < 32 and ch not in "\n\t" for ch in translation):
        raise LocalizationError(f"译文含无效控制字符：{unit.id}")
    actual, rest = _controls(translation)
    # 插值可换序，但成对标签不能被重排；未识别的开括号也不能交给游戏解释。
    original_tags = [token for token in _CONTROL.findall(unit.text) if token.startswith("{")]
    translated_tags = [token for token in _CONTROL.findall(translation) if token.startswith("{")]
    if actual != original or original_tags != translated_tags or "[" in rest or "{" in rest:
        raise LocalizationError(f"译文的占位符或标签不一致：{unit.id}")


def _batches(units: tuple[TextUnit, ...]):
    batch = []
    size = 0
    for unit in units:
        if len(unit.text) > _MAX_BATCH_CHARS:
            raise LocalizationError(f"单条原文超出批次上限：{unit.id}")
        if batch and (len(batch) == _MAX_BATCH_ITEMS or size + len(unit.text) > _MAX_BATCH_CHARS):
            yield tuple(batch)
            batch, size = [], 0
        batch.append(unit)
        size += len(unit.text)
    if batch:
        yield tuple(batch)


def translate_plan(
    plan: Plan, translate: Callable[[tuple[TextUnit, ...]], dict[str, str]]
) -> dict[str, str]:
    results = {}
    for batch in _batches(plan.units):
        values = translate(batch)
        if not isinstance(values, dict) or values.keys() != {unit.id for unit in batch}:
            raise LocalizationError("模型返回的条目 ID 与当前批次不一致")
        for unit in batch:
            validate_translation(unit, values[unit.id])
        results.update(values)
    return results


def render(plan: Plan, language: str, translations: dict[str, str]) -> bytes:
    if not _LANGUAGE.fullmatch(language):
        raise LocalizationError("目标语言标识无效")
    target = f"gga_{language}"
    if translations.keys() != {unit.id for unit in plan.units}:
        raise LocalizationError("译文条目与模板不一致，不能生成补丁")
    lines = [
        "# GG-Agent language patch",
        "",
        "# 首次启动（还没存过偏好）默认用本补丁；游戏自己设了 config.default_language 时不覆盖",
        "init -1 python:",
        "    if config.default_language is None:",
        f'        config.default_language = "{target}"',
        "",
    ]
    for block in plan.blocks:
        lines.append(f"translate {target} {block.label}:")
        for index, unit in enumerate(block.units):
            result = translations[unit.id]
            validate_translation(unit, result)
            quoted = json.dumps(result, ensure_ascii=False)
            if block.label == "strings":
                lines.extend(
                    (
                        f"    old {json.dumps(unit.text, ensure_ascii=False)}",
                        f"    new {quoted}",
                    )
                )
            else:
                prefix = f"{unit.speaker} " if unit.speaker else ""
                lines.append(f"    {prefix}{quoted}{block.tails[index]}")
        lines.append("")
    return ("\n".join(lines) + "\n").encode("utf-8")


def patch_destination(plan: Plan, language: str) -> Path:
    if not _LANGUAGE.fullmatch(language):
        raise LocalizationError("目标语言标识无效")
    tl = _check_folder(_check_folder(plan.game / "game") / "tl")
    dest = tl / f"gga_{language}"
    if dest.exists() or dest.is_symlink() or dest.is_junction():
        raise LocalizationError("目标语言目录已存在，拒绝覆盖")
    return dest


# 启动即中文（M2）：补丁目录里附带的语言开关，文件名 000 前缀让 Ren'Py
# 尽早加载。只随 install 在全新目录里新增，不可能覆盖任何已有文件。
_AUTOLANG_NAME = "000gga_autolang.rpy"


def _autolang_data(language: str) -> bytes:
    target = f"gga_{language}"
    return (
        f'# GG-Agent auto language switch\n\ninit python:\n    config.language = "{target}"\n'
    ).encode()


def install(
    plan: Plan, language: str, translations: dict[str, str], auto_language: bool = True
) -> Path:
    """只能安装到全新的语言目录；已存在的语言包一律不覆盖。

    auto_language（默认开）时附带写 000gga_autolang.rpy，把启动默认语言
    设成补丁语言；补丁目录本身必须全新（patch_destination 拒绝已存在的
    目录），所以这个附带文件同样是只新增、零覆盖。用户不要自动切语言时
    传 auto_language=False，不生成。
    """
    data = render(plan, language, translations)
    if load_template(plan.game, plan.template) != plan:
        raise LocalizationError("模板在翻译过程中发生变化，未安装补丁")
    dest = patch_destination(plan, language)
    try:
        dest.mkdir()
    except FileExistsError as exc:
        raise LocalizationError("目标语言目录已存在，拒绝覆盖") from exc
    output = dest / "localization.rpy"
    guarded_write(output, data, dest)
    if auto_language:
        guarded_write(dest / _AUTOLANG_NAME, _autolang_data(language), dest)
    return output
