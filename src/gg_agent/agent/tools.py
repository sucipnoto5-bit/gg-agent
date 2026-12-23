"""工具注册表 + 确认门（D8）。确定性流水线，不自研 LLM loop。

破坏性工具必须带确认 token；token 只能由 CLI 本地生成（confirm 命令），
一次性、绑定计划哈希，外部 agent 拿不到就执行不了。
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import time
import urllib.request
import uuid
from pathlib import Path

from gg_agent.core import db
from gg_agent.core.safety import recycle
from gg_agent.m1_downloader.fallback import download_with_fallbacks
from gg_agent.m2_extractor.nested import extract_nested
from gg_agent.m5_library.library import SAVE_DIR_NAMES


class ConfirmationRequired(RuntimeError):
    pass


# 源包（原始压缩包/分卷）后缀口径与 m1 fallback 的可解压判定对齐。
# 清理安全默认：源包不进默认清理计划——它是重装/补文件的唯一来源，
# 删错代价远高于中间文件；只有用户显式勾选（paths 给出）才计划。
_SOURCE_ARCHIVE_SUFFIXES = (
    ".zip",
    ".7z",
    ".rar",
    ".iso",
    ".tar",
    ".tgz",
    ".tar.gz",
    ".gz",
    ".bz2",
    ".xz",
    ".zst",
    ".cab",
    ".apk",
    ".xp3",
)
_VOLUME_SUFFIX = re.compile(r"\.(?:\d{3}|r\d{2}|z\d{2})$")


def is_source_archive(path: str | Path) -> bool:
    name = Path(path).name.lower()
    return name.endswith(_SOURCE_ARCHIVE_SUFFIXES) or bool(_VOLUME_SUFFIX.search(name))


class Workspace:
    """四区目录：下载/解压/游戏/备份 + 隔离区。"""

    def __init__(self, root: str | Path):
        self.root = Path(root)
        for name in ("downloads", "extracted", "games", "backups", ".quarantine"):
            (self.root / name).mkdir(parents=True, exist_ok=True)
        self.db_path = self.root / "gg_agent.db"

    def log(self, module, action, op, status, target=""):
        with db.connect(self.db_path) as conn:
            db.log_op(conn, module, action, target=str(target), status=status, operation_id=op)


def search_vndb(title: str, timeout: float = 15) -> list[dict]:
    """VNDB Kana 薄客户端（spike-3 已真测通）。限流 200/5min，调用方负责缓存。"""
    body = json.dumps(
        {
            "filters": ["search", "=", title],
            "fields": "id,title,alttitle,rating,released",
            "results": 5,
        }
    ).encode()
    req = urllib.request.Request(
        "https://api.vndb.org/kana/vn",
        data=body,
        headers={"Content-Type": "application/json", "User-Agent": "gg-agent/0.1"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r).get("results", [])


class ToolRegistry:
    def __init__(self, ws: Workspace, scheduler=None):
        self.ws = ws
        # 侧车注入它自己的 Scheduler：计划（inspect）和真解压必须用
        # 同一套后端，否则 status 报的后端和实际干活的能分叉（#57
        # 取消接线时发现）。不注入时 extract_nested 自建默认调度器。
        self.scheduler = scheduler
        self._tokens: dict[str, str] = {}
        self.tools = {
            "search_resources": (self.search, False),
            "download": (self.download, False),
            "extract": (self.extract, False),
            "deploy": (self.deploy, False),
            "cleanup_plan": (self.cleanup_plan, False),
            "cleanup_execute": (self.cleanup_execute, True),
        }

    def list_tools(self) -> list[dict]:
        return [{"name": n, "destructive": d} for n, (_, d) in self.tools.items()]

    def call(self, name: str, **kw):
        fn, destructive = self.tools[name]
        return fn(**kw)

    def search(self, title: str, offline_results: list | None = None) -> list[dict]:
        return offline_results if offline_results is not None else search_vndb(title)

    def download(self, text: str, op: str | None = None) -> dict:
        op = op or uuid.uuid4().hex[:12]
        self.ws.log("m1", "download", op, "started")
        r = download_with_fallbacks(text, self.ws.root / "downloads")
        self.ws.log("m1", "download", op, "success" if r["route"] != "none" else "failed")
        return {**r, "operation_id": op}

    def extract(
        self,
        archive: str,
        op: str | None = None,
        *,
        password: str | None = None,
        password_for=None,
        on_progress=None,
        recover: bool = False,
        should_cancel=None,
    ) -> dict:
        op = op or uuid.uuid4().hex[:12]
        dest = self.ws.root / "extracted" / Path(archive).stem
        self.ws.log("m2", "extract", op, "started", archive)
        # 密码只在内存里传给后端，绝不进 op_log（红线7）。
        # 嵌套包默认共用外层密码——资源站包通常如此；内层密码不同时
        # 密码库回调 password_for 可以逐包给，侧车目前传的就是它。
        if password_for is None and password:
            password_for = lambda _p: password  # noqa: E731
        r = extract_nested(
            archive,
            dest,
            scheduler=self.scheduler,
            password_for=password_for,
            on_progress=on_progress,
            recover=recover,
            should_cancel=should_cancel,
        )
        self.ws.log("m2", "extract", op, "success", dest)
        return {
            "files": [str(p) for p in r.files],
            "layers": r.layers,
            "reports": r.reports,
            "details": r.details,
            "dest": str(dest),
            "operation_id": op,
        }

    def deploy(self, extracted: str, game_name: str, op: str | None = None) -> dict:
        import shutil

        op = op or uuid.uuid4().hex[:12]
        if (
            game_name in ("", ".", "..")
            or "/" in game_name
            or "\\" in game_name
            or ":" in game_name
        ):
            raise ConfirmationRequired("游戏名含路径分隔符，拒绝（路径穿越）")
        src, dest = Path(extracted), self.ws.root / "games" / game_name
        if not src.is_dir():
            raise FileNotFoundError(f"解压产物不存在: {src}")
        if dest.exists():
            raise ConfirmationRequired("游戏区已有同名目录，覆盖需用户确认")
        shutil.copytree(src, dest)
        with db.connect(self.ws.db_path) as conn:
            size = sum(p.stat().st_size for p in dest.rglob("*") if p.is_file())
            conn.execute(
                "INSERT OR REPLACE INTO installed_games(name,path,size_mb) VALUES (?,?,?)",
                (game_name, str(dest), size / 1e6),
            )
            conn.commit()
        self.ws.log("m5", "deploy", op, "success", dest)
        return {"path": str(dest), "operation_id": op}

    def cleanup_plan(self, paths: list[str] | None = None) -> dict:
        """清理计划。paths 为空 = 下载/解压区中间文件（源包除外，见下）；
        给了就只计划勾选的那些，勾选了源包就含源包。

        安全默认：源包（压缩包/分卷）不进默认计划，只在
        excluded_source_archives 里回报，让用户看得见「留下了什么」；
        想清源包必须显式勾选。勾选路径仍要落在下载/解压区内（调用方
        已做四区限定，这里再核一遍，执行时 cleanup_execute 还会第三次
        核——删除面不靠单层把关）。
        """
        items = []
        excluded: list[dict] = []
        if paths:
            for raw in paths:
                p = Path(raw)
                if not p.is_file() or not p.is_relative_to(self.ws.root):
                    continue
                rel = p.relative_to(self.ws.root)
                zone = rel.parts[0]
                if (
                    zone in ("downloads", "extracted")
                    and not any(part.startswith(".") for part in rel.parts[1:])
                    and not any(part.lower() in SAVE_DIR_NAMES for part in rel.parts[1:-1])
                ):
                    items.append({"path": str(p), "size": p.stat().st_size, "zone": zone})
        else:
            for zone in ("downloads", "extracted"):
                for p in (self.ws.root / zone).rglob("*"):
                    rel_parts = p.relative_to(self.ws.root / zone).parts
                    if (
                        p.is_file()
                        and not any(part.startswith(".") for part in rel_parts)
                        and not any(part.lower() in SAVE_DIR_NAMES for part in rel_parts[:-1])
                    ):
                        entry = {"path": str(p), "size": p.stat().st_size, "zone": zone}
                        if is_source_archive(p):
                            excluded.append(entry)
                        else:
                            items.append(entry)
        items.sort(key=lambda i: i["path"])  # 计划哈希不能跟文件系统遍历顺序走
        excluded.sort(key=lambda i: i["path"])
        plan = {"items": items, "excluded_source_archives": excluded, "created": time.time()}
        plan["plan_id"] = hashlib.sha256(json.dumps(items, sort_keys=True).encode()).hexdigest()[
            :16
        ]
        return plan

    def issue_confirmation(self, plan_id: str) -> str:
        """只应由本地 CLI 调用（用户在场）。"""
        token = secrets.token_hex(16)
        self._tokens[token] = plan_id
        return token

    def cleanup_execute(self, plan: dict, confirmation_token: str = "") -> dict:
        # 重新算计划哈希：只比 plan_id 的话，外部 agent 改 items 保留 id 就能删别的（实测漏洞）
        actual = hashlib.sha256(
            json.dumps(plan.get("items", []), sort_keys=True).encode()
        ).hexdigest()[:16]
        if actual != plan.get("plan_id"):
            raise ConfirmationRequired("清理计划被篡改（哈希不符），拒绝执行")
        if self._tokens.pop(confirmation_token, None) != plan.get("plan_id"):
            raise ConfirmationRequired("清理需要 CLI 生成的一次性确认 token")
        moved = []
        for item in plan["items"]:
            p = Path(item["path"])
            # 只碰下载/解压区，游戏区和存档不在清理面内
            if (
                p.exists()
                and p.is_relative_to(self.ws.root)
                and p.relative_to(self.ws.root).parts[0] in ("downloads", "extracted")
                and not any(part.startswith(".") for part in p.relative_to(self.ws.root).parts[1:])
            ):
                moved.append(str(recycle(p, self.ws.root / ".quarantine").location))
        return {"quarantined": moved}


def run_pipeline(ws: Workspace, source: str, game_name: str) -> dict:
    """确定性全链路：下载（或本地包）→ 解压 → 部署，op_log 串联。"""
    reg = ToolRegistry(ws)
    op = uuid.uuid4().hex[:12]
    if Path(source).exists():
        archive = source
    else:
        r = reg.download(source, op)
        if "path" not in r:
            return {"ok": False, "stage": "download", **r}
        archive = r["path"]
    ex = reg.extract(archive, op)
    dep = reg.deploy(ex["dest"], game_name, op)
    return {"ok": True, "operation_id": op, "extract": ex, "deploy": dep}
