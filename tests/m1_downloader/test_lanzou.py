"""蓝奏云解析的单元测试：只测纯文本解析，不联网（页面样例是按结构手写的最小片段）。"""

import pytest

from gg_agent.m1_downloader import lanzou as lz


def test_parse_file_link_with_pwd_in_text():
    link = lz.parse_lanzou_link("资源 https://wwbou.lanzouq.com/i0zxZ3d30m8f 密码：fosv 快下")
    assert link.kind == "file"
    assert link.url == "https://wwbou.lanzouq.com/i0zxZ3d30m8f"
    assert link.pwd == "fosv"


def test_parse_folder_link_without_pwd():
    link = lz.parse_lanzou_link("https://www.lanzoui.com/b053xt4vg/")
    assert link.kind == "folder"
    assert link.pwd == ""


def test_parse_pwd_in_query_and_other_domains():
    link = lz.parse_lanzou_link("https://xx.lanzn.com/iAbc123?pwd=ab12")
    assert link.pwd == "ab12" and link.url == "https://xx.lanzn.com/iAbc123"
    assert lz.parse_lanzou_link("https://a.lanpw.com/tp/xyz123")


def test_not_lanzou_returns_none():
    assert lz.parse_lanzou_link("https://example.com/b053xt4vg") is None
    assert lz.parse_lanzou_link("") is None


def test_youxian_is_called_out():
    with pytest.raises(lz.LanzouError, match="优享"):
        lz.parse_lanzou_link("https://www.ilanzou.com/s/abcd")


def test_acw_sc_v2_known_vector():
    # 40 位十六进制，输出同样 40 位，且对同一输入稳定
    out = lz.acw_sc_v2("0123456789abcdef0123456789abcdef01234567")
    assert len(out) == 40 and out == lz.acw_sc_v2("0123456789abcdef0123456789abcdef01234567")
    with pytest.raises(lz.LanzouError):
        lz.acw_sc_v2("zzz")


def test_captcha_detected():
    assert lz.is_captcha_page("<script src=//o.alicdn.com/x/AliyunCaptcha.js>")
    assert not lz.is_captcha_page("<html>正常页面</html>")


NEW_PAGE = """
<html><script>
// $.ajax({url:'/ajaxm.php?file=999'})  诱饵
var skdklds = 'SIGN_VALUE';
$.ajax({type:'post', url:'/ajaxm.php?file=1234567',
  data:{'action':'downprocess','sign':skdklds,'p':pwd}});
</script><input id="pwd"></html>
"""


def test_parse_new_page_picks_real_endpoint_and_sign():
    info = lz.parse_file_page(NEW_PAGE)
    assert info["mode"] == "new"
    assert info["endpoint"] == "/ajaxm.php?file=1234567"
    assert info["sign"] == "SIGN_VALUE"
    assert info["needs_pwd"] is True


OLD_PAGE = """
<title>测试文件.7z - 蓝奏云</title>
<script>var fid = 4321;</script>
<iframe src="/fn?abcdefg"></iframe>
"""


def test_parse_old_page_and_frame():
    info = lz.parse_file_page(OLD_PAGE)
    assert info["mode"] == "old" and info["file_id"] == "4321"
    assert info["title"] == "测试文件.7z"
    frame = lz.parse_old_frame(
        "var wp_sign = 'S1'; var ajaxdata = 'D1'; "
        "var domain1 = 'https://x.lanzouo.com/ajaxfile.php?file=4321';"
    )
    assert frame["sign"] == "S1" and frame["ajaxdata"] == "D1"
    assert frame["endpoint"] == "https://x.lanzouo.com/ajaxfile.php?file=4321"


def test_parse_file_page_unknown_structure():
    with pytest.raises(lz.LanzouError, match="下载入口"):
        lz.parse_file_page("<html>文件取消分享了</html>")


FOLDER_PAGE = """
<script>
var pgs = 1; var t1 = '1700000000'; var k1 = 'KEYVAL';
$.ajax({type:'post', url:'/filemoreajax.php?file=777',
  data:{'lx':2,'fid':777,'uid':'u1','pg':pgs,'rep':'0','t':t1,'k':k1,'up':1,'ls':1,'pwd':pwd}});
</script><div id="pwd"></div><input id="pwd">
"""


def test_parse_folder_page():
    info = lz.parse_folder_page(FOLDER_PAGE)
    assert info["endpoint"] == "/filemoreajax.php?file=777"
    assert info["payload"]["t"] == "1700000000" and info["payload"]["k"] == "KEYVAL"
    assert info["payload"]["lx"] == "2" and info["needs_pwd"] is True


def test_folder_rows_skip_subfolders_and_duplicates():
    rows = [
        {"id": "iaaa", "name_all": "a.7z", "size": "10 M", "t": "0"},
        {"id": "iaaa", "name_all": "a.7z", "size": "10 M"},
        {"id": "ibbb", "name_all": "b.7z", "size": "1 K"},
        {"id": "-1", "name_all": "无"},
        {"id": "ifolder", "name_all": "子文件夹", "t": "1"},
        {"id": "../evil", "name_all": "x"},
    ]
    files = lz.parse_folder_rows(rows, "https://www.lanzoum.com/b053xt4vg")
    assert [f.name for f in files] == ["a.7z", "b.7z"]
    assert files[0].url == "https://www.lanzoum.com/iaaa"
