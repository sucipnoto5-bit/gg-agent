"""对外错误码契约（issue #93 G5「错误码断言收拢」）。

三层，互补：
1. 信封形状（真 HTTP）：打几条零前置的 4xx，钉住 GUI 依赖的
   ``{"error": {"code", "message", "details"}}`` 形状与 status↔code 对应。
2. 错误码快照（纯源码扫描）：server.py 里所有静态 code 与下方清单逐字比对。
   新增/改名/删掉 code 都要在这个 PR 里显式改一行，评审看得见。
3. 业务测试的统一入口：``assert_error(status, data, code)`` 与
   ``assert_job_error(job, code)``。搬运表 8 条里的 code 断言都改成调它们，
   原业务测试不再各自拼 ``data["error"]["code"] == ...``。

业务语义（取消/重试/密码/翻译结果/云确认）仍留在原业务测试里；这里只管
「对外承诺的 code 长什么样、叫什么」。各业务测试里的 code 断言按
《G5 错误码断言搬运表》逐条收拢上来，避免同一个 code 到处只测一半。

注：本文件含 G4+G5 补丁新增的 clipboard_no_backend_enabled；
若先于该补丁落地，把下方 ENVELOPE_CASES 里那一条删掉、快照里也删掉它。
"""

import json
import re
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from gg_agent import server as server_mod
from gg_agent.core.crypto import FakeCrypto
from gg_agent.server import make_server

TOK = "t" * 24

# 快照：顺序无关（比较用 sorted(set(...))），但必须与 server.py 一致。
API_ERROR_CODES = [
    "agent_kernel_unavailable",
    "agent_model_rejected",
    "agent_permission_stale",
    "agent_prompt_rejected",
    "agent_session_not_found",
    "already_remembered",
    "already_shared",
    "archive_gone",
    "aria2_not_configured",
    "backend_disabled",
    "body_too_large",
    "clipboard_cloud_confirm_required",
    "clipboard_no_backend_enabled",
    "confirmation_invalid",
    "confirmation_required",
    "cooldown",
    "invalid_action",
    "invalid_action_plan",
    "crypto_unavailable",
    "deploy_conflict",
    "disk_full",
    "download_unreachable",
    "entry_unreadable",
    "extracted_exists",
    "game_exe_missing",
    "game_name_ambiguous",
    "game_not_found",
    "insufficient_vram",
    "internal",
    "invalid_after_seq",
    "invalid_args",
    "invalid_backend_kind",
    "invalid_backends",
    "invalid_chain",
    "invalid_changes",
    "invalid_checklist",
    "invalid_config",
    "invalid_cover",
    "invalid_error_text",
    "invalid_exclude_tools",
    "invalid_exe",
    "invalid_filter",
    "invalid_game",
    "invalid_game_name",
    "invalid_glossary",
    "invalid_items",
    "invalid_json",
    "invalid_kernel",
    "invalid_label",
    "invalid_launch_options",
    "invalid_launch_profile",
    "invalid_link",
    "invalid_mcp_toggle",
    "invalid_model_id",
    "invalid_note",
    "invalid_option_id",
    "invalid_outcome",
    "invalid_password",
    "invalid_patch",
    "invalid_path",
    "invalid_paths",
    "invalid_port",
    "invalid_prompt",
    "invalid_qr",
    "invalid_repair",
    "invalid_request_id",
    "invalid_run_as_admin",
    "invalid_save",
    "invalid_sha256",
    "invalid_site_pattern",
    "invalid_target_path",
    "invalid_targets",
    "invalid_text",
    "invalid_title",
    "invalid_tool",
    "invalid_wait_seconds",
    "invalid_workspace_path",
    "invalid_zone",
    "job_not_cancellable",
    "job_not_retryable",
    "localization_search_not_configured",
    "luna_not_configured",
    "luna_userconfig_missing",
    "method_not_allowed",
    "model_already_installed",
    "no_link_found",
    "no_main_exe",
    "no_offer",
    "no_translate_template",
    "not_configured",
    "not_found",
    "ollama_not_installed",
    "ollama_unreachable",
    "open_location_failed",
    "pan_engine_error",
    "pan_engine_not_configured",
    "pan_no_share",
    "password_required",
    "path_outside_workspace",
    "permanent_ack_required",
    "pipeline_completed",
    "pipeline_not_found",
    "pipeline_not_running",
    "pipeline_running",
    "plan_already_executed",
    "plan_not_found",
    "plan_params_invalid",
    "provider_not_qr",
    "pull_failed",
    "pull_timeout",
    "quarantine_entry_not_found",
    "quarantine_not_deployable",
    "repair_plan_stale",
    "rollback_failed",
    "restore_conflict",
    "restore_failed",
    "retain_days_fixed",
    "retry_unsupported",
    "safety_blocked",
    "safety_error",
    "save_restore_failed",
    "save_target_unregistered",
    "share_failed",
    "spec_missing",
    "telegram_login_required",
    "telegram_resolve_failed",
    "template_ambiguous",
    "test_failed",
    "unauthorized",
    "uninstall_refused",
    "unknown_kernel",
    "unknown_mcp_server",
    "unknown_model",
    "unknown_zone",
    "volumes_missing",
    "write_failed",
    "workspace_busy",
    "workspace_changed",
    "workspace_init_failed",
    "workspace_not_configured",
    "workspace_switching",
]


# code → 对外承诺的 HTTP 状态。只有要用 assert_error 的码需要登记；
# 没登记却调用 assert_error 会直接炸，逼着「新码先定状态再写断言」。
CODE_STATUS = {
    "no_backend_enabled": 409,
    "backend_disabled": 409,
    "clipboard_no_backend_enabled": 409,
    "clipboard_cloud_confirm_required": 409,
    "invalid_count": 422,
    "invalid_filter": 422,
    "invalid_backend_kind": 422,
    "invalid_chain": 422,
    "invalid_glossary": 422,
    "invalid_target": 422,
    "no_translate_template": 404,
    "path_outside_workspace": 422,
    "not_found": 404,
    "method_not_allowed": 405,
    "invalid_title": 422,
    "template_ambiguous": 422,
    "pipeline_running": 409,
    "pipeline_completed": 409,
    "pipeline_not_found": 404,
    "pipeline_not_running": 409,
    "password_required": 422,
    "retry_unsupported": 422,
    "job_not_cancellable": 409,
    "job_not_retryable": 409,
}

# 任务快照 job["error"]["code"] 与 HTTP 码是同一套命名：任务函数里抛的 ApiError
# 原样落库（download_unreachable 由 _bad 造出 422 但只被任务线程接住，不走 HTTP 信封；
# password_required、safety_blocked 两边都出现）。这两个只在任务快照里出现：
JOB_SNAPSHOT_ONLY_CODES = ("interrupted", "job_failed")


def assert_error(status: int, body: object, code: str) -> dict:
    """HTTP 错误信封的唯一断言入口：形状、code、status 一次查完。"""
    assert isinstance(body, dict) and set(body) == {"error"}, body
    err = body["error"]
    assert isinstance(err, dict) and set(err) == {"code", "message", "details"}, err
    assert err["code"] == code, err
    assert isinstance(err["message"], str) and err["message"].strip()
    assert "Traceback" not in err["message"]
    assert isinstance(err["details"], dict)
    expected = CODE_STATUS.get(code)
    assert expected is not None, f"CODE_STATUS 没登记 {code}：先定它对外承诺哪个 HTTP 状态"
    assert status == expected, f"{code} 应为 {expected}，实得 {status}"
    return err


def assert_job_error(job: dict, code: str, status: str = "failed") -> dict:
    """任务快照里的 job["error"]（不是 HTTP 信封）：状态、code、message。"""
    assert job["status"] == status, job
    err = job["error"]
    assert isinstance(err, dict) and err["code"] == code, err
    assert isinstance(err.get("message"), str) and err["message"].strip()
    return err


def _call(port, method, path, body=None):
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={"X-GG-Token": TOK, "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


@pytest.fixture(scope="module")
def fresh_server(tmp_path_factory):
    """空工作区、零后端：只测「没东西时怎么拒绝」。"""
    srv, _ = make_server(
        token=TOK, workspace=tmp_path_factory.mktemp("contract"), pan_cmd=[], crypto=FakeCrypto()
    )
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_address[1]
    srv.shutdown()


# (名字, method, path, body, 期望 HTTP, 期望 code)
ENVELOPE_CASES = [
    (
        "没启用翻译后端就翻译",
        "POST",
        "/api/translate",
        {"text": "こんにちは"},
        409,
        "no_backend_enabled",
    ),
    (
        "剪贴板起监听但一个后端都没启用",
        "POST",
        "/api/translate/clipboard/start",
        {},
        409,
        "clipboard_no_backend_enabled",
    ),
    ("任务筛选参数乱写", "GET", "/api/jobs?status=bogus", None, 422, "invalid_filter"),
    ("取消不存在的任务", "POST", "/api/jobs/deadbeef00/cancel", {}, 404, "not_found"),
    ("对 cancel 端点发 GET", "GET", "/api/jobs/deadbeef00/cancel", None, 405, "method_not_allowed"),
    ("没这个端点", "GET", "/api/no-such-endpoint", None, 404, "not_found"),
    ("VNDB 标题是空白", "POST", "/api/vndb/match", {"title": "  "}, 422, "invalid_title"),
]


@pytest.mark.parametrize(
    "method,path,body,status,code",
    [pytest.param(c[1], c[2], c[3], c[4], c[5], id=c[0]) for c in ENVELOPE_CASES],
)
def test_error_envelope_shape(fresh_server, method, path, body, status, code):
    got_status, raw = _call(fresh_server, method, path, body)
    assert got_status == status, raw
    assert_error(got_status, json.loads(raw), code)


def test_error_codes_are_snake_case_ascii():
    for code in API_ERROR_CODES:
        assert re.fullmatch(r"[a-z][a-z0-9_]*", code), code
    assert len(API_ERROR_CODES) == len(set(API_ERROR_CODES)), "清单里有重复 code"


def test_error_code_snapshot_matches_server_source():
    """server.py 里每个静态 code 都进清单；清单里每个 code 都在源码里。"""
    src = Path(server_mod.__file__).read_text(encoding="utf-8")
    found = set(
        re.findall(
            r'(?:ApiError\(\s*(?:\d+|[A-Za-z_][\w.]*)\s*,\s*|_bad\(\s*)"([a-z][a-z0-9_]*)"',
            src,
        )
    )
    pinned = set(API_ERROR_CODES)
    added, removed = sorted(found - pinned), sorted(pinned - found)
    assert not added, f"源码有、清单没有（新增 code 请补进清单）：{added}"
    assert not removed, f"清单有、源码没有（删了的 code 请从清单删掉）：{removed}"


def test_code_status_table_covers_every_envelope_case():
    """ENVELOPE_CASES 里每个 code 都在 CODE_STATUS 里，且写的状态跟表一致。"""
    for _name, _method, _path, _body, status, code in ENVELOPE_CASES:
        assert CODE_STATUS.get(code) == status, code


def test_job_snapshot_only_codes_stay_out_of_http_table():
    for code in JOB_SNAPSHOT_ONLY_CODES:
        assert code not in API_ERROR_CODES and code not in CODE_STATUS, code


def test_assert_error_rejects_wrong_shape_and_wrong_status():
    good = {"error": {"code": "not_found", "message": "没有这个端点", "details": {}}}
    assert_error(404, good, "not_found")
    with pytest.raises(AssertionError):
        assert_error(409, good, "not_found")  # 状态与 CODE_STATUS 不符
    with pytest.raises(AssertionError):
        assert_error(404, {"error": {"code": "not_found", "message": "x"}}, "not_found")
    with pytest.raises(AssertionError):
        assert_error(404, {"error": good["error"], "extra": 1}, "not_found")
    with pytest.raises(AssertionError):
        assert_error(
            418,
            {"error": {"code": "i_am_a_teapot", "message": "x", "details": {}}},
            "i_am_a_teapot",
        )
