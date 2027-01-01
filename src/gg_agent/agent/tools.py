"""工具注册表 + 确认门（D8 / #179）。确定性流水线，不自研 LLM loop。

写工作区的工具（download/extract/deploy/localize_apply/
unity_localize_apply/cleanup_execute）必须先出计划卡、再带确认 token
执行：token 只能由本地确认面生成（GUI/API confirm 或本地 CLI），
一次性、绑定计划哈希，且 token 不出现在 plan 本身里——外部 agent
只能出计划，拿不到 token 就执行不了。用户在 GUI 里亲自点的下载/
解压/部署是用户本人确认，走 *_local 实现，不经此门。
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import secrets
import threading
import time
import uuid
from dataclasses import asdict
from pathlib import Path

from gg_agent.core import agent_plans, db
from gg_agent.core.safety import recycle
from gg_agent.m1_downloader.fallback import download_with_fallbacks
from gg_agent.m2_extractor.nested import extract_nested
from gg_agent.m5_library.library import SAVE_DIR_NAMES

# 计划卡有效期（秒）：过期自动清理，与 server.py 的确认门同口径。
PLAN_TTL_SECONDS = 1800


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
_DRIVE_PATH = re.compile(r"^[A-Za-z]:")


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


class _PipelineCache:
    """translate_cache 表的 dict-like 包装，整包流水线的批量译文缓存
    （与侧车 _translate_service 同表同口径，进程重启后缓存仍在）。"""

    def __init__(self, db_path):
        self.db_path = db_path

    def get(self, key):
        with db.connect(self.db_path) as conn:
            row = conn.execute(
                "SELECT tgt_text FROM translate_cache WHERE cache_key=?", (key,)
            ).fetchone()
        return row["tgt_text"] if row else None

    def __setitem__(self, key, value):
        with db.connect(self.db_path) as conn:
            conn.execute(
                "INSERT INTO translate_cache(cache_key,source_lang,target_lang,"
                "backend,src_text,tgt_text) VALUES(?,'','','','',?) "
                "ON CONFLICT(cache_key) DO UPDATE SET tgt_text=excluded.tgt_text",
                (key, value),
            )
            conn.commit()


class ToolRegistry:
    def __init__(self, ws: Workspace, scheduler=None, pipeline_translator=None):
        self.ws = ws
        # 侧车注入它自己的 Scheduler：计划（inspect）和真解压必须用
        # 同一套后端，否则 status 报的后端和实际干活的能分叉（#57
        # 取消接线时发现）。不注入时 extract_nested 自建默认调度器。
        self.scheduler = scheduler
        # 整包翻译后端工厂（(target, backend) → batch_fn），与侧车
        # pipeline_translator 注入点同款：测试注假后端，不注入时工具
        # 层用工作区库里的后端配置自建降级链（见 _pipeline_translator）。
        self.pipeline_translator = pipeline_translator
        # 整包流水线的后台运行位（同侧车 pipeline 端点：一条在跑就拒绝
        # 再起；进度逐批落工作区库，对话里轮询 translate_pipeline_status）。
        self._pipeline = None
        self._pipeline_thread: threading.Thread | None = None
        self._pipeline_lock = threading.Lock()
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
            # #198 Skill 四件套：随包技能发现与全文读取（只读）。
            "list_skills": (self.list_skills, False),
            "read_skill": (self.read_skill, False),
            "resource_catalog": (self.resource_catalog, False),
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
            "localize_apply": (self.localize_apply, True),
            # Unity Localization 字符串表：预览只读，写回改该语言表的 m_Localized
            "unity_localize_preview": (self.unity_localize_preview, False),
            "unity_localize_apply": (self.unity_localize_apply, True),
            # Ren'Py 整包翻译流水线：预览/状态只读；启动/取消/回滚是长任务
            # 写操作，走计划卡+一次性确认 token（同 localize_apply 的门）。
            "translate_pipeline_preview": (self.translate_pipeline_preview, False),
            "translate_pipeline_start": (self.translate_pipeline_start, True),
            "translate_pipeline_status": (self.translate_pipeline_status, False),
            "translate_pipeline_cancel": (self.translate_pipeline_cancel, True),
            "translate_pipeline_rollback": (self.translate_pipeline_rollback, True),
        }

    def list_tools(self) -> list[dict]:
        return [{"name": n, "destructive": d} for n, (_, d) in self.tools.items()]

    def call(self, name: str, **kw):
        fn, destructive = self.tools[name]
        return fn(**kw)

    # -- #179 确认门：计划卡 + 一次性 token -------------------------------
    # 每种写操作计划里绑定的参数（执行时必须与计划逐字一致）。
    _GATED_PARAMS = {
        "download": ("text",),
        "extract": ("archive",),
        "deploy": ("extracted", "game_name"),
        "localize_apply": ("project", "template", "target", "translations"),
        "unity_localize_apply": ("project", "locale", "table", "translations"),
        # 整包翻译：start 绑定四参数；cancel/rollback 绑定 run_id（空串
        # 表示「当前在跑的那条」，执行前会先解析成具体 id 再对计划哈希）
        "translate_pipeline_start": ("game", "template", "target", "backend"),
        "translate_pipeline_cancel": ("run_id",),
        "translate_pipeline_rollback": ("run_id",),
        # fs_write 计划只绑路径+内容哈希，内容本身不进计划卡
        "fs_write": ("path", "content_sha256"),
    }

    @staticmethod
    def _plan_id(action: str, params: dict) -> str:
        raw = json.dumps({"action": action, "params": params}, sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(raw.encode()).hexdigest()[:16]

    def _plan_summary(self, action: str, params: dict) -> str:
        root = self.ws.root
        if action == "download":
            text = str(params["text"])
            shown = text if len(text) <= 120 else text[:120] + "…"
            return f"下载到 {root / 'downloads'}：{shown}"
        if action == "extract":
            dest = root / "extracted" / Path(str(params["archive"])).stem
            return f"解压 {params['archive']} 到 {dest}（不删源包）"
        if action == "deploy":
            dest = root / "games" / str(params["game_name"])
            return f"把 {params['extracted']} 入库为 {dest}（重名拒绝、不覆盖）"
        if action == "localize_apply":
            return (
                f"为 {params['project']} 安装语言补丁 game/tl/gga_{params['target']}/"
                f"（模板 {params['template']}，{len(params['translations'])} 条译文，不改原脚本）"
            )
        if action == "unity_localize_apply":
            return (
                f"把 {len(params['translations'])} 条译文写回 {params['project']} 的 "
                f"Unity 字符串表 {params['table']}（{params['locale']}）"
            )
        if action == "translate_pipeline_start":
            backend = str(params.get("backend") or "")
            return (
                f"对 {params['game']} 后台跑整包翻译：模板 {params['template']} → "
                f"补丁目录 game/tl/gga_{params['target']}/（翻译后端 "
                f"{backend or '未指定'}）；只新增补丁目录，不改原脚本，"
                "完成后启动游戏即中文"
            )
        if action == "translate_pipeline_cancel":
            rid = str(params.get("run_id") or "")
            return (
                f"取消整包翻译流水线 {rid or '（当前在跑的那条）'}："
                "翻好的条目已落库，重新开始会自动续翻"
            )
        if action == "translate_pipeline_rollback":
            rid = str(params.get("run_id") or "")
            return (
                f"回滚整包翻译补丁目录（流水线 {rid or '最新一条'}）："
                "整体移进工作区备份区（rename 移动，不真删），游戏回到打补丁前的状态"
            )
        if action == "fs_write":
            return (
                f"写工作区文件 {params['path']}（内容哈希 {str(params['content_sha256'])[:12]}…）"
            )
        return action

    def action_plan(self, action: str, params: dict | None = None, **kw) -> dict:
        """出计划卡（只读，不执行、不含 token）。params 可平铺传。"""
        merged = {**(params or {}), **kw}
        fields = self._GATED_PARAMS.get(action)
        if fields is None:
            raise ValueError(f"action 必须是 {'/'.join(self._GATED_PARAMS)} 之一，收到 {action!r}")
        missing = [f for f in fields if f not in merged]
        if missing:
            raise ValueError(f"{action} 计划缺少参数：{', '.join(missing)}")
        bound = {f: merged[f] for f in fields}
        return {
            "action": action,
            "params": bound,
            "summary": self._plan_summary(action, bound),
            "created": time.time(),
            "plan_id": self._plan_id(action, bound),
        }

    def _verify_gate(self, action: str, params: dict, plan, confirmation_token: str) -> None:
        if not isinstance(plan, dict) or plan.get("action") != action:
            raise ConfirmationRequired(
                f"{action} 必须先调 action_plan 出计划卡，经用户确认拿到 token 后再执行"
            )
        if plan.get("params") != params or plan.get("plan_id") != self._plan_id(action, params):
            raise ConfirmationRequired("计划与执行参数不一致（哈希不符），拒绝执行")
        if not self._consume_token(confirmation_token or "", plan["plan_id"]):
            raise ConfirmationRequired(
                "确认 token 无效或已使用：token 只能由用户在本地确认面生成，一次性"
            )

    def list_skills(self) -> dict:
        from gg_agent.skills import discover_skills

        return {"skills": discover_skills(self.ws.root)}

    def read_skill(self, skill_name: str) -> dict:
        from gg_agent.skills import read_skill

        return read_skill(skill_name, self.ws.root)

    def resource_catalog(self, query: str = "") -> dict:
        from gg_agent.catalog import list_sources

        return list_sources(self.ws.root, query=query)

    def search(self, title: str, offline_results: list | None = None) -> list[dict]:
        return offline_results if offline_results is not None else search_vndb(title)

    def download(self, text: str, plan: dict | None = None, confirmation_token: str = "") -> dict:
        self._verify_gate("download", {"text": text}, plan, confirmation_token)
        return self.download_local(text)

    def download_local(self, text: str, op: str | None = None) -> dict:
        """用户在 GUI/CLI 亲自发起的下载（本人即确认），不经确认门。"""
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
        # 解不开/解出空文件不是成功：BCJ2 包在没有外部 7-Zip 时
        # py7zr 列得出清单、解不出内容，以前这里无条件记 success，
        # 任务层跟着报 done、files=[]。ok=False 让调用方如实失败，
        # 诊断（人话原因+下一步）在 failures 里原样带出。
        ok = not r.failures and bool(r.files)
        self.ws.log("m2", "extract", op, "success" if ok else "failed", dest)
        return {
            "ok": ok,
            "files": [str(p) for p in r.files],
            "layers": r.layers,
            "reports": r.reports,
            "details": r.details,
            "failures": r.failures,
            "dest": str(dest),
            "operation_id": op,
        }

    def deploy(
        self,
        extracted: str,
        game_name: str,
        op: str | None = None,
    ) -> dict:
        import shutil

        op = op or uuid.uuid4().hex[:12]
        src, dest = self._check_deployable(extracted, game_name)
        # 游戏目录里嵌的隔离区（嵌套解压的中间包残留）不跟着入库；
        # Windows 文件名不分大小写，ignore 也按 casefold 判
        shutil.copytree(
            src,
            dest,
            ignore=lambda _dir, names: [
                n for n in names if n.casefold() == ".quarantine" or n.startswith(".staging-")
            ],
        )
        with db.connect(self.ws.db_path) as conn:
            size = sum(p.stat().st_size for p in dest.rglob("*") if p.is_file())
            conn.execute(
                "INSERT OR REPLACE INTO installed_games(name,path,size_mb) VALUES (?,?,?)",
                (game_name, str(dest), size / 1e6),
            )
            conn.commit()
        self.ws.log("m5", "deploy", op, "success", dest)
        return {"path": str(dest), "operation_id": op}

    @staticmethod
    def _has_deployable_file(src: Path) -> bool:
        """有没有能入库的文件：隔离区/暂存是内部状态，不算游戏内容。"""
        return any(
            p.is_file()
            and not p.is_symlink()
            and not any(
                part.casefold() == ".quarantine" or part.startswith(".staging-")
                for part in p.relative_to(src).parts
            )
            for p in src.rglob("*")
        )

    def _check_deployable(self, extracted: str, game_name: str) -> tuple[Path, Path]:
        """deploy/deploy_plan 共用校验：隔离区和空目录不得入库为游戏。

        解压失败的残留进 extracted/.quarantine，以前 deploy 不拦，
        隔离区整棵能被 copytree 成一个「游戏」并登记进游戏库。
        """
        if (
            game_name in ("", ".", "..")
            or "/" in game_name
            or "\\" in game_name
            or ":" in game_name
            or game_name.casefold() == ".quarantine"
        ):
            raise ConfirmationRequired("游戏名含路径分隔符，拒绝（路径穿越）")
        src, dest = Path(extracted), self.ws.root / "games" / game_name
        if any(part.casefold() == ".quarantine" for part in src.parts):
            raise ConfirmationRequired(
                "这是隔离区目录（解压失败/清理的残留），不能部署为游戏。"
                "先看解压失败的原因，修好后重新解压再部署"
            )
        if not src.is_dir():
            raise FileNotFoundError(f"解压产物不存在: {src}")
        if not self._has_deployable_file(src):
            raise ConfirmationRequired(
                "这个目录里没有可部署的游戏文件（空目录，或只有隔离区残留），"
                "不能入库为游戏。先确认解压真的成功了"
            )
        if dest.exists():
            raise ConfirmationRequired("游戏区已有同名目录，覆盖需用户确认")
        return src, dest

    def extract_local(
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
        """GUI 确认后的本地直调层：直接解压（参数来自服务端存档，不经确认门）。"""
        return self.extract(
            archive,
            op,
            password=password,
            password_for=password_for,
            on_progress=on_progress,
            recover=recover,
            should_cancel=should_cancel,
        )

    def deploy_local(self, extracted: str, game_name: str, op: str | None = None) -> dict:
        """用户在 GUI 亲自点的入库（本人即确认），不经确认门。"""
        return self.deploy(extracted, game_name, op=op)

    # -- 两段式计划卡（#179）：download/extract/deploy --------------------
    # 同 cleanup_plan/cleanup_execute 的机制：计划卡带 plan_id（对内容
    # 哈希），执行时重算哈希防篡改、校验一次性确认 token（只有本地
    # GUI/CLI 能经 issue_confirmation 签发，外部 Agent 自取自用不了）。
    def _store_plan(self, plan: dict) -> None:
        now = time.time()
        for key in [k for k, v in self._plans.items() if now - v["created_at"] > PLAN_TTL_SECONDS]:
            self._plans.pop(key, None)
        self._plans[plan["plan_id"]] = {"plan": plan, "created_at": now}

    # -- #179 MCP 计划卡补充口径：plan 只出卡零落盘；execute 的参数取自
    # 服务端存档（Agent 改不了），确认码一次性。任何门不过都不写一个字节。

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

    def _execute_plan(self, plan: dict, confirmation_token: str) -> dict:
        # 先验哈希再验 token：改了内容连哈希都过不了，token 不会被白消费
        core = {k: plan.get(k) for k in ("action", "target", "impact", "params")}
        actual = hashlib.sha256(
            json.dumps(core, sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest()[:16]
        if actual != plan.get("plan_id"):
            raise ConfirmationRequired("计划卡被篡改（哈希不符），拒绝执行")
        if not self._consume_token(confirmation_token or "", plan["plan_id"]):
            raise ConfirmationRequired(
                "需要本地确认后签发的一次性确认 token：先调 "
                f"{plan.get('action')}_plan 出计划，用户在本地确认后再重试"
            )
        # 哈希已验，plan 内容可信：不依赖内存计划仓（跨进程发放/消费）
        return dict(plan.get("params") or {})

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
        return {**card, "kind": "download", "params": {"text": text}}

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
        return {**card, "kind": "extract", "params": {"archive": str(path)}}

    def deploy_plan(self, extracted: str, game_name: str) -> dict:
        # 计划阶段做不依赖目标状态的校验（路径穿越/隔离区/空目录），
        # 同名目录只出警告不拒绝——让用户看到警告再决定，执行阶段才真拒。
        src = Path(extracted)
        if (
            game_name in ("", ".", "..")
            or "/" in game_name
            or "\\" in game_name
            or ":" in game_name
            or game_name.casefold() == ".quarantine"
        ):
            raise ConfirmationRequired("游戏名含路径分隔符，拒绝（路径穿越）")
        if any(part.casefold() == ".quarantine" for part in src.parts):
            raise ConfirmationRequired(
                "这是隔离区目录（解压失败/清理的残留），不能部署为游戏。"
                "先看解压失败的原因，修好后重新解压再部署"
            )
        if not src.is_dir():
            raise FileNotFoundError(f"解压产物不存在: {src}")
        if not self._has_deployable_file(src):
            raise ConfirmationRequired(
                "这个目录里没有可部署的游戏文件（空目录，或只有隔离区残留），"
                "不能入库为游戏。先确认解压真的成功了"
            )
        dest = self.ws.root / "games" / game_name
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
        return {**card, "kind": "deploy", "params": {"extracted": str(src), "game_name": game_name}}

    def _verify_plan_hash(self, plan: dict) -> None:
        """计划卡防篡改：卡面参数与服务端存档对账；无存档（伪造 plan_id）时
        退回哈希自洽校验。被换过参数或对不上号一律拒绝。"""
        plan_params = plan.get("params") or {}
        stored = (
            agent_plans.get_active(self.ws.root, plan.get("plan_id"))
            if plan.get("plan_id")
            else None
        )
        if stored is not None:
            stored_params = stored.get("params") or {}
            for key, value in plan_params.items():
                if key not in stored_params or stored_params[key] != value:
                    raise ConfirmationRequired("计划卡被篡改（与存档不符），拒绝执行")
            return
        core = {"kind": plan.get("kind"), "params": plan_params}
        actual = hashlib.sha256(
            json.dumps(core, sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest()[:16]
        if actual != plan.get("plan_id"):
            raise ConfirmationRequired("计划卡被篡改（哈希不符），拒绝执行")

    def _execute_with_token(self, plan: dict, confirmation_token: str, action: str, run) -> dict:
        """本地确认面体系：重算哈希防篡改 → 校验一次性 token → 执行。"""
        self._verify_plan_hash(plan)
        if not self._consume_token(confirmation_token or "", plan["plan_id"]):
            raise ConfirmationRequired(
                "需要本地确认后签发的一次性确认 token：先调 "
                f"{action}_plan 出计划，用户在本地确认后再重试"
            )
        return run()

    def download_execute(
        self, plan_id=None, confirmation_code="", *, plan=None, confirmation_token=""
    ) -> dict:
        if plan is not None:
            return self._execute_with_token(
                plan,
                confirmation_token,
                "download",
                lambda: self.download_local((plan.get("params") or {})["text"]),
            )
        params = self._mcp_gate(plan_id, confirmation_code)
        result = self.download(params["text"])
        agent_plans.mark_executed(self.ws.root, plan_id)
        return result

    def extract_execute(
        self, plan_id=None, confirmation_code="", *, plan=None, confirmation_token=""
    ) -> dict:
        if plan is not None:

            def run_extract():
                params = dict(plan.get("params") or {})
                if not params.get("password"):
                    # 密码不回卡面（不回显红线）：执行时从服务端存档补。
                    stored = agent_plans.get_active(self.ws.root, plan["plan_id"]) or {}
                    params["password"] = (stored.get("params") or {}).get("password")
                return self.extract(params["archive"], password=params.get("password"))

            return self._execute_with_token(plan, confirmation_token, "extract", run_extract)
        params = self._mcp_gate(plan_id, confirmation_code)
        result = self.extract(params["archive"], password=params.get("password"))
        agent_plans.mark_executed(self.ws.root, plan_id)
        return result

    def deploy_execute(
        self, plan_id=None, confirmation_code="", *, plan=None, confirmation_token=""
    ) -> dict:
        if plan is not None:
            return self._execute_with_token(
                plan,
                confirmation_token,
                "deploy",
                lambda: self.deploy(**dict(plan.get("params") or {})),
            )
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

    # token 跨进程共享：GUI/API 确认面与 MCP server 是两个进程，
    # 内存字典过不去。落工作区隐藏文件，只存 token 的 SHA256、
    # 绑定 plan_id、30 分钟过期、消费即删（一次性）。
    _TOKEN_TTL_SECONDS = 1800

    def _token_store_path(self) -> Path:
        return self.ws.root / ".gg_confirm_tokens.json"

    def _load_tokens(self) -> dict:
        try:
            data = json.loads(self._token_store_path().read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_tokens(self, store: dict) -> None:
        path = self._token_store_path()
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(store), encoding="utf-8")
        with contextlib.suppress(OSError):
            os.chmod(tmp, 0o600)
        tmp.replace(path)

    def issue_confirmation(self, plan_id: str) -> str:
        """只应由本地界面/CLI 调用（用户在场）。

        码同时落盘到 .gg-agent/cleanup-codes/<plan_id>/：MCP 是独立
        stdio 进程，只靠内存字典对不上号（界面签发、MCP 执行是两个进程）。
        """
        token = secrets.token_hex(16)
        store = self._load_tokens()
        now = time.time()
        store = {k: v for k, v in store.items() if v.get("expires_at", 0) > now}
        store[hashlib.sha256(token.encode()).hexdigest()] = {
            "plan_id": plan_id,
            "expires_at": now + self._TOKEN_TTL_SECONDS,
        }
        self._save_tokens(store)
        self._tokens[token] = plan_id
        codes = self.ws.root / ".gg-agent" / "cleanup-codes" / plan_id
        codes.mkdir(parents=True, exist_ok=True)
        (codes / f"{token}.code").write_text("", encoding="utf-8")
        return token

    def _consume_token(self, token: str, plan_id: str) -> bool:
        if not token:
            return False
        if self._tokens.pop(token, None) == plan_id:
            # 同进程发放的也要把文件里那份一并消费，防跨进程重放
            store = self._load_tokens()
            if store.pop(hashlib.sha256(token.encode()).hexdigest(), None) is not None:
                self._save_tokens(store)
            return True
        store = self._load_tokens()
        entry = store.pop(hashlib.sha256(token.encode()).hexdigest(), None)
        if entry is None:
            return False
        self._save_tokens(store)
        return entry.get("plan_id") == plan_id and entry.get("expires_at", 0) > time.time()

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
        self,
        project: str,
        template: str,
        target: str,
        translations: dict[str, str],
        plan: dict | None = None,
        confirmation_token: str = "",
    ) -> dict:
        self._verify_gate(
            "localize_apply",
            {
                "project": project,
                "template": template,
                "target": target,
                "translations": translations,
            },
            plan,
            confirmation_token,
        )
        return self.localize_apply_local(project, template, target, translations)

    def localize_apply_local(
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
        self,
        project: str,
        locale: str,
        table: str,
        translations: dict[str, str],
        plan: dict | None = None,
        confirmation_token: str = "",
    ) -> dict:
        self._verify_gate(
            "unity_localize_apply",
            {
                "project": project,
                "locale": locale,
                "table": table,
                "translations": translations,
            },
            plan,
            confirmation_token,
        )
        return self.unity_localize_apply_local(project, locale, table, translations)

    def unity_localize_apply_local(
        self, project: str, locale: str, table: str, translations: dict[str, str]
    ) -> dict:
        """按 id 把译文写回 Unity Localization 字符串表的 m_Localized，保存后重载校验。"""
        from gg_agent.m3_translator.unity_localization import apply

        return apply(
            self._localize_project(project),
            locale,
            table,
            translations,
            backup_dir=str(self.ws.root / "backups" / "unity_localization"),
        )

    # -- Ren'Py 整包翻译流水线（Agent 对话线，与侧车 pipeline 端点同一套
    #    TranslatePipeline/落库口径）：preview/status 只读；start 后台跑、
    #    立即回 run_id；cancel/rollback 要确认 token。禁止从这里新开 HTTP。

    # 与侧车 pipeline 端点同款的目标语言 → 提示词语言名映射。
    _PIPELINE_PROMPT_LANGS = {
        "zh_hans": "简体中文",
        "zh_hant": "繁體中文",
        "en": "英语",
        "ja": "日语",
        "ko": "韩语",
        "ru": "俄语",
    }

    def _pipeline_game_dir(self, game: str) -> Path:
        """整包翻译的游戏目录：games/ 或 extracted/ 区内的相对路径，穿越
        与符号链接一律拒绝（与侧车 zone_path 同口径，错误给 PipelineError）。"""
        from gg_agent.m3_translator import pipeline as renpy_pipeline

        if not isinstance(game, str) or not game.strip() or "\x00" in game:
            raise renpy_pipeline.PipelineError(
                "invalid_path",
                "game 必须是非空的工作区相对路径（games/ 或 extracted/ 区内）",
                status=422,
            )
        raw = game.strip().replace("\\", "/")
        if raw.startswith("/") or _DRIVE_PATH.match(raw):
            raise renpy_pipeline.PipelineError(
                "path_outside_workspace",
                "game 不接受绝对路径，只认 games/ 或 extracted/ 区内的相对路径",
                status=422,
            )
        parts = [p for p in raw.split("/") if p not in ("", ".")]
        if not parts or ".." in parts:
            raise renpy_pipeline.PipelineError(
                "path_outside_workspace", f"game 含路径穿越，拒绝：{game}", status=422
            )
        if parts[0] not in ("games", "extracted"):
            raise renpy_pipeline.PipelineError(
                "path_outside_workspace",
                f"game 必须在 games/ 或 extracted/ 区内，收到的是 {parts[0]!r}",
                status=422,
            )
        root = self.ws.root.resolve()
        probe = root
        for part in parts:
            probe = probe / part
            if probe.is_symlink():
                raise renpy_pipeline.PipelineError(
                    "path_outside_workspace", f"game 经过符号链接，拒绝：{game}", status=422
                )
        resolved = root.joinpath(*parts).resolve()
        zone_root = (root / parts[0]).resolve()
        if not resolved.is_relative_to(zone_root) or resolved == zone_root:
            raise renpy_pipeline.PipelineError(
                "path_outside_workspace", f"game 解析后不在 {parts[0]} 区内：{game}", status=422
            )
        if not resolved.is_dir():
            raise renpy_pipeline.PipelineError(
                "game_not_found", f"游戏目录不存在：{game}", status=404
            )
        return resolved

    def _pipeline_rel(self, path: Path) -> str:
        try:
            return path.relative_to(self.ws.root.resolve()).as_posix()
        except ValueError:
            return path.name

    def _pipeline_backend_configs(self) -> list:
        """工作区库里的翻译后端配置（与侧车 _translate_configs 同一张表；
        key 密文用 core.crypto 解，解不开就当没配 key，不猜）。"""
        from gg_agent.core.crypto import CryptoUnavailable, default_crypto
        from gg_agent.m3_translator.builtin import default_configs

        configs = {c.kind: c for c in default_configs()}
        crypto = None
        try:
            crypto = default_crypto()
        except CryptoUnavailable:
            crypto = None
        with db.connect(self.ws.db_path) as conn:
            rows = conn.execute("SELECT * FROM translate_backends").fetchall()
        for row in rows:
            cfg = configs.get(row["kind"])
            if cfg is None:
                continue
            cfg.enabled = bool(row["enabled"])
            cfg.base_url = row["base_url"] or cfg.base_url
            cfg.model = row["model"] or cfg.model
            cfg.priority = row["priority"]
            if row["encrypted_key"]:
                if crypto is None:
                    cfg.api_key = ""
                else:
                    try:
                        cfg.api_key = crypto.decrypt(row["encrypted_key"]).decode()
                    except Exception:
                        cfg.api_key = ""
        return sorted(configs.values(), key=lambda c: c.priority)

    def _translate_service_for_pipeline(self):
        """按工作区库配置自建批量翻译服务：DB 缓存 + 全局术语表 + 提示词包，
        同侧车 _translate_service 的口径；上下文从零开始，随跑随攒。"""
        from gg_agent import prompt_pack
        from gg_agent.m3_translator.builtin import TranslatorService

        with db.connect(self.ws.db_path) as conn:
            glossary = {
                r["src_term"]: r["tgt_term"]
                for r in conn.execute("SELECT * FROM translate_glossary").fetchall()
            }
        return TranslatorService(
            self._pipeline_backend_configs(),
            cache=_PipelineCache(self.ws.db_path),
            glossary=glossary,
            prompt_template=prompt_pack.load_prompt("translate", self.ws.root)["text"],
        )

    def _pipeline_translator(self, target: str, backend: str):
        """工具层默认的整包翻译后端工厂，与侧车 pipeline 端点同一条降级链：
        指定后端打头，其余启用的按 priority 跟上；拒答检出、批次重试与
        切后端在 quality.BatchChainTranslator 里做。工具层没有进度流，
        事件不外发，进度看库里的 runs/units 表（translate_pipeline_status）。"""
        from gg_agent.m3_translator import pipeline as renpy_pipeline
        from gg_agent.m3_translator.builtin import BACKEND_KINDS
        from gg_agent.m3_translator.quality import (
            BatchChainTranslator,
            ChainEndpoint,
            load_chain_config,
        )

        if backend not in BACKEND_KINDS:
            raise renpy_pipeline.PipelineError(
                "invalid_backend_kind",
                f"backend 必须是 {'、'.join(BACKEND_KINDS)} 之一",
                status=422,
            )
        enabled = {c.kind: c for c in self._pipeline_backend_configs() if c.enabled}
        if backend not in enabled:
            raise renpy_pipeline.PipelineError(
                "backend_disabled",
                f"后端 {backend} 没有启用；先在翻译设置里启用并配置好，再跑整包翻译",
                status=409,
            )
        svc = self._translate_service_for_pipeline()
        lang = self._PIPELINE_PROMPT_LANGS.get(target, target)

        def endpoint_for(kind: str):
            def translate(text: str, use_context: bool) -> str:
                return svc.translate(
                    text,
                    target_lang=lang,
                    backend=kind,
                    use_context=use_context,
                    refusal_retry=False,
                ).translation

            return ChainEndpoint(name=kind, translate=translate)

        rest = [k for k in sorted(enabled, key=lambda k: enabled[k].priority) if k != backend]
        try:
            chain_cfg = load_chain_config(self.ws.db_path)
        except ValueError:
            chain_cfg = {}
        chain = BatchChainTranslator(
            [endpoint_for(backend)] + [endpoint_for(k) for k in rest],
            refusal_threshold=int(chain_cfg.get("refusal_threshold") or 3),
        )
        return chain.translate_batch

    def translate_pipeline_preview(self, game: str) -> dict:
        """整包翻译前的只读盘点：引擎、模板、条目数、预计批次、后端现状，零落盘。"""
        from gg_agent.core.safety import SafetyError
        from gg_agent.m3_translator import pipeline as renpy_pipeline
        from gg_agent.m3_translator.renpy_patch import LocalizationError, load_template

        path = self._pipeline_game_dir(game)
        templates = renpy_pipeline.list_templates(path)
        entries = []
        warnings = []
        total_units = 0
        total_batches = 0
        for name in templates:
            try:
                plan = load_template(path, name)
            except (LocalizationError, OSError, SafetyError, UnicodeError) as exc:
                warnings.append(f"模板 {name} 读不出来：{exc}")
                entries.append({"template": name, "error": str(exc)})
                continue
            units = list(plan.units)
            batches = sum(1 for _ in renpy_pipeline.iter_batches(units))
            total_units += len(units)
            total_batches += batches
            entries.append({"template": name, "units": len(units), "batches": batches})
        if not templates:
            warnings.append(
                "没找到 Ren'Py 翻译模板（game/tl/<语言>/ 里要有 .rpy）；"
                "先用 Ren'Py SDK 生成翻译模板，再跑整包翻译"
            )
        configs = self._pipeline_backend_configs()
        enabled = [c.kind for c in configs if c.enabled]
        return {
            "game": str(path),
            "engine": "renpy" if (path / "game" / "tl").is_dir() else "unknown",
            "templates": entries,
            "total_units": total_units,
            "estimated_batches": total_batches,
            "backends": [c.public_dict() for c in configs],
            "backends_enabled": enabled,
            "warnings": warnings,
            "next": (
                "选一个模板和已启用的后端，先 action_plan 出计划卡再调 translate_pipeline_start"
                if templates and enabled
                else "先解决上面的问题，再启动整包翻译"
            ),
        }

    def translate_pipeline_start(
        self,
        game: str,
        template: str = "",
        target: str = "zh_hans",
        backend: str = "",
        plan: dict | None = None,
        confirmation_token: str = "",
    ) -> dict:
        """启动整包翻译流水线（长任务）：过确认门后后台线程跑，立即回 run_id，
        不阻塞对话；断点续翻、逐批进度落工作区库。"""
        from gg_agent.m3_translator import pipeline as renpy_pipeline
        from gg_agent.m3_translator.quality import GlossaryError, load_glossary

        game = str(game or "").strip()
        template = str(template or "").strip()
        target = str(target or "zh_hans").strip()
        backend = str(backend or "").strip()
        self._verify_gate(
            "translate_pipeline_start",
            {"game": game, "template": template, "target": target, "backend": backend},
            plan,
            confirmation_token,
        )
        path = self._pipeline_game_dir(game)
        renpy_pipeline.validate_target(target)
        if not template:
            templates = renpy_pipeline.list_templates(path)
            if not templates:
                raise renpy_pipeline.PipelineError(
                    "no_translate_template",
                    "这个游戏目录下没找到 Ren'Py 翻译模板（game/tl/<语言>/ 里有 .rpy）。"
                    "先用 Ren'Py SDK 生成翻译模板，再跑整包翻译",
                    status=404,
                )
            if len(templates) > 1:
                raise renpy_pipeline.PipelineError(
                    "template_ambiguous",
                    f"找到多个翻译模板（{'、'.join(templates)}），"
                    "先用 translate_pipeline_preview 看列表，把 template 参数指定一个",
                    status=409,
                )
            template = templates[0]
        # 每游戏术语表在开跑前先验：坏文件如实拒绝，不带病进流水线
        try:
            glossary = load_glossary(path)
        except GlossaryError as e:
            raise renpy_pipeline.PipelineError("invalid_glossary", str(e), status=422) from e
        with self._pipeline_lock:
            if self._pipeline_thread is not None and self._pipeline_thread.is_alive():
                raise renpy_pipeline.PipelineError(
                    "pipeline_running", "已有一条整包翻译流水线在跑；等它完成或先取消", status=409
                )
            run_id = renpy_pipeline.run_id_for(path, template, target)
            existing = renpy_pipeline.load_status(self.ws.db_path, run_id)
            # 补丁还在游戏里就拒绝重跑（要重做先回滚）。侧车端点同款意图；
            # 库里的 patch 存的是补丁目录，这里按目录判断，真拦得住。
            if (
                existing
                and existing["status"] == "completed"
                and existing["patch"]
                and Path(existing["patch"]).is_dir()
            ):
                raise renpy_pipeline.PipelineError(
                    "pipeline_completed",
                    "这个游戏的目标语言补丁已经生成且还在游戏里；要重做先回滚，或换个目标语言",
                    status=409,
                )
            builder = self.pipeline_translator or self._pipeline_translator
            batch_fn = builder(target, backend)
            pipe = renpy_pipeline.TranslatePipeline(
                game=path,
                template=template,
                target=target,
                translate_batch=batch_fn,
                db_path=self.ws.db_path,
                backups_dir=self.ws.root / "backups",
                backend=backend,
                game_name=self._pipeline_rel(path),
                glossary=glossary,
            )
            self._pipeline = pipe
            self._pipeline_thread = threading.Thread(
                target=pipe.run, daemon=True, name="translate-pipeline-agent"
            )
            self._pipeline_thread.start()
        return {
            "accepted": True,
            "run_id": pipe.run_id,
            "game": str(path),
            "template": template,
            "target": target,
            "backend": backend,
            "status": "running",
            "detail": "整包翻译已在后台开跑；用 translate_pipeline_status 轮询进度，"
            "完成后启动游戏即中文（原文件没有改动）",
        }

    def translate_pipeline_status(self, run_id: str = "") -> dict:
        """进度/已翻/失败/抽检样本，供 Agent 在对话里汇报；只读。"""
        from gg_agent.m3_translator import pipeline as renpy_pipeline

        run_id = str(run_id or "").strip()
        if not run_id:
            latest = renpy_pipeline.latest_status(self.ws.db_path)
            if latest is None:
                raise renpy_pipeline.PipelineError(
                    "pipeline_not_found",
                    "还没有整包翻译流水线记录；先用 translate_pipeline_start 启动一条",
                    status=404,
                )
            run_id = latest["run_id"]
        status = renpy_pipeline.load_status(self.ws.db_path, run_id)
        if status is None:
            raise renpy_pipeline.PipelineError(
                "pipeline_not_found", f"没有这条流水线的记录：{run_id}", status=404
            )
        with self._pipeline_lock:
            pipe, thread = self._pipeline, self._pipeline_thread
        running_here = bool(
            pipe is not None and pipe.run_id == run_id and thread is not None and thread.is_alive()
        )
        if status["status"] == "running" and not running_here:
            status = status | {
                "running_here": False,
                "note": "本进程没有在跑这条流水线：若它由别的窗口/会话启动，以那边为准；"
                "重启 GG-Agent 后仍显示在跑的记录会被对账成中断，重新开始即续翻",
            }
        else:
            status = status | {"running_here": running_here}
        try:
            sample = renpy_pipeline.sample_units(self.ws.db_path, run_id, 3)
        except renpy_pipeline.PipelineError:
            sample = {"count": 0, "items": []}
        return status | {"sample": {"count": sample["count"], "items": sample["items"]}}

    def translate_pipeline_cancel(
        self, run_id: str = "", plan: dict | None = None, confirmation_token: str = ""
    ) -> dict:
        """取消在跑的流水线（协作式：当前批次翻完就停，已翻进度不丢）。

        run_id 留空 = 取消当前在跑的那条：计划卡按传入参数绑定，解析在
        过门之后做，空 id 的语义固定是「当前在跑」，不存在计划与执行漂移。
        """
        from gg_agent.m3_translator import pipeline as renpy_pipeline

        run_id = str(run_id or "").strip()
        self._verify_gate("translate_pipeline_cancel", {"run_id": run_id}, plan, confirmation_token)
        with self._pipeline_lock:
            pipe, thread = self._pipeline, self._pipeline_thread
        if pipe is None or thread is None or not thread.is_alive():
            raise renpy_pipeline.PipelineError(
                "pipeline_not_running",
                "当前没有在跑的整包翻译流水线；中断/取消/失败过的重新开始会自动续翻",
                status=409,
            )
        if not run_id:
            run_id = pipe.run_id
        if run_id != pipe.run_id:
            raise renpy_pipeline.PipelineError(
                "pipeline_not_running", f"在跑的流水线不是这条：{run_id}", status=409
            )
        pipe.cancel()
        status = renpy_pipeline.load_status(self.ws.db_path, pipe.run_id) or {}
        if status.get("status") == "running":
            status = status | {
                "detail": "已请求取消，当前批次结束后停止；用 translate_pipeline_status "
                "轮询确认，进度不会丢"
            }
        return status | {"cancel_requested": True}

    def translate_pipeline_rollback(
        self, run_id: str = "", plan: dict | None = None, confirmation_token: str = ""
    ) -> dict:
        """回滚：把游戏里的 gga_<目标> 补丁目录整体移进工作区备份区（不真删）。

        run_id 留空 = 回滚最新一条流水线的补丁；解析同样在过门之后做。
        """
        from gg_agent.m3_translator import pipeline as renpy_pipeline

        run_id = str(run_id or "").strip()
        self._verify_gate(
            "translate_pipeline_rollback", {"run_id": run_id}, plan, confirmation_token
        )
        with self._pipeline_lock:
            pipe, thread = self._pipeline, self._pipeline_thread
        if pipe is not None and thread is not None and thread.is_alive():
            raise renpy_pipeline.PipelineError(
                "pipeline_running", "流水线还在跑；先取消或等它完成再回滚", status=409
            )
        if not run_id:
            latest = renpy_pipeline.latest_status(self.ws.db_path)
            if latest is None:
                raise renpy_pipeline.PipelineError(
                    "pipeline_not_found", "没有整包翻译流水线记录，没有东西可回滚", status=404
                )
            run_id = latest["run_id"]
        return renpy_pipeline.rollback_patch(self.ws.db_path, run_id, self.ws.root / "backups")


def run_pipeline(ws: Workspace, source: str, game_name: str) -> dict:
    """确定性全链路：下载（或本地包）→ 解压 → 部署，op_log 串联。"""
    reg = ToolRegistry(ws)
    op = uuid.uuid4().hex[:12]
    if Path(source).exists():
        archive = source
    else:
        r = reg.download_local(source, op)
        if "path" not in r:
            return {"ok": False, "stage": "download", **r}
        archive = r["path"]
    ex = reg.extract(archive, op)
    if not ex.get("ok"):
        # 解压失败就停在这里：不拿空目录去入库（假成功），失败详情如实带出。
        return {"ok": False, "stage": "extract", "operation_id": op, "extract": ex}
    dep = reg.deploy_local(ex["dest"], game_name, op)
    return {"ok": True, "operation_id": op, "extract": ex, "deploy": dep}
