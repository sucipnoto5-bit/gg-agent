"""issue #276 回归：外部 7z 后端的解压密码不进子进程命令行。

改前 `SevenZipBackend` 把密码拼成 `-p<密码>` 放进 argv，机器上任何进程
都能从进程列表读到；BCJ2 等包又必须走外部 7z，是真实暴露面。改后不带
-p 开关：7z 只在包真加密时提示，密码经 stdin 首行喂入（_run 的 stdin_text
通道，与 unrar 后端同款）。官方 26.06（macOS 7zz）实测 AES-256 zip、
ZipCrypto zip、-mhe=on 7z 的提取/清单/测密都通；注意裸 `-p` 是「空密码」
不是「提示」，喂不进去——这就是旧记录「stdin 不可用」的实测口径。

两层测试：
- 单元层（不需要装 7z）：桩掉 subprocess，断言 argv 永远不含密码与 -p，
  且密码真的写进了 stdin（run 的 input / Popen communicate 的 input）。
- 集成层（真 7z，缺二进制 skipif 跳过）：真造 AES-256 / ZipCrypto /
  mhe=on 样本走调度器解压，同时抓每次 spawn 的 argv 复查无泄露。
"""

import os
import shutil
import subprocess

import pytest

from gg_agent.m2_extractor.scheduler import (
    BackendUnavailable,
    PasswordRequired,
    Scheduler,
    SevenZipBackend,
)

# 假口令，专为本测试造，故意起得啰嗦方便做子串断言
PWD = "gg276-fake-pwd-stdin"
WRONG_PWD = "gg276-wrong-pwd"
FAKE_EXE = "/nonexistent/7z-fake"

needs7z = pytest.mark.skipif(
    not (shutil.which("7z") or shutil.which("7zz") or shutil.which("7z.exe")),
    reason="没装 7-Zip，跳过而不是假绿",
)


# -- 单元层：argv 断言，不需要真 7z -----------------------------------------


class _FakeProc:
    """Popen 替身：记下 argv 与喂进 stdin 的字节，立刻返回成功。"""

    def __init__(self, argv, **kw):
        self.argv = list(argv)
        self.returncode = 0
        self.stdin_fed = None

    def communicate(self, input=None, timeout=None):
        self.stdin_fed = input
        return ("", "")

    def kill(self):
        pass

    def wait(self, timeout=None):
        return 0


@pytest.fixture()
def spawn_recorder(monkeypatch):
    """同时桩掉 subprocess.run 与 subprocess.Popen，记录 argv 和 stdin 载荷。"""
    runs: list[dict] = []

    def fake_run(argv, **kw):
        rec = {"argv": list(argv), "kw": kw}
        runs.append(rec)
        return subprocess.CompletedProcess(argv, 0, "", "")

    procs: list[_FakeProc] = []

    def fake_popen(argv, **kw):
        proc = _FakeProc(argv, **kw)
        procs.append(proc)
        return proc

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    return runs, procs


def _assert_no_password_in_argv(argv_lists):
    """红线断言：任何一次 spawn 的 argv 里都不许出现密码子串或 -p 开关。"""
    for argv in argv_lists:
        joined = " ".join(argv)
        assert PWD not in joined, f"密码泄露进命令行: {argv}"
        for a in argv:
            assert not a.startswith("-p"), f"argv 带 -p 开关: {argv}"


@pytest.mark.parametrize(
    "op",
    ["list", "list_tolerant", "extract", "extract_best_effort", "test"],
)
def test_7z_argv_never_contains_password(spawn_recorder, tmp_path, op):
    """改前基线的 5 个泄露点逐个验：密码只进 stdin，不进 argv。

    extract_best_effort/list_tolerant 是救援路径，test 是密码库试密路径，
    都会把用户候选密码带进子进程，一个都不能漏。
    """
    runs, procs = spawn_recorder
    b = SevenZipBackend(exe=FAKE_EXE)
    arc, dest = tmp_path / "a.7z", tmp_path / "out"

    if op == "list":
        r = b.list(arc, PWD)
        assert r == []  # 桩返回空输出，清单解析回空即可
    elif op == "list_tolerant":
        entries, rc, text = b.list_tolerant(arc, PWD)
        assert rc == 0 and entries == []
    elif op == "extract":
        b.extract(arc, dest, PWD)
    elif op == "extract_best_effort":
        errored, text = b.extract_best_effort(arc, dest, PWD)
        assert errored == {}
    else:
        assert b.test(arc, PWD) is True

    _assert_no_password_in_argv([r["argv"] for r in runs] + [p.argv for p in procs])
    # 密码必须真的走了 stdin 通道（有喂入，且末尾换行——7z 读首行）
    for r in runs:
        assert r["kw"].get("input") == f"{PWD}\n", f"密码没进 stdin: {r}"
    for p in procs:
        expected = (f"{PWD}\n", f"{PWD}\n".encode())  # 桩收 str，真 Popen(text=True) 转码成 bytes
        assert p.stdin_fed in expected, f"密码没进 stdin: {p.argv}"


def test_7z_cancel_path_argv_never_contains_password(spawn_recorder, tmp_path):
    """should_cancel 走 _run_cancellable/Popen 分支，stdin 喂入同样不进 argv。"""
    _, procs = spawn_recorder
    SevenZipBackend(exe=FAKE_EXE).extract(
        tmp_path / "a.7z", tmp_path / "out", PWD, should_cancel=lambda: False
    )
    assert procs, "应走 Popen 分支"
    _assert_no_password_in_argv([p.argv for p in procs])
    for p in procs:
        expected = (f"{PWD}\n", f"{PWD}\n".encode())  # 同上：桩收 str，真进程转码
        assert p.stdin_fed in expected


def test_check_treats_prompt_echo_as_our_own_noise():
    """喂过密码时，「Enter password:」回显不算密码信号（数据损坏别误诊）；
    没喂密码时提示行就是「需要密码」的证据（加密包 + stdin EOF），必须保留。"""
    b = SevenZipBackend(exe=FAKE_EXE)

    # 喂过密码 + 与密码无关的失败：不得归成密码错
    r = subprocess.CompletedProcess([], 2, "Enter password:\nERROR: unsupported method\n", "")
    with pytest.raises(BackendUnavailable):
        b._check(r, "extract", fed_password=True)

    # 喂过密码 + 确定的 Wrong password：仍然归密码错（错口令路径）
    r = subprocess.CompletedProcess([], 2, "Enter password:\nERROR: Wrong password : a.txt\n", "")
    with pytest.raises(PasswordRequired):
        b._check(r, "extract", fed_password=True)

    # 没喂密码 + 提示后 EOF（rc=255 Break signaled）：提示行是唯一信号，
    # 归「需要密码」，GUI 靠它弹密码框
    r = subprocess.CompletedProcess([], 255, "Enter password:\n\nBreak signaled\n", "")
    with pytest.raises(PasswordRequired):
        b._check(r, "extract")


# -- 集成层：真 7z 现场造样本 ------------------------------------------------


@pytest.fixture()
def src(tmp_path):
    s = tmp_path / "src"
    s.mkdir()
    (s / "note.txt").write_bytes(b"hello gg 276")
    (s / "big.bin").write_bytes(os.urandom(4096))
    return s


def make7z(src, out, *opts):
    """现场造样本：创建侧用 -p 造加密包（造样本的假口令，不涉用户口令）。"""
    exe = shutil.which("7z") or shutil.which("7zz") or shutil.which("7z.exe")
    subprocess.run([exe, "a", *opts, str(out), "."], cwd=src, check=True, capture_output=True)
    return out


@needs7z
def test_real_7z_stdin_channel_extracts_and_argv_stays_clean(src, tmp_path, monkeypatch):
    """真 7z 验证 stdin 通路：AES-256 zip / ZipCrypto zip / mhe=on 7z 全部
    用外部 7z 解开，且解压期间每次 spawn 的 argv 都不含密码与 -p。"""
    aes = make7z(src, tmp_path / "aes.zip", "-tzip", f"-p{PWD}", "-mem=AES256")
    zc = make7z(src, tmp_path / "crypto.zip", "-tzip", f"-p{PWD}", "-mem=ZipCrypto")
    hdr = make7z(src, tmp_path / "headers.7z", f"-p{PWD}", "-mhe=on")

    spawns: list[list[str]] = []
    orig_popen = subprocess.Popen

    def spy(argv, *a, **k):
        spawns.append(list(argv))
        return orig_popen(argv, *a, **k)

    monkeypatch.setattr(subprocess, "Popen", spy)
    s = Scheduler(backends=[SevenZipBackend()])  # 强制外部 7z，别的后端不掺和

    for arc in (aes, zc, hdr):
        out = tmp_path / f"out-{arc.stem}"
        r = s.extract(arc, out, password=PWD)
        assert r.backend == "7zip", f"{arc.name}: {r.__dict__}"
        assert (out / "note.txt").read_bytes() == b"hello gg 276"

    _assert_no_password_in_argv(spawns)
    assert spawns, "应真实起过 7z 子进程"

    # 清单与试密也走 stdin：文件名加密包列得出、口令对错判得清
    b = SevenZipBackend()
    entries = b.list(hdr, PWD)
    assert any(e.name == "note.txt" for e in entries)
    assert b.test(hdr, PWD) is True and b.test(hdr, "wrong-pwd") is False
    assert all(PWD not in " ".join(a) for a in spawns)


@needs7z
def test_real_7z_wrong_and_missing_password_no_hang(src, tmp_path):
    """错口令、无口令（stdin EOF）都要干净报「需要密码」，不许挂死等输入。
    改前无 -p 无密码会等终端输入挂死，是 stdin 口径的另一处回归防线。"""
    hdr = make7z(src, tmp_path / "headers.7z", f"-p{PWD}", "-mhe=on")
    s = Scheduler(backends=[SevenZipBackend()])
    with pytest.raises(PasswordRequired):
        s.extract(hdr, tmp_path / "o1", password=WRONG_PWD)
    with pytest.raises(PasswordRequired):
        s.extract(hdr, tmp_path / "o2")


@needs7z
def test_real_7z_unencrypted_archive_ignores_password_candidate(src, tmp_path):
    """密码库会对未加密包试候选口令：无 -p 时 7z 根本不提示，stdin 里的
    口令被忽略，解压照常成功（旧 argv 口径同理，行为不回退）。"""
    plain = make7z(src, tmp_path / "plain.7z")
    s = Scheduler(backends=[SevenZipBackend()])
    r = s.extract(plain, tmp_path / "out", password=PWD)
    assert r.backend == "7zip"
    assert (tmp_path / "out" / "note.txt").read_bytes() == b"hello gg 276"
