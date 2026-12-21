"""路线C：游戏内实时翻译（Day 12）。

引擎自动检测（文件特征 → 引擎类型）→ LunaTranslator 配置模板 →
Ollama 本地翻译后端 → 一键启动（拉起游戏 + Luna 外部进程）。
"""

from __future__ import annotations

import json
import subprocess
import urllib.request
from pathlib import Path

# 引擎特征：文件名片段 → 引擎类型（顺序即优先级）
ENGINE_MARKERS = [
    ("unityplayer.dll", "unity"),
    (".rpa", "renpy"),
    ("game.rgss3a", "rpgmaker"),
    ("data.xp3", "kirikiri"),
    ("krkr.exe", "kirikiri"),
    ("game.exe", "rpgmaker"),  # 兜底：RPG Maker 默认主程序名
]


def detect_engine(game_dir: str | Path) -> str:
    """扫描游戏目录文件特征判断引擎类型；认不出返回 unknown。"""
    root = Path(game_dir)
    names = {f.name.lower() for f in root.rglob("*") if f.is_file()}
    if "unityplayer.dll" in names:
        return "unity"
    if any(n.endswith(".rpa") for n in names):
        return "renpy"
    if any(n in names for n in ("game.rgss3a", "rgss3a", "rgss2a", "rgssa")):
        return "rpgmaker"
    if "krkr.exe" in names or "data.xp3" in names:
        return "kirikiri"
    if (root / "Game.exe").exists() or "game.exe" in names:
        return "rpgmaker"
    return "unknown"


# LunaTranslator 对不同引擎的 HOOK 策略模板（嵌入引擎码/特殊码）
LUNA_HOOK_TEMPLATE = {
    "unity": {"mode": "embed", "special_code": "LUNA-UNITY-IL2CPP"},
    "rpgmaker": {"mode": "hook", "special_code": "LUNA-RPGMAKER"},
    "kirikiri": {"mode": "hook", "special_code": "LUNA-KRKR"},
    "renpy": {"mode": "hook", "special_code": "LUNA-RENPY"},
    "unknown": {"mode": "hook", "special_code": "LUNA-AUTO"},
}


def build_luna_config(engine: str, *, ollama_model: str = "qwen2.5:7b",
                      ollama_host: str = "http://127.0.0.1:11434") -> dict:
    """生成 LunaTranslator 配置模板：HOOK 策略 + Ollama 翻译后端。"""
    hook = LUNA_HOOK_TEMPLATE.get(engine, LUNA_HOOK_TEMPLATE["unknown"])
    return {
        "engine": engine,
        "hook": hook,
        "translate": {
            "backend": "ollama",
            "host": ollama_host,
            "model": ollama_model,
            "source_lang": "ja",
            "target_lang": "zh",
        },
        "launch": {"start_game": True, "attach_first": True},
    }


def ollama_translate(
    text: str,
    *,
    model: str = "qwen2.5:7b",
    host: str = "http://127.0.0.1:11434",
    timeout: float = 120,
) -> str:
    """Ollama /api/generate 同步调用（本地后端，红线：文本不出本机）。"""
    req = urllib.request.Request(
        f"{host.rstrip('/')}/api/generate",
        data=json.dumps(
            {
                "model": model,
                "prompt": f"把下面的日文翻译成中文，只输出译文：\n{text}",
                "stream": False,
            }
        ).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        out = json.load(r)
    return out.get("response", "").strip()


def launch_oneclick(
    game_exe: str | Path,
    luna_exe: str | Path,
    *,
    config_dir: str | Path,
    engine: str | None = None,
    spawner=subprocess.Popen,
) -> tuple[subprocess.Popen, subprocess.Popen]:
    """一键启动：先拉起游戏，再拉起 LunaTranslator（外部进程，分离进程组）。"""
    engine = engine or detect_engine(Path(game_exe).parent)
    cfg = build_luna_config(engine)
    (Path(config_dir) / "luna_ggagent.json").write_text(
        json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    game = spawner([str(game_exe)], cwd=str(Path(game_exe).parent))
    luna = spawner([str(luna_exe), str(Path(config_dir) / "luna_ggagent.json")])
    return game, luna
