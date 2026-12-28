"""手动性能门禁：uv run pytest -q -s scripts/bench_dirsize.py（先构建 release 库）。"""

import math
import platform
import statistics
import time
from pathlib import Path

import pytest

from gg_agent.m5_library import dirsize, library

ROUNDS = 21


def _original(root: Path, *, exclude_dot: bool = False) -> int:
    # 迁移前的 pathlib 扫描，固定作对照，避免把 Python 回退本身的提速算给 Rust。
    total = 0
    for f in root.rglob("*"):
        if not f.is_file() or f.is_symlink():
            continue
        if exclude_dot and library._has_dot_part(f.relative_to(root)):
            continue
        total += f.stat().st_size
    return total


def _fixture(root: Path) -> int:
    expected = 0
    for n in range(100):
        zone = ("downloads", "extracted", "games", "backups")[n % 4]
        d = root / zone / f"游戏 {n:02d}" / "data"
        d.mkdir(parents=True)
        hidden = d / ".cache"
        hidden.mkdir()
        for i in range(100):
            size = (i + 1) * (1 + n % 5)
            parent = hidden if i % 10 == 0 else d
            (parent / f"{i}.bin").write_bytes(bytes(size))
            if parent == d:
                expected += size
    return expected


def _no_fallback(*args, **kwargs):
    pytest.fail("Rust 扫描发生回退，不能计入性能结果")


def test_storage_report_benchmark(tmp_path, monkeypatch):
    if dirsize._load_native() is None:
        pytest.fail("先运行 cargo build --release --manifest-path native/dirsize/Cargo.toml")
    expected = _fixture(tmp_path)
    methods = {
        "original": _original,
        "python": dirsize.python_dir_size,
        "rust": dirsize.dir_size,
    }
    monkeypatch.setenv("GG_AGENT_RUST_SCAN", "1")
    monkeypatch.setattr(dirsize, "python_dir_size", _no_fallback)
    results = {key: [] for key in methods}
    reference = None
    order = list(methods)
    # 每种先预热一次，再轮换先后顺序。计时包括真实报告组装和跨语言调用。
    for i in range(ROUNDS + 1):
        for key in order:
            monkeypatch.setattr(library, "_dir_size", methods[key])
            start = time.perf_counter_ns()
            report = library.storage_report(tmp_path)
            elapsed = (time.perf_counter_ns() - start) / 1e6
            assert report["total_bytes"] == expected
            stable = {k: v for k, v in report.items() if k not in ("ts", "disk")}
            if reference is None:
                reference = stable
            assert stable == reference
            if i:
                results[key].append(elapsed)
        order = order[1:] + order[:1]

    print(f"{platform.system()} {platform.machine()} Python {platform.python_version()}")
    print(f"files=10000 rounds={ROUNDS} total_bytes={expected} parity=ok fallback=0")
    medians = {}
    p95 = {}
    for key, values in results.items():
        medians[key] = statistics.median(values)
        p95[key] = sorted(values)[math.ceil(0.95 * len(values)) - 1]
        print(f"{key}: median={medians[key]:.2f}ms p95={p95[key]:.2f}ms")
    for key in ("original", "python"):
        print(f"rust vs {key}: median reduction={1 - medians['rust'] / medians[key]:.1%}")
    assert medians["rust"] <= 0.70 * medians["original"]
    assert p95["rust"] <= p95["original"]
    assert medians["rust"] <= 0.80 * medians["python"]
    assert p95["rust"] <= p95["python"]
