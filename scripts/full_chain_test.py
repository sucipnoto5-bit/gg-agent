"""全链路验收（#40 / P1-3）：解压→入库→启动→Luna HOOK 判定，全流程 0 人工输入。

参数化 CLI，产出结构化 JSON 报告（每步耗时/产物哈希/失败码）：

    python scripts/full_chain_test.py --workspace <dir> --archive <zip> \
        --report <json> [--game-name <名>] [--skip-launch] [--hook-port 2333] \
        [--hook-window 15] [--timeout 60]

真实游戏样本通过 --archive 显式传入，不进仓库；回归用合成样本可由
tests/fixtures/make_fixtures.py 生成。任一阶段失败退出码非 0 并写明阶段名。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, "src")

from gg_agent.agent.tools import ToolRegistry, Workspace
from gg_agent.m3_translator.luna_ws import DEFAULT_PORT, LunaWsConsumer, assess_hook

REPORT_SCHEMA_VERSION = 1


class Stage:
    """单阶段计时与结构化记录（任一阶段 fail 后仍继续记录，退出码非 0）。"""

    def __init__(self, name: str) -> None:
        self.name = name
        self.ok = False
        self.elapsed_ms = 0
        self.detail = ""
        self.artifacts: list[dict] = []

    def __enter__(self) -> Stage:
        self._start = time.perf_counter()
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        self.elapsed_ms = int((time.perf_counter() - self._start) * 1000)
        if exc is None:
            self.ok = True
        else:
            self.detail = self.detail or str(exc).strip() or exc.__class__.__name__
        if exc is not None and isinstance(exc, StageFail):
            print(f"[{self.name}] 失败: {self.detail}")
            return True  # 已记录，转成报告里的失败阶段
        return False

    def record(self) -> dict:
        return {
            "stage": self.name,
            "ok": self.ok,
            "elapsed_ms": self.elapsed_ms,
            "detail": self.detail,
            "artifacts": self.artifacts,
        }


class StageFail(Exception):
    """阶段内可预期的失败，message 是给人看的原因。"""


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def artifact_entry(path: Path) -> dict:
    try:
        return {"path": str(path), "sha256": sha256_of(path)}
    except OSError as e:
        return {"path": str(path), "sha256": None, "error": str(e)}


def find_exe(root: Path) -> Path | None:
    exes = [e for e in root.rglob("*.exe") if "CrashHandler" not in e.name]
    return exes[0] if exes else None


def run_extract(reg: ToolRegistry, stage: Stage, archive: Path, ws_root: Path) -> Path:
    """阶段 extract：解压（产品解压调度器）。返回解压产物目录。"""
    if not archive.is_file():
        raise StageFail(f"找不到压缩包: {archive}")
    dest = ws_root / "extracted"
    result = reg.extract(str(archive), str(dest))
    files = result.get("files", [])
    dest_path = Path(result.get("dest", dest))
    stage.detail = f"{len(files)} 文件, {result.get('layers')} 层, dest={dest_path}"
    stage.artifacts = [artifact_entry(archive)]
    if not files:
        raise StageFail(f"解压没有得到任何文件: {dest_path}")
    return dest_path


def run_deploy(reg: ToolRegistry, stage: Stage, extracted: Path, game_name: str) -> None:
    """阶段 deploy：入库游戏区（deploy）。"""
    exe = find_exe(extracted)
    if exe is None:
        names = [p.name for p in extracted.iterdir()][:5]
        raise StageFail(f"解压后没找到游戏 exe（顶层内容: {names}）")
    game_root = exe.parent
    rel = game_root.relative_to(extracted.parent)
    result = reg.deploy(str(game_root), game_name or rel.name)
    dest = result.get("dest") if isinstance(result, dict) else None
    stage.detail = f"deploy 完成: {dest or '已入库'}"
    stage.artifacts = [artifact_entry(exe)]


def run_launch(stage: Stage, games_dir: Path, timeout: int) -> subprocess.Popen | None:
    """阶段 launch：从游戏区启动并存活 timeout 秒。"""
    exe = find_exe(games_dir)
    if exe is None:
        raise StageFail("游戏区没有 exe，无法启动")
    proc = subprocess.Popen([str(exe)], cwd=str(exe.parent))  # noqa: S603
    time.sleep(min(timeout, 15))
    if proc.poll() is not None:
        raise StageFail(f"游戏进程提前退出（code={proc.returncode}）: {exe.name}")
    stage.detail = f"进程存活 {min(timeout, 15)} 秒: {exe.name}"
    stage.artifacts = [artifact_entry(exe)]
    return proc


def run_hook_check(stage: Stage, port: int, window: float) -> dict:
    """阶段 hook_check：Luna HOOK 判定（assess_hook），给出降级建议。HOOK 选进程保留人工边界。"""
    consumer = LunaWsConsumer(port)
    consumer.start()
    started = time.monotonic()
    verdict: dict = {"state": "waiting"}
    try:
        while time.monotonic() - started < window:
            status = consumer.status()
            received = status.get("received", 0)
            verdict = assess_hook(
                connected=status["connected"],
                started_at=started,
                last_text_at=time.monotonic() if received else None,
                window_seconds=window,
            )
            if verdict["state"] in ("hook_ok", "hook_silent", "service_off"):
                break
            time.sleep(1.0)
    finally:
        consumer.stop()
    state = verdict["state"]
    if state == "hook_ok":
        stage.detail = f"HOOK 正常（{verdict.get('detail', '')}）"
    elif state == "hook_silent":
        stage.detail = (
            f"连通但窗口内无原文（{verdict.get('detail', '')}）；"
            f"降级建议: {verdict.get('fallback')}"
        )
    elif state == "service_off":
        stage.detail = f"未连上 Luna 网络服务（端口 {port}）；{verdict.get('detail', '')}"
    else:
        stage.detail = (
            f"窗口结束仍在等待（{verdict.get('detail', '')}）；请在 Luna 里手动确认 HOOK 选进程"
        )
    return verdict


def main() -> int:
    parser = argparse.ArgumentParser(description="全链路验收：解压→入库→启动→HOOK 判定")
    parser.add_argument("--workspace", required=True, help="工作区根目录（四区结构）")
    parser.add_argument("--archive", required=True, help="待验收压缩包路径（真实样本显式传入）")
    parser.add_argument("--game-name", default=None, help="入库游戏名（缺省取解压出的目录名）")
    parser.add_argument(
        "--skip-launch",
        action="store_true",
        help="只跑到入库，不启动游戏与 HOOK 判定",
    )
    parser.add_argument("--report", default=None, help="结构化 JSON 报告输出路径")
    parser.add_argument("--timeout", type=int, default=15, help="启动后进程存活观察秒数（默认 15）")
    parser.add_argument("--hook-port", type=int, default=DEFAULT_PORT, help="Luna 网络服务端口")
    parser.add_argument(
        "--hook-window",
        type=float,
        default=15.0,
        help="HOOK 判定窗口秒数（默认 15）",
    )
    args = parser.parse_args()

    ws_root = Path(args.workspace).resolve()
    ws = Workspace(str(ws_root))
    reg = ToolRegistry(ws)
    archive = Path(args.archive)
    stages: list[Stage] = []

    def record(stage: Stage) -> None:
        stages.append(stage)

    stage_extract = Stage("extract")
    with stage_extract as s:
        extracted = run_extract(reg, s, archive, ws_root)
    record(stage_extract)
    if not stage_extract.ok:
        return finish(stages, args.report, failed=stage_extract.name)

    stage_deploy = Stage("deploy")
    with stage_deploy as s:
        run_deploy(reg, s, extracted, args.game_name or "")
    record(stage_deploy)
    if not stage_deploy.ok:
        return finish(stages, args.report, failed=stage_deploy.name)

    if not args.skip_launch:
        stage_launch = Stage("launch")
        proc = None
        with stage_launch as s:
            proc = run_launch(s, ws_root / "games", args.timeout)
        record(stage_launch)
        if not stage_launch.ok:
            return finish(stages, args.report, failed=stage_launch.name)

        stage_hook = Stage("hook_check")
        with stage_hook as s:
            verdict = run_hook_check(s, args.hook_port, args.hook_window)
            # HOOK 未挂上不是验收失败，但要在报告里可见（降级建议）。
            if verdict["state"] in ("hook_silent", "service_off"):
                s.ok = True  # 不误报成功也不卡死：状态写进 detail，供人工决策
        record(stage_hook)
        if proc is not None and proc.poll() is None:
            proc.terminate()
            print("测试毕，已关闭游戏进程")

    return finish(stages, args.report, failed=None)


def finish(stages: list[Stage], report_path: str | None, failed: str | None) -> int:
    report = {
        "schema": REPORT_SCHEMA_VERSION,
        "ok": failed is None,
        "failed_stage": failed,
        "stages": [s.record() for s in stages],
    }
    if report_path:
        out = Path(report_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"报告已写入: {out}")
    for s in stages:
        print(f"[{'OK' if s.ok else 'FAIL'}] {s.name} ({s.elapsed_ms} ms) {s.detail}")
    if failed:
        print(f"验收失败，阶段: {failed}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
