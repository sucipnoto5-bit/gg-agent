import sys
import time

import pytest

from gg_agent.agent import acp
from gg_agent.agent.acp import AcpError, KernelSpec
from gg_agent.agent.kernel_setup import KernelSetup, allowed_commands, which_binary


def _wait_idle(setup: KernelSetup, timeout: float = 15.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not setup.running():
            return
        time.sleep(0.02)
    raise AssertionError("KernelSetup 线程没在超时内结束")


def _fake_spec(**overrides) -> KernelSpec:
    data = {
        "id": "fake",
        "title": "Fake",
        "binary": sys.executable,
        "install": ((sys.executable, "-c", "print('hello-install')"),),
        "login_kind": "manual",
        "login_hint": "请在终端登录",
    }
    data.update(overrides)
    return KernelSpec(**data)


class FakeManager:
    def __init__(self, create_error: Exception | None = None):
        self.env = None
        self.create_error = create_error
        self.closed: list[str] = []

    def create(self, kernel_id=None):
        if self.create_error is not None:
            raise self.create_error

        class _Session:
            id = "s1"

        return _Session()

    def close(self, session_id: str) -> None:
        self.closed.append(session_id)


def test_allowed_commands_only_from_kernel_specs(monkeypatch):
    spec = _fake_spec()
    monkeypatch.setattr(acp, "KNOWN_KERNELS", (spec,))
    allowed = allowed_commands()
    assert (sys.executable, "-c", "print('hello-install')") in allowed
    setup = KernelSetup(FakeManager(), publish=lambda *a: None)
    with pytest.raises(ValueError, match="清单"):
        setup._argv((sys.executable, "-c", "print('rm -rf /')"))


def test_install_streams_log_and_reports_login_required(monkeypatch):
    spec = _fake_spec()
    monkeypatch.setattr(acp, "KNOWN_KERNELS", (spec,))
    events: list[dict] = []
    manager = FakeManager(AcpError("auth_required (-32000): please login"))
    setup = KernelSetup(manager, publish=lambda kind, data: events.append({"kind": kind, **data}))
    result = setup.start_install("fake")
    assert result == {"kernel": "fake", "started": True}
    _wait_idle(setup)
    lines = [e["line"] for e in events if e.get("status") == "line"]
    assert "hello-install" in lines
    done = next(e for e in events if e.get("stage") == "done")
    assert done["ok"] is False and done["login_required"] is True
    assert all(e["kind"] == "agent_kernel" for e in events)
    assert manager.closed == []


def test_install_success_closes_test_session(monkeypatch):
    spec = _fake_spec()
    monkeypatch.setattr(acp, "KNOWN_KERNELS", (spec,))
    events: list[dict] = []
    manager = FakeManager()
    setup = KernelSetup(manager, publish=lambda kind, data: events.append({"kind": kind, **data}))
    setup.start_install("fake")
    _wait_idle(setup)
    done = next(e for e in events if e.get("stage") == "done")
    assert done["ok"] is True and done["login_required"] is False
    assert manager.closed == ["s1"]


def test_install_failure_stops_before_test(monkeypatch):
    spec = _fake_spec(
        install=((sys.executable, "-c", "import sys; print('boom'); sys.exit(3)"),),
    )
    monkeypatch.setattr(acp, "KNOWN_KERNELS", (spec,))
    events: list[dict] = []
    manager = FakeManager()
    setup = KernelSetup(manager, publish=lambda kind, data: events.append({"kind": kind, **data}))
    setup.start_install("fake")
    _wait_idle(setup)
    done = next(e for e in events if e.get("stage") == "done")
    assert done["ok"] is False and done["login_required"] is False and "boom" in done["message"]
    assert manager.closed == []


def test_manual_login_and_browser_login(monkeypatch):
    spec = _fake_spec()
    monkeypatch.setattr(acp, "KNOWN_KERNELS", (spec,))
    setup = KernelSetup(FakeManager(), publish=lambda *a: None)
    assert setup.start_login("fake") == {
        "kernel": "fake",
        "started": False,
        "manual": True,
        "hint": "请在终端登录",
    }
    browser = _fake_spec(
        login_kind="browser",
        login_command=(sys.executable, "-c", "print('login ok')"),
        login_status=(sys.executable, "-c", "print('Logged in as: tester')"),
        login_ok="Logged in as",
    )
    monkeypatch.setattr(acp, "KNOWN_KERNELS", (browser,))
    events: list[dict] = []
    setup = KernelSetup(
        FakeManager(), publish=lambda kind, data: events.append({"kind": kind, **data})
    )
    assert setup.start_login("fake")["started"] is True
    _wait_idle(setup)
    assert any(e.get("stage") == "login" and e.get("status") == "done" for e in events)
    assert setup.login_status(browser) is True
    not_logged = _fake_spec(
        id="notlogged",
        login_status=(sys.executable, "-c", "print('Not logged in')"),
        login_not_ok="Not logged in",
    )
    monkeypatch.setattr(acp, "KNOWN_KERNELS", (browser, not_logged))
    assert setup.login_status(not_logged) is False


def test_test_reports_missing_binary_and_unknown_kernel(monkeypatch):
    spec = _fake_spec(binary="gga-definitely-missing-binary")
    monkeypatch.setattr(acp, "KNOWN_KERNELS", (spec,))
    monkeypatch.setattr(
        "gg_agent.agent.kernel_setup.discover_kernels",
        lambda env: [{"id": "fake", "available": False}],
    )
    setup = KernelSetup(FakeManager(), publish=lambda *a: None)
    result = setup.test("fake")
    assert result["ok"] is False and result["login_required"] is False
    assert "还没检测到" in result["message"]
    with pytest.raises(ValueError, match="没有这个内核"):
        setup.test("nope")


def test_which_binary_falls_back_to_extra_dirs(tmp_path, monkeypatch):
    fake_home = tmp_path / "home"
    bin_dir = fake_home / ".local" / "bin"
    bin_dir.mkdir(parents=True)
    tool = bin_dir / "gga-tool"
    tool.write_text("#!/bin/sh\n", encoding="utf-8")
    tool.chmod(0o755)
    monkeypatch.setattr("gg_agent.agent.kernel_setup.Path.home", lambda: fake_home)
    monkeypatch.setattr("gg_agent.agent.kernel_setup.shutil.which", lambda name: None)
    assert which_binary("gga-tool") == str(tool)
    assert which_binary("gga-missing") is None
