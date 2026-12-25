"""蓝奏云分享链接解析（#165，免登录贴链接类，只用标准库）。

做三件事：
1. 从一段文字里认出蓝奏云分享链接和提取码（文件 / 文件夹两种）；
2. 解析成下载直链（新版 ajaxm 页、旧版 iframe /fn 页都支持，带密码的也支持），
   文件夹先列出里面的文件再逐个解析；
3. 出问题时给人话和下一步：需要提取码、触发了滑动验证、直链过期等。

边界（写给维护者）：
- 本模块只解析，不下载；下载交给现有直链下载（带 USER_AGENT 和 Referer）。
- 站点自己的 acw_sc__v2 小挑战本地算；阿里云 ESA 的滑动验证码**不绕过**，
  识别出来就如实报错，让用户在浏览器里打开链接验证后再试。
- 蓝奏云优享（ilanzou.com）是另一套系统，这里不支持，识别时直接说明。
- 非官方接口，站点随时可能改字段，失效时按错误提示排查。
- 解析思路参考了 Apache-2.0 的 kuankqaq/lanzou-resolver，代码为自研重写。
"""

from __future__ import annotations

import gzip
import http.cookiejar
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from dataclasses import dataclass

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36"
)

# acw_sc__v2 小挑战：把 arg1 按固定表重排后与固定密钥逐字节异或
_ACW_ORDER = (
    0x0F, 0x23, 0x1D, 0x18, 0x21, 0x10, 0x01, 0x26, 0x0A, 0x09,
    0x13, 0x1F, 0x28, 0x1B, 0x16, 0x17, 0x19, 0x0D, 0x06, 0x0B,
    0x27, 0x12, 0x14, 0x08, 0x0E, 0x15, 0x20, 0x1A, 0x02, 0x1E,
    0x07, 0x04, 0x11, 0x05, 0x03, 0x1C, 0x22, 0x25, 0x0C, 0x24,
)  # fmt: skip
_ACW_KEY = "3000176000856006061501533003690027800375"

_HOST = r"(?:[\w-]+\.)*(?:lanzou[a-z]?|lanzn|lanpw)\.(?:com|cn)"
_LINK = re.compile(rf"https?://{_HOST}/[^\s\"'<>，。）)]+", re.IGNORECASE)
_YOUXIAN = re.compile(r"https?://(?:[\w-]+\.)*ilanzou\.com/\S*", re.IGNORECASE)
_PWD = re.compile(
    r"(?:提取码|访问码|密码|pwd|passwd|password)\s*[:：=是 ]*\s*([A-Za-z0-9]{3,8})",
    re.IGNORECASE,
)


class LanzouError(RuntimeError):
    """带人话和下一步的错误。"""


class LanzouNeedPassword(LanzouError):
    pass


class LanzouCaptcha(LanzouError):
    pass


@dataclass
class LanzouLink:
    url: str
    kind: str  # file | folder
    pwd: str = ""


@dataclass
class LanzouFile:
    name: str
    size: str
    url: str


@dataclass
class Resolved:
    filename: str
    direct_url: str
    referer: str
    user_agent: str = USER_AGENT


# ---------------------------------------------------------------- 纯文本解析


def parse_lanzou_link(text: str) -> LanzouLink | None:
    """从一段文字里找第一条蓝奏云链接，顺带找提取码。没有返回 None。"""
    text = text or ""
    if _YOUXIAN.search(text) and not _LINK.search(text):
        raise LanzouError(
            "这是蓝奏云优享（ilanzou.com）的链接，暂不支持，请换普通蓝奏云链接或手动下载。"
        )
    m = _LINK.search(text)
    if not m:
        return None
    url = m.group(0).rstrip(".,;")
    parts = urllib.parse.urlsplit(url)
    first = parts.path.strip("/").split("/")[0] if parts.path.strip("/") else ""
    # b 开头是文件夹分享（如 /b053xt4vg），其余（/i...、/tp/...、纯字母数字）是单文件
    kind = "folder" if re.fullmatch(r"b[0-9a-z]{5,}", first, re.IGNORECASE) else "file"
    pwd = (urllib.parse.parse_qs(parts.query).get("pwd") or [""])[0]
    if not pwd:
        rest = text[m.end() :] + " " + text[: m.start()]
        hit = _PWD.search(rest)
        pwd = hit.group(1) if hit else ""
    return LanzouLink(url=url.split("?")[0], kind=kind, pwd=pwd)


def acw_sc_v2(arg1: str) -> str:
    if not re.fullmatch(r"[0-9A-Fa-f]{40}", arg1 or ""):
        raise LanzouError("蓝奏云的防护页面格式变了（arg1 异常），请反馈给维护者。")
    mixed = "".join(arg1[i - 1] for i in _ACW_ORDER)
    return "".join(
        f"{int(mixed[i : i + 2], 16) ^ int(_ACW_KEY[i : i + 2], 16):02x}" for i in range(0, 40, 2)
    )


def is_captcha_page(html: str) -> bool:
    return "AliyunCaptcha" in html or "滑动验证页面" in html or "CF_APP_WAF" in html


def _strip_js_comments(html: str) -> str:
    """去掉 JS 注释里的诱饵接口，保留引号里的内容。"""
    return re.sub(
        r"(['\"])(?:\\.|(?!\1)[^\\])*?\1|/\*.*?\*/|//[^\r\n]*",
        lambda m: m.group(0) if m.group(1) else "",
        html,
        flags=re.DOTALL,
    )


def _last_var(script: str, name: str, before: int | None = None) -> str:
    found = re.findall(rf"\bvar\s+{re.escape(name)}\s*=\s*['\"]([^'\"]*)['\"]", script[:before])
    return found[-1] if found else ""


def parse_file_page(html: str) -> dict:
    """单文件分享页 -> {'mode': 'new'|'old', ...}，需要的参数都在里面。"""
    needs_pwd = 'id="pwd"' in html or "passwddiv" in html
    script = _strip_js_comments(html)
    api = re.search(
        r"\burl\s*:\s*['\"]((?:https?://[^/'\"]+)?/ajax(?:m|file)\.php\?file=\d+)['\"]", script
    )
    sign = re.search(r"['\"]sign['\"]\s*:\s*(?:['\"]([^'\"]+)['\"]|([A-Za-z_$][\w$]*))", script)
    if api and sign:
        value = sign.group(1) or _last_var(script, sign.group(2), sign.start())
        if not value:
            raise LanzouError("蓝奏云页面里找不到签名（sign），站点可能改版了，请反馈给维护者。")
        return {"mode": "new", "endpoint": api.group(1), "sign": value, "needs_pwd": needs_pwd}
    iframe = re.search(r"iframe[^>]*src=['\"](/fn\?[^'\"]+)", html)
    fid = re.search(r"var\s+fid\s*=\s*(\d+)", html)
    if iframe and fid:
        title = re.search(r"<title>([^<]+?)\s*[_-]\s*蓝奏云", html)
        return {
            "mode": "old",
            "iframe": iframe.group(1),
            "file_id": fid.group(1),
            "title": title.group(1).strip() if title else "",
            "needs_pwd": False,
        }
    raise LanzouError("蓝奏云页面里没找到下载入口，链接可能已失效或被取消分享。")


def parse_old_frame(html: str) -> dict:
    sign = _last_var(html, "wp_sign")
    if not sign:
        raise LanzouError("蓝奏云旧版下载页里找不到签名，请反馈给维护者。")
    data = _last_var(html, "ajaxdata")
    api = re.search(
        r"\bvar\s+domain1\s*=\s*['\"](https?://[^'\"]+/ajaxfile\.php\?file=\d+)['\"]", html
    )
    return {"sign": sign, "ajaxdata": data, "endpoint": api.group(1) if api else ""}


def parse_folder_page(html: str) -> dict:
    """文件夹分享页 -> {'endpoint', 'payload', 'needs_pwd'}（payload 不含 pwd 和页码）。"""
    script = _strip_js_comments(html)
    endpoint = re.search(r"['\"](/filemoreajax\.php\?file=\d+)['\"]", script)
    block = re.search(r"\bdata\s*:\s*\{(.*?)\}", script, re.S)
    if not endpoint or not block:
        raise LanzouError("蓝奏云文件夹页面里没找到文件列表接口，链接可能失效或站点改版。")
    variables = dict(re.findall(r"\bvar\s+([\w$]+)\s*=\s*['\"]([^'\"]*)['\"]", script))
    payload: dict[str, str] = {}
    for key, raw in re.findall(r"['\"](\w+)['\"]\s*:\s*([^,}\r\n]+)", block.group(1)):
        raw = raw.strip()
        if raw[:1] in ("'", '"'):
            payload[key] = raw[1:-1]
        elif raw.isdigit():
            payload[key] = raw
        elif raw in variables:
            payload[key] = variables[raw]
    return {
        "endpoint": endpoint.group(1),
        "payload": payload,
        "needs_pwd": 'id="pwd"' in html or "passwddiv" in html,
    }


def parse_folder_rows(rows: list, base_url: str) -> list[LanzouFile]:
    out: list[LanzouFile] = []
    seen: set[str] = set()
    for row in rows:
        fid = str(row.get("id", ""))
        if str(row.get("t", "0")) == "1" or fid in ("", "-1"):
            continue  # 子文件夹和占位项
        if not re.fullmatch(r"[\w-]+", fid) or fid in seen:
            continue
        seen.add(fid)
        out.append(
            LanzouFile(
                name=row.get("name_all") or fid,
                size=str(row.get("size", "")),
                url=urllib.parse.urljoin(base_url, "/" + fid),
            )
        )
    return out


# ---------------------------------------------------------------- 联网部分


class LanzouClient:
    def __init__(self, timeout: float = 30.0) -> None:
        self.timeout = timeout
        self.cookies = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.cookies))

    def _open(self, url, *, data=None, referer=None, ajax=False, ua=USER_AGENT):
        headers = {"User-Agent": ua, "Accept-Encoding": "identity"}
        if referer:
            headers["Referer"] = referer
        body = None
        if data is not None:
            body = urllib.parse.urlencode(data).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded; charset=UTF-8"
        if ajax:
            headers["X-Requested-With"] = "XMLHttpRequest"
        req = urllib.request.Request(url, data=body, headers=headers)
        try:
            resp = self.opener.open(req, timeout=self.timeout)
            ctype = resp.headers.get_content_type()
            if data is None and not ctype.startswith("text/") and ctype != "application/json":
                resp.close()  # 落地地址直接是文件，不预读
                return resp, b""
            raw = resp.read()
        except urllib.error.HTTPError as e:
            raise LanzouError(
                f"打不开 {url}（HTTP {e.code}），链接可能失效，或网络需要代理。"
            ) from e
        except (urllib.error.URLError, OSError) as e:
            why = getattr(e, "reason", e)
            raise LanzouError(f"连不上蓝奏云（{why}），检查网络或代理后重试。") from e
        enc = resp.headers.get("Content-Encoding", "").lower()
        if enc == "gzip":
            raw = gzip.decompress(raw)
        elif enc == "deflate":
            raw = zlib.decompress(raw)
        return resp, raw

    def _page(self, url: str, referer: str | None = None) -> tuple[str, str, str]:
        """取页面文本、最终地址、内容类型；处理 acw_sc__v2，遇到滑动验证如实报错。"""
        for _ in range(2):
            resp, raw = self._open(url, referer=referer)
            ctype = resp.headers.get_content_type()
            if not ctype.startswith("text/") and ctype != "application/json":
                return "", resp.geturl(), ctype  # 落地即文件
            charset = resp.headers.get_content_charset() or "utf-8"
            html = raw.decode(charset, errors="replace")
            if is_captcha_page(html):
                raise LanzouCaptcha(
                    "蓝奏云要求先完成「滑动验证」（阿里云防护），程序不会绕过它。"
                    "请先在浏览器里打开这条链接，通过验证后再回来重试；"
                    "也可以直接在浏览器里下载。"
                )
            m = re.search(r"var\s+arg1\s*=\s*['\"]([0-9A-Fa-f]{40})", html)
            if not m:
                return html, resp.geturl(), ctype
            host = urllib.parse.urlsplit(resp.geturl()).hostname or ""
            self.cookies.set_cookie(
                http.cookiejar.Cookie(
                    0,
                    "acw_sc__v2",
                    acw_sc_v2(m.group(1)),
                    None,
                    False,
                    host,
                    False,
                    False,
                    "/",
                    True,
                    False,
                    None,
                    True,
                    None,
                    None,
                    {},
                )
            )
        raise LanzouError("蓝奏云的防护页面连续两次没放行，稍后再试。")

    def list_folder(self, url: str, pwd: str = "") -> list[LanzouFile]:
        html, final, _ = self._page(url)
        info = parse_folder_page(html)
        if info["needs_pwd"] and not pwd:
            raise LanzouNeedPassword("这个文件夹分享需要提取码，请把提取码一起发给我。")
        payload = dict(info["payload"], pwd=pwd)
        api = urllib.parse.urljoin(final, info["endpoint"])
        files: list[LanzouFile] = []
        for page in range(1, 200):
            payload["pg"] = str(page)
            _, raw = self._open(api, data=payload, referer=final, ajax=True)
            res = json.loads(raw)
            if str(res.get("zt")) == "2":
                break
            if str(res.get("zt")) != "1":
                why = res.get("info") or res.get("inf") or "提取码可能不对"
                raise LanzouError(f"文件夹解析失败：{why}")
            rows = res.get("text") or []
            new = parse_folder_rows(rows, final)
            files += [f for f in new if f.url not in {x.url for x in files}]
            if len(rows) < 50:
                break
        return files

    def resolve(self, url: str, pwd: str = "") -> Resolved:
        html, final, _ = self._page(url)
        info = parse_file_page(html)
        if info["needs_pwd"] and not pwd:
            raise LanzouNeedPassword("这个分享需要提取码，请把提取码一起发给我。")
        name_hint = ""
        referer = final
        if info["mode"] == "new":
            endpoint = info["endpoint"]
            payload = {
                "action": "downprocess",
                "sign": info["sign"],
                "kd": "1" if info["needs_pwd"] else "0",
                "p": pwd if info["needs_pwd"] else "",
            }
        else:
            frame_url = urllib.parse.urljoin(final, info["iframe"])
            frame, _, _ = self._page(frame_url, referer=final)
            f = parse_old_frame(frame)
            endpoint = f["endpoint"] or f"/ajaxm.php?file={info['file_id']}"
            referer = frame_url
            name_hint = info["title"]
            payload = {
                "action": "downprocess",
                "sign": f["sign"],
                "websignkey": f["ajaxdata"],
                "signs": f["ajaxdata"],
                "websign": "2" if f["endpoint"] else "",
                "kd": "1" if f["endpoint"] else "0",
                "ves": "1",
            }
        api_url = urllib.parse.urljoin(final, endpoint)
        _, raw = self._open(api_url, data=payload, referer=referer, ajax=True)
        res = json.loads(raw)
        if str(res.get("zt")) != "1":
            why = res.get("inf") or "提取码不对，或文件已被取消分享"
            raise LanzouError(f"蓝奏云拒绝了请求：{why}")
        if not res.get("dom") or not res.get("url"):
            raise LanzouError("蓝奏云返回的内容里没有下载域名，站点可能改版了，请反馈给维护者。")
        landing = res["dom"].rstrip("/") + "/file/" + res["url"]
        name = res.get("inf") or name_hint or "download.bin"
        landing_html, landing_final, ctype = self._page(landing, referer=final)
        if ctype != "text/html":
            return Resolved(name, landing_final, final)  # 落地即文件
        if is_captcha_page(landing_html):
            raise LanzouCaptcha("下载落地页要求滑动验证，程序不会绕过，请在浏览器里打开链接下载。")
        script = re.sub(r"/\*.*?\*/", "", landing_html, flags=re.DOTALL)
        f_ = re.search(r"['\"]file['\"]\s*:\s*['\"]([^'\"]+)['\"]", script)
        s_ = re.search(r"['\"]sign['\"]\s*:\s*['\"]([^'\"]+)['\"]", script)
        a_ = re.search(r"url\s*:\s*['\"]([^'\"]*ajax\.php)['\"]", script)
        if not (f_ and s_ and a_):
            raise LanzouError("蓝奏云下载落地页格式变了，请反馈给维护者。")
        time.sleep(2.1)  # 站点要求落地页停留一小会儿再验证
        _, raw = self._open(
            urllib.parse.urljoin(landing, a_.group(1)),
            data={"file": f_.group(1), "el": "2", "sign": s_.group(1)},
            referer=landing,
            ajax=True,
        )
        ver = json.loads(raw)
        if str(ver.get("zt")) != "1" or not ver.get("url"):
            raise LanzouError("蓝奏云没给出下载直链，稍后重试；直链有时效，拿到后请立刻下载。")
        return Resolved(name, ver["url"], final)
