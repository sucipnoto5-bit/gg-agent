"""提示词包（#198 第 3 片）：统一文件 + 加载器，全部可编辑。

默认提示词随包分发在 prompt_data/*.md（中文 galgame 场景）；
用户覆盖放工作区 .gg-agent/prompts/<name>.md，改完即生效，
删掉覆盖文件即回退默认。加载回退链：工作区覆盖 → 包内默认 →
代码内兜底（包数据丢失也不崩）。占位符用 {name} 形式，
render 时未知占位符原样保留（翻译提示词里的 {name} 标签等）。
"""

from __future__ import annotations

import re
from pathlib import Path

PROMPTS = {
    "agent_system": {
        "title": "Agent 系统提示词",
        "description": "新会话首条消息前注入的工作台规矩（确认门、四区边界、回复风格）",
        "placeholders": [],
    },
    "translate": {
        "title": "翻译提示词（内置翻译层）",
        "description": "OpenAI 兼容/Ollama 后端逐句翻译的指令模板",
        "placeholders": ["source_lang", "target_lang"],
    },
    "translate_realtime": {
        "title": "实时翻译提示词（Luna 通道）",
        "description": "写入 Luna 自定义 promt 的模板，{srclang}/{tgtlang} 由 Luna 替换",
        "placeholders": ["srclang", "tgtlang"],
    },
}

_FALLBACKS = {
    "agent_system": "你是 GG-Agent 工作台助手，用中文简洁回复；写操作先出计划卡等用户确认。",
    "translate": (
        "你是游戏文本翻译机。把下面的{source_lang}文本翻译成{target_lang}，"
        "只输出译文，不要解释，不要加引号。保留换行与占位符。"
    ),
    "translate_realtime": (
        "你是翻译机。把下面的{srclang}文本翻译成{tgtlang}，只输出译文，不要解释。"
    ),
}

_DATA_DIR = Path(__file__).resolve().parent / "prompt_data"
_PLACEHOLDER = re.compile(r"\{([a-z_]+)\}")


def _check_name(name: str) -> None:
    if name not in PROMPTS:
        raise ValueError(f"未知提示词：{name}（可选 {'/'.join(PROMPTS)}）")


def override_path(workspace_root: str | Path, name: str) -> Path:
    _check_name(name)
    return Path(workspace_root) / ".gg-agent" / "prompts" / f"{name}.md"


def default_text(name: str) -> str:
    _check_name(name)
    try:
        text = (_DATA_DIR / f"{name}.md").read_text(encoding="utf-8").strip()
        if text:
            return text
    except OSError:
        pass
    return _FALLBACKS[name]


def load_prompt(name: str, workspace_root: str | Path | None = None) -> dict:
    """返回 {name, text, source: override|default, default_text, ...}。"""
    _check_name(name)
    default = default_text(name)
    if workspace_root is not None:
        try:
            text = override_path(workspace_root, name).read_text(encoding="utf-8").strip()
        except OSError:
            text = ""
        if text:
            return {
                "name": name,
                "text": text,
                "source": "override",
                "default_text": default,
                **PROMPTS[name],
            }
    return {
        "name": name,
        "text": default,
        "source": "default",
        "default_text": default,
        **PROMPTS[name],
    }


def list_prompts(workspace_root: str | Path | None = None) -> list[dict]:
    return [load_prompt(name, workspace_root) for name in PROMPTS]


def save_prompt(workspace_root: str | Path, name: str, text: str) -> dict:
    """保存用户覆盖；空文本 = 删除覆盖回退默认。"""
    _check_name(name)
    path = override_path(workspace_root, name)
    if not (text or "").strip():
        if path.exists():
            # 红线：不真删，覆盖文件移入隔离区可复原
            from gg_agent.core.safety import recycle

            recycle(path, Path(workspace_root) / ".quarantine")
        return load_prompt(name, workspace_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text.strip() + "\n", encoding="utf-8")
    return load_prompt(name, workspace_root)


def render(name: str, workspace_root: str | Path | None = None, **values) -> str:
    """加载并替换已知占位符；未知占位符原样保留，不抛错。"""
    text = load_prompt(name, workspace_root)["text"]

    def sub(match: re.Match) -> str:
        key = match.group(1)
        return str(values[key]) if key in values else match.group(0)

    return _PLACEHOLDER.sub(sub, text)
