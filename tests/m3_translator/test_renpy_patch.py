from __future__ import annotations

import io
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from zipfile import ZipFile

import pytest

from gg_agent import main
from gg_agent.m3_translator import renpy_cli
from gg_agent.m3_translator.renpy_patch import (
    LocalizationError,
    install,
    load_template,
    translate_plan,
)

SCRIPT = 'define e = Character("Eileen")\nlabel start:\n    e "Hello [player]!"\n    return\n'
TEMPLATE = """# game/script.rpy:3
translate template start_5432abcd:

    # e "Hello [player]!"
    # "Welcome!"
    e ""
    ""

translate template strings:

    # game/screens.rpy:20
    old "Start"
    new ""

    old "Preferences"
    new "Preferences"
"""
SOURCE = "game/tl/template/script.rpy"
ZH = {
    "Hello [player]!": "你好，[player]！",
    "Welcome!": "欢迎！",
    "Start": "开始",
    "Preferences": "设置",
}


@pytest.fixture
def project(tmp_path):
    source = tmp_path / SOURCE
    source.parent.mkdir(parents=True)
    source.write_text(TEMPLATE, encoding="utf-8")
    (tmp_path / "game/script.rpy").write_text(SCRIPT, encoding="utf-8")
    return tmp_path


def _translations(plan):
    return {unit.id: ZH[unit.text] for unit in plan.units}


def test_preview_and_install_through_cli(tmp_path, capsys, monkeypatch):
    archive = io.BytesIO()
    with ZipFile(archive, "w") as bundle:
        bundle.writestr(SOURCE, TEMPLATE)
        bundle.writestr("game/script.rpy", SCRIPT)
    body = archive.getvalue()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    def cli(*args):
        assert main(list(map(str, args))) == 0
        return json.loads(capsys.readouterr().out)

    workspace = tmp_path / "workspace"
    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            url = f"http://127.0.0.1:{server.server_port}/game.zip"
            pipeline = cli("pipeline", workspace, url, "demo")
            flags = ["--renpy-localize", "template", "zh_hans", "test-model"]
            monkeypatch.setattr(
                renpy_cli,
                "_ollama_batch",
                lambda model, target, guidance, batch: {unit.id: ZH[unit.text] for unit in batch},
            )
            localized = cli("pipeline", workspace, url, "translated", *flags)
            monkeypatch.setattr(renpy_cli, "_ollama_batch", lambda *args: {})
            assert main(["pipeline", str(workspace), url, "failed", *flags]) == 2
            failed = json.loads(capsys.readouterr().out)
        finally:
            server.shutdown()
            worker.join(timeout=5)
    assert pipeline["ok"]
    assert localized["ok"] and localized["localization"]["language"] == "gga_zh_hans"
    patch = workspace / "games/translated/game/tl/gga_zh_hans/localization.rpy"
    assert '    new "设置"' in patch.read_text(encoding="utf-8")
    assert not failed["ok"] and failed["stage"] == "localization"
    original = workspace / "games/failed/game"
    assert (original / "script.rpy").read_text(encoding="utf-8") == SCRIPT
    assert not (original / "tl/gga_zh_hans").exists()
    game = workspace / "games" / "demo"
    args = ("renpy-localize", game, "template")
    units = cli(*args, "zh_hans")["units"]
    assert [unit["text"] for unit in units] == list(ZH)
    assert not (game / "game/tl/gga_zh_hans").exists()
    translations = tmp_path / "zh.json"
    translations.write_text(
        json.dumps({unit["id"]: ZH[unit["text"]] for unit in units}), encoding="utf-8"
    )
    result = cli(*args, "zh_hans", "--translations", translations, "--apply")
    assert result["language"] == "gga_zh_hans"
    patch = game / "game/tl/gga_zh_hans/localization.rpy"
    text = patch.read_text(encoding="utf-8")
    assert '    e "你好，[player]！"' in text
    assert '    new "开始"' in text
    assert '    new "设置"' in text
    english = tmp_path / "en.json"
    english.write_text(json.dumps({unit["id"]: unit["text"] for unit in units}), encoding="utf-8")
    cli(*args, "en", "--translations", english, "--apply")
    assert (game / "game/tl/gga_en/localization.rpy").exists()
    assert patch.read_text(encoding="utf-8") == text
    assert (game / "game/script.rpy").read_text(encoding="utf-8") == SCRIPT
    assert (game / SOURCE).read_text(encoding="utf-8") == TEMPLATE


def test_local_model_transport_and_validation(project, monkeypatch):
    def open_connection(host, port, *, timeout):
        assert (host, port, timeout) == ("127.0.0.1", 11434, 120)

        class Connection:
            def request(self, method, path, body, headers):
                assert (method, path) == ("POST", "/api/chat")
                req = json.loads(body)
                assert req["model"] == "test-model"
                assert req["stream"] is False
                assert "保留敬称" in req["messages"][0]["content"]
                units = json.loads(req["messages"][1]["content"])
                assert req["format"]["required"] == [unit["id"] for unit in units]
                self.translations = {unit["id"]: ZH[unit["text"]] for unit in units}

            def getresponse(self):
                response = io.BytesIO(
                    json.dumps({"message": {"content": json.dumps(self.translations)}}).encode()
                )
                response.status = 200
                return response

            def close(self):
                pass

        return Connection()

    monkeypatch.setattr(renpy_cli.http.client, "HTTPConnection", open_connection)
    args = ["--model", "test-model", "--guidance", "保留敬称", "--apply"]
    assert renpy_cli.run([str(project), "template", "zh_hans", *args]) == 0
    assert (project / "game/tl/gga_zh_hans/localization.rpy").is_file()


def test_batch_failure_does_not_install_partial_patch(project, monkeypatch):
    entries = "".join(f'    old "Menu {i}"\n    new ""\n' for i in range(25))
    (project / SOURCE).write_text("translate template strings:\n" + entries, encoding="utf-8")
    batches = []

    def translate(model, target, guidance, units):
        batches.append(len(units))
        if len(batches) == 2:
            return {}
        return {unit.id: "菜单" for unit in units}

    monkeypatch.setattr(renpy_cli, "_ollama_batch", translate)
    args = [str(project), "template", "zh_hans", "--model", "test-model", "--apply"]
    assert renpy_cli.run(args) == 2
    assert batches == [24, 1]
    assert not (project / "game/tl/gga_zh_hans").exists()


def test_missing_model_items_and_invalid_controls_do_not_install(project):
    plan = load_template(project, "template")
    with pytest.raises(LocalizationError, match="当前批次"):
        translate_plan(plan, lambda _: {})
    for bad in ("你好", "你好，[player]！[other]", "你好，[player]！{"):
        translations = _translations(plan)
        translations[plan.units[0].id] = bad
        with pytest.raises(LocalizationError, match="占位符"):
            install(plan, "zh_hans", translations)
    assert not (project / "game/tl/gga_zh_hans").exists()


def test_template_change_rejected_and_existing_patch_not_overwritten(project, monkeypatch):
    plan = load_template(project, "template")
    (project / SOURCE).write_text(TEMPLATE + "# changed\n", encoding="utf-8")
    with pytest.raises(LocalizationError, match="发生变化"):
        install(plan, "zh_hans", _translations(plan))
    assert not (project / "game/tl/gga_zh_hans").exists()
    plan = load_template(project, "template")
    patch = install(plan, "zh_hans", _translations(plan))
    original = patch.read_bytes()
    with pytest.raises(LocalizationError, match="拒绝覆盖"):
        install(plan, "zh_hans", _translations(plan))
    assert patch.read_bytes() == original

    def unexpected_model(*args):
        pytest.fail("已有补丁时不应调用模型")

    monkeypatch.setattr(renpy_cli, "_ollama_batch", unexpected_model)
    args = [str(project), "template", "zh_hans", "--model", "test-model", "--apply"]
    assert renpy_cli.run(args) == 2


def test_multiple_string_blocks_in_same_file_have_distinct_ids(project):
    source = project / SOURCE
    source.write_text(
        TEMPLATE.replace(
            '    old "Preferences"', 'translate template strings:\n    old "Preferences"'
        ),
        encoding="utf-8",
    )
    plan = load_template(project, "template")
    assert len({unit.id for unit in plan.units}) == len(plan.units) == 4
    text = install(plan, "zh_hans", _translations(plan)).read_text(encoding="utf-8")
    assert 'old "Start"\n    new "开始"' in text
    assert 'old "Preferences"\n    new "设置"' in text


def test_unsupported_template_statements_are_rejected(project):
    (project / SOURCE).write_text(
        TEMPLATE.replace('    e ""', '    jump "other"'), encoding="utf-8"
    )
    with pytest.raises(LocalizationError, match="不支持"):
        load_template(project, "template")


def test_patch_becomes_default_language_on_first_launch(project):
    """首次启动（还没存过偏好）默认用补丁语言；游戏自己设了 config.default_language 时不覆盖。"""
    plan = load_template(project, "template")
    text = install(plan, "zh_hans", _translations(plan)).read_text(encoding="utf-8")
    assert (
        '    if config.default_language is None:\n        config.default_language = "gga_zh_hans"'
        in text
    )
    assert text.index("config.default_language") < text.index("translate gga_zh_hans")


def test_say_statement_attributes_are_kept(project):
    """官方模板的原台词会带语句属性（The Question 模板里有 nointeract），补丁必须原样带回。"""
    (project / SOURCE).write_text(
        TEMPLATE.replace(
            '    # "Welcome!"',
            '    # e "Say \\"hi\\"." nointeract id "d8675b12"',
        ).replace('    ""', '    e "" nointeract id "d8675b12"'),
        encoding="utf-8",
    )
    plan = load_template(project, "template")
    assert [(unit.speaker, unit.text) for unit in plan.units[1:2]] == [("e", 'Say "hi".')]
    translations = {unit.id: ZH.get(unit.text, "说“你好”。") for unit in plan.units}
    text = install(plan, "zh_hans", translations).read_text(encoding="utf-8")
    assert '    e "说“你好”。" nointeract id "d8675b12"\n' in text


def test_say_statement_attributes_must_match_comment(project):
    """属性以注释里的原台词为准；空翻译行的属性和它对不上就拒绝。"""
    for comment, line in (
        ('    # e "Hello [player]!" nointeract', '    e ""'),
        ('    # e "Hello [player]!"', '    e "" nointeract'),
    ):
        (project / SOURCE).write_text(
            TEMPLATE.replace('    # e "Hello [player]!"', comment).replace('    e ""', line),
            encoding="utf-8",
        )
        with pytest.raises(LocalizationError, match="不支持"):
            load_template(project, "template")


def test_rejects_linked_template_and_path_components(project, tmp_path):
    external = tmp_path / "original.rpy"
    external.write_text(TEMPLATE, encoding="utf-8")
    target = (project / SOURCE).with_name("linked.rpy")
    try:
        target.symlink_to(external)
    except OSError:
        pytest.skip("环境不允许创建符号链接")
    with pytest.raises(LocalizationError, match="不是普通文件"):
        load_template(project, "template")
    with pytest.raises(LocalizationError, match="标识无效"):
        load_template(project, "../template")


def _snapshot(root):
    return {
        str(p.relative_to(root)).replace("\\", "/"): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def test_install_writes_autolang_and_never_touches_original_files(project):
    """启动即中文：补丁目录附带 000gga_autolang.rpy，内容把启动语言钉到补丁；
    原文件零改动，新增文件全部落在全新的 gga_ 目录里。"""
    plan = load_template(project, "template")
    before = _snapshot(project)
    patch = install(plan, "zh_hans", _translations(plan))
    autolang = patch.parent / "000gga_autolang.rpy"
    assert autolang.is_file()
    assert autolang.read_text(encoding="utf-8") == (
        '# GG-Agent auto language switch\n\ninit python:\n    config.language = "gga_zh_hans"\n'
    )
    after = _snapshot(project)
    for path, data in before.items():
        assert after[path] == data, path
    added = set(after) - set(before)
    assert added
    assert all(p.startswith("game/tl/gga_zh_hans/") for p in added)


def test_install_auto_language_off_skips_autolang(project):
    """开关关掉就不生成：不要自动切语言的用户拿到的是纯补丁目录。"""
    plan = load_template(project, "template")
    patch = install(plan, "zh_hans", _translations(plan), auto_language=False)
    assert patch.is_file()
    assert not (patch.parent / "000gga_autolang.rpy").exists()
    assert [p.name for p in patch.parent.iterdir()] == ["localization.rpy"]


def test_existing_autolang_file_blocks_install(project):
    """拒绝覆盖红线对 autolang 文件同样成立：目录已存在就整包拒绝，
    用户自己的同名文件一个字节都不动。"""
    existing = project / "game/tl/gga_zh_hans"
    existing.mkdir(parents=True)
    own = existing / "000gga_autolang.rpy"
    own.write_text("用户自己的开关", encoding="utf-8")
    plan = load_template(project, "template")
    with pytest.raises(LocalizationError, match="拒绝覆盖"):
        install(plan, "zh_hans", _translations(plan))
    assert own.read_text(encoding="utf-8") == "用户自己的开关"
    assert not (existing / "localization.rpy").exists()
