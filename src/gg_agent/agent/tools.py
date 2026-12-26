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
import uuid
from dataclasses import asdict
from pathlib import Path

from gg_agent.core import agent_plans, db
from gg_agent.core.safety import recycle
from gg_agent.m1_downloader.fallback import download_with_fallbacks
from gg_agent.m2_extractor.nested import extract_nested
from gg_agent.m5_library.library import SAVE_DIR_NAMES


class ConfirmationRequired(RuntimeError):
    """需要用户确认；hint 是给 MCP 层的人话下一步（缺省用 cleanup 话术）。"""

    def __init__(self, message: str, hint: str | None = None):
        super().__init__(message)
        self.hint = hint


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


_vndb_client = None


def search_vndb(title: str, timeout: float = 15) -> list[dict]:
    """VNDB 查询走 m3 的 KanaClient（限流自律+缓存，issue #38）。

    旧薄客户端无缓存无自律、调用方也没人负责缓存，容易撞 200/5min。
    进程内共享一个客户端，缓存与限流窗口跨调用生效；失败抛 VndbError
    （RuntimeError 子类），调用方按降级处理。
    """
    global _vndb_client
    if _vndb_client is None:
        from gg_agent.m3_translator.vndb import KanaClient

        _vndb_client = KanaClient(timeout=timeout)
    return _vndb_client.search_vn(title, results=5).results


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
            # #179 两段式：plan 只出卡不落盘；execute 要用户在界面确认后
            # 签发的一次性确认码，参数取自服务端存档，Agent 改不了
            "download_plan": (self.download_plan, False),
            "extract_plan": (self.extract_plan, False),
            "deploy_plan": (self.deploy_plan, False),
            "download_execute": (self.download_execute, True),
            "extract_execute": (self.extract_execute, True),
            "deploy_execute": (self.deploy_execute, True),
            "cleanup_plan": (self.cleanup_plan, False),
            "cleanup_execute": (self.cleanup_execute, True),
            # #101 扩充：只读为主，备份是新增文件不删东西，均非破坏性；
            # 恢复/清理执行仍走计划+确认 token，不在这里开后门。
            "library_games": (self.library_games, False),
            "quarantine_list": (self.quarantine_list, False),
            "save_locations": (self.save_locations, False),
            "save_backup": (self.save_backup, False),
            "locale_tools": (self.locale_tools, False),
            "translate_status": (self.translate_status, False),
            # Ren'Py 静态翻译：预览只读，安装只新建 tl/gga_<target>/ 不覆盖
            "localize_preview": (self.localize_preview, False),
            "localize_apply": (self.localize_apply, False),
            # Unity Localization 字符串表：预览只读，写回改该语言表的 m_Localized
            "unity_localize_preview": (self.unity_localize_preview, False),
            "unity_localize_apply": (self.unity_localize_apply, False),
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

    # -- #179 MCP 计划卡：download/extract/deploy 两段式 -----------------
    # plan 只出卡零落盘；execute 的参数取自服务端存档（Agent 改不了），
    # 确认码由用户在界面确认后签发、一次性。异常统一转 ConfirmationRequired，
    # MCP 层已有它的人话通道，且任何门不过都不会写一个字节。

    _PAN_HINTS = (
        "pan.baidu.com",
        "pan.quark.cn",
        "115.com",
        "115cdn.com",
        "alipan.com",
        "aliyundrive.com",
        "cloud.189.cn",
        "caiyun.139.com",
        "drive.uc.cn",
        "mypikpak.com",
        "mega.nz",
        "t.me",
        "telegram",
    )

    def _plan_id(self, kind: str, params: dict) -> str:
        payload = json.dumps({"kind": kind, "params": params}, sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(payload.encode()).hexdigest()[:16]

    def _mcp_gate(self, plan_id: str, code: str) -> dict:
        hint = (
            "先调对应的 *_plan 出计划卡，用户在 GG-Agent 界面确认后把一次性确认码发给你，再重试。"
        )
        try:
            return agent_plans.consume_gate(self.ws.root, plan_id, code)
        except agent_plans.PlanAlreadyExecuted as e:
            raise ConfirmationRequired(str(e), hint=hint) from e
        except agent_plans.TokenInvalid as e:
            raise ConfirmationRequired(str(e), hint=hint) from e
        except agent_plans.PlanNotFound as e:
            raise ConfirmationRequired(str(e), hint=hint) from e

    @staticmethod
    def _first_url(text: str) -> str | None:
        m = re.search(r"https?://[^\s\"'<>）】]+", text)
        return m.group(0) if m else None

    def _source_type(self, text: str) -> str:
        lowered = text.lower()
        if lowered.startswith("magnet:") or "magnet:?" in lowered:
            return "磁力链接"
        url = self._first_url(text) or ""
        if any(host in url for host in self._PAN_HINTS):
            return "网盘分享"
        if url:
            return "直链"
        return "分享文案"

    @staticmethod
    def _download_filename(text: str) -> str:
        url = re.search(r"https?://[^\s\"'<>）】]+", text or "")
        if url:
            from urllib.parse import unquote

            tail = unquote(url.group(0).split("?", 1)[0].rstrip("/").rsplit("/", 1)[-1])
            tail = re.sub(r'[\\/:*?"<>|]', "_", tail).strip(". ") or "download.bin"
            return tail[:120]
        return "download.bin"

    def download_plan(self, text: str) -> dict:
        text = (text or "").strip()
        if not text:
            raise ConfirmationRequired("分享文案或直链是空的，出不了计划卡")
        name = self._download_filename(text)
        dest = self.ws.root / "downloads" / name
        warnings = []
        part = dest.with_suffix(dest.suffix + ".part")
        if part.exists():
            warnings.append(f"已有未完成的续传文件 {part.name}，执行会从断点续传")
        elif dest.exists():
            warnings.append("downloads 里已有同名文件，执行结果以下载引擎为准")
        plan_id = self._plan_id("download", {"text": text})
        card = agent_plans.save_plan(
            self.ws.root,
            plan_id=plan_id,
            kind="download",
            params={"text": text},
            card={
                "summary": f"从{self._source_type(text)}下载到 downloads/{name}",
                "fields": [
                    {"label": "来源类型", "value": self._source_type(text)},
                    {"label": "保存位置", "value": str(dest)},
                    {"label": "预计大小", "value": "大小未知（以实际下载为准）"},
                ],
                "warnings": warnings,
            },
        )
        return card

    def extract_plan(self, archive: str, password: str | None = None) -> dict:
        path = Path(archive)
        if not path.is_absolute():
            path = self.ws.root / archive
        path = path.resolve()
        if not path.is_file() or not path.is_relative_to(self.ws.root.resolve()):
            raise ConfirmationRequired("压缩包不在工作区内或不存在，出不了计划卡")
        dest = self.ws.root / "extracted" / path.stem
        scheduler = self.scheduler
        if scheduler is None:
            from gg_agent.m2_extractor.scheduler import Scheduler

            scheduler = Scheduler()
        plan = scheduler.inspect(path, password)  # 不传 dest：探测阶段零落盘
        warnings = []
        if plan.get("needs_password"):
            warnings.append("这个包需要密码；密码只留在服务端，卡面与返回都不显示")
        volumes = plan.get("volumes")
        if isinstance(volumes, dict) and volumes.get("missing"):
            warnings.append(f"还缺分卷 {len(volumes['missing'])} 个，执行可能失败")
        if dest.exists() and any(dest.iterdir()):
            warnings.append("目标目录已有内容，解压会跳过同名文件")
        plan_id = self._plan_id("extract", {"archive": str(path), "password": password or None})
        entries = plan.get("entries")
        count = len(entries) if isinstance(entries, list) else None
        card = agent_plans.save_plan(
            self.ws.root,
            plan_id=plan_id,
            kind="extract",
            params={"archive": str(path), "password": password or None},
            card={
                "summary": f"解压 {path.name} 到 extracted/{path.stem}",
                "needs_password": bool(plan.get("needs_password")),
                "fields": [
                    {"label": "压缩包", "value": str(path)},
                    {"label": "解压到", "value": str(dest)},
                    {
                        "label": "条目数",
                        "value": f"{count} 个条目" if count is not None else "待执行时确认",
                    },
                    {
                        "label": "需要密码",
                        "value": "需要" if plan.get("needs_password") else "不需要",
                    },
                ],
                "warnings": warnings,
            },
        )
        return card

    def deploy_plan(self, extracted: str, game_name: str) -> dict:
        src, dest = Path(extracted), self.ws.root / "games" / game_name
        if (
            game_name in ("", ".", "..")
            or "/" in game_name
            or "\\" in game_name
            or ":" in game_name
        ):
            raise ConfirmationRequired("游戏名含路径分隔符，拒绝（路径穿越）")
        if not src.is_dir():
            raise ConfirmationRequired(f"解压产物不存在: {src}")
        size = sum(p.stat().st_size for p in src.rglob("*") if p.is_file())
        count = sum(1 for p in src.rglob("*") if p.is_file())
        warnings = []
        if dest.exists():
            warnings.append(
                f"游戏区已有同名目录 games/{game_name}，执行会被拒绝（不覆盖已有游戏与存档）"
            )
        else:
            warnings.append("不会覆盖已有游戏：重名时执行会被拒绝")
        plan_id = self._plan_id("deploy", {"extracted": str(src), "game_name": game_name})
        card = agent_plans.save_plan(
            self.ws.root,
            plan_id=plan_id,
            kind="deploy",
            params={"extracted": str(src), "game_name": game_name},
            card={
                "summary": f"把 {src.name} 入库为 games/{game_name}",
                "fields": [
                    {"label": "游戏名", "value": game_name},
                    {"label": "来源目录", "value": str(src)},
                    {"label": "入库位置", "value": str(dest)},
                    {"label": "体积与条目", "value": f"{size / 1e6:.1f} MB · {count} 个文件"},
                ],
                "warnings": warnings,
            },
        )
        return card

    def download_execute(self, plan_id: str, confirmation_code: str = "") -> dict:
        params = self._mcp_gate(plan_id, confirmation_code)
        result = self.download(params["text"])
        agent_plans.mark_executed(self.ws.root, plan_id)
        return result

    def extract_execute(self, plan_id: str, confirmation_code: str = "") -> dict:
        params = self._mcp_gate(plan_id, confirmation_code)
        result = self.extract(params["archive"], password=params.get("password"))
        agent_plans.mark_executed(self.ws.root, plan_id)
        return result

    def deploy_execute(self, plan_id: str, confirmation_code: str = "") -> dict:
        params = self._mcp_gate(plan_id, confirmation_code)
        result = self.deploy(params["extracted"], params["game_name"])
        agent_plans.mark_executed(self.ws.root, plan_id)
        return result

    def cancel_mcp_plan(self, plan_id: str) -> dict:
        ok = agent_plans.cancel(self.ws.root, plan_id)
        return {"plan_id": plan_id, "cancelled": bool(ok)}

    def mcp_pending_plans(self) -> list[dict]:
        return agent_plans.list_pending(self.ws.root)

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
        """只应由本地界面/CLI 调用（用户在场）。

        码同时落盘到 .gg-agent/cleanup-codes/<plan_id>/：MCP 是独立
        stdio 进程，只靠内存字典对不上号（界面签发、MCP 执行是两个进程）。
        """
        token = secrets.token_hex(16)
        self._tokens[token] = plan_id
        codes = self.ws.root / ".gg-agent" / "cleanup-codes" / plan_id
        codes.mkdir(parents=True, exist_ok=True)
        (codes / f"{token}.code").write_text("", encoding="utf-8")
        return token

    def _cleanup_code_ok(self, plan_id: str, confirmation_token: str) -> bool:
        """盘上确认码：存在且未烧毁即有效，读后即焚（写空标记，一次性）。"""
        if not confirmation_token or not plan_id:
            return False
        p = (
            self.ws.root
            / ".gg-agent"
            / "cleanup-codes"
            / str(plan_id)
            / f"{confirmation_token}.code"
        )
        if not p.is_file():
            return False
        # 红线：不直接删文件；读后即焚 = 写空。已烧毁的（空文件）不算有效码。
        if p.read_text(encoding="utf-8") == "":
            return False
        p.write_text("", encoding="utf-8")
        return True
        return False

    def cleanup_execute(self, plan: dict, confirmation_token: str = "") -> dict:
        # 重新算计划哈希：只比 plan_id 的话，外部 agent 改 items 保留 id 就能删别的（实测漏洞）
        actual = hashlib.sha256(
            json.dumps(plan.get("items", []), sort_keys=True).encode()
        ).hexdigest()[:16]
        if actual != plan.get("plan_id"):
            raise ConfirmationRequired("清理计划被篡改（哈希不符），拒绝执行")
        plan_id = str(plan.get("plan_id"))
        # 内存命中与盘上标记是同一枚码的两份存在：命中一份就烧掉另一份，
        # 否则重放会从另一条路径再过一次门（test_hardening 一质性）。
        memory_hit = self._tokens.pop(confirmation_token, None) == plan_id
        if memory_hit:
            self._cleanup_code_ok(plan_id, confirmation_token)
        if not memory_hit and not self._cleanup_code_ok(plan_id, confirmation_token):
            raise ConfirmationRequired("清理需要界面/CLI 生成的一次性确认 token")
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

    # -- #101 扩充工具 -----------------------------------------------------
    def library_games(self) -> dict:
        with db.connect(self.ws.db_path) as conn:
            rows = conn.execute(
                "SELECT name,path,size_mb,save_path,version FROM installed_games ORDER BY name"
            ).fetchall()
        return {
            "games": [
                {
                    "name": r["name"],
                    "path": r["path"],
                    "size_mb": r["size_mb"],
                    "save_path": r["save_path"],
                    "version": r["version"],
                    "exists": Path(r["path"]).is_dir(),
                }
                for r in rows
            ]
        }

    def quarantine_list(self) -> dict:
        from gg_agent.core import safety

        roots = [(self.ws.root / ".quarantine", ".quarantine")]
        scan = safety.scan_quarantine(roots)
        return {
            "entries": [
                {
                    "path": str(e.path),
                    "size": e.size,
                    "expired": e.expired,
                }
                for e in scan.entries
            ],
            "total_bytes": sum(e.size + e.meta_size for e in scan.entries),
            "retain_days": safety.QUARANTINE_RETAIN_DAYS,
            "warnings": scan.warnings,
        }

    def save_locations(self, game_name: str) -> dict:
        from gg_agent.m5_library.save_backup import discover_save_locations, location_stats

        game_dir = self.ws.root / "games" / game_name
        locations = discover_save_locations(game_dir, game_name)
        return {
            "game": game_name,
            "locations": [
                {
                    "path": str(loc.path),
                    "kind": loc.kind,
                    "source": loc.source,
                    **location_stats(loc.path),
                }
                for loc in locations
            ],
        }

    def save_backup(self, game_name: str, label: str | None = None) -> dict:
        from gg_agent.m5_library.save_backup import (
            create_backup_archive,
            discover_save_locations,
        )

        game_dir = self.ws.root / "games" / game_name
        locations = discover_save_locations(game_dir, game_name)
        if not locations:
            raise ValueError(f"没找到 {game_name} 的存档位置，先确认游戏已部署")
        dest_dir = self.ws.root / "backups"
        dest_dir.mkdir(parents=True, exist_ok=True)
        result = create_backup_archive(
            game_name=game_name,
            version=None,
            locations=locations,
            dest_dir=dest_dir,
            label=label,
        )
        return result if isinstance(result, dict) else {"archive": str(result)}

    def locale_tools(self) -> dict:
        from gg_agent.m5_library.locale_launch import detect_locale_tools

        return detect_locale_tools()

    def translate_status(self) -> dict:
        from gg_agent.m3_translator.luna_ws import LunaWsConsumer

        consumer = LunaWsConsumer()
        return {
            "luna_ws": consumer.status(),
            "detail": "内置翻译层见 #93/#95；此处只报 Luna 原文通道状态",
        }

    def _localize_project(self, project: str) -> Path:
        """翻译项目必须是工作区内的目录（含 game/ 的 Ren'Py 项目）。"""
        root = self.ws.root.resolve()
        raw = Path(project)
        path = (raw if raw.is_absolute() else root / raw).resolve()
        if not path.is_relative_to(root):
            raise ValueError("项目路径必须位于工作区内")
        if not path.is_dir():
            raise FileNotFoundError(f"游戏目录不存在：{project}")
        return path

    def localize_preview(self, project: str, template: str) -> dict:
        """读 Ren'Py 已生成的空模板，返回待译条目（只读）。"""
        from gg_agent.m3_translator.renpy_patch import load_template

        plan = load_template(self._localize_project(project), template)
        return {
            "project": str(plan.game),
            "template": template,
            "units": [asdict(unit) for unit in plan.units],
        }

    def localize_apply(
        self, project: str, template: str, target: str, translations: dict[str, str]
    ) -> dict:
        """用模型译文安装独立语言补丁：只新建 game/tl/gga_<target>/，不改原脚本、不覆盖。"""
        from gg_agent.m3_translator.renpy_patch import (
            LocalizationError,
            install,
            load_template,
            patch_destination,
        )

        plan = load_template(self._localize_project(project), template)
        patch_destination(plan, target)
        if not isinstance(translations, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in translations.items()
        ):
            raise ValueError("translations 必须是 id 到译文的字符串对象")
        ids = {unit.id for unit in plan.units}
        missing = sorted(ids - translations.keys())
        extra = sorted(translations.keys() - ids)
        if missing or extra:
            raise ValueError(
                f"译文条目与模板不一致：缺少 {len(missing)} 条（如 {missing[:2]}），"
                f"多余 {len(extra)} 条（如 {extra[:2]}）"
            )
        try:
            patch = install(plan, target, translations)
        except LocalizationError as exc:
            raise ValueError(str(exc)) from exc
        return {"language": f"gga_{target}", "patch": str(patch), "units": len(plan.units)}

    def unity_localize_preview(
        self, project: str, locale: str, table: str | None = None, offset: int = 0, limit: int = 80
    ) -> dict:
        """读 Unity Localization 字符串表：不给 table 只列表，给了返回一段待译条目（只读）。"""
        from gg_agent.m3_translator.unity_localization import preview

        return preview(self._localize_project(project), locale, table, offset, limit)

    def unity_localize_apply(
        self, project: str, locale: str, table: str, translations: dict[str, str]
    ) -> dict:
        """按 id 把译文写回 Unity Localization 字符串表的 m_Localized，保存后重载校验。"""
        from gg_agent.m3_translator.unity_localization import apply

        return apply(self._localize_project(project), locale, table, translations)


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
