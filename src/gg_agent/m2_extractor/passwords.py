"""密码库（D5）：匹配策略 + 自动试密码 + 用户库加密存储 + GUI 管理面。

内置字典在 assets/pwd_dict/builtin.json（通用池内容经 Sato 拍板落地，
来源见该目录 README），文件在就加载、不在就是空字典。
密码绝不进日志/op_log（红线7）。

管理面的形状是刻意的：
- 列表不解密，只回 id/站点模式/来源/备注/创建时间。明文长度也不回，
  库里根本没存（见迁移 004），编一个出来等于漏信息。
- 看明文是单独一次显式 reveal，一条一次；可读性检查也是显式的，因为
  解密可能弹钥匙串解锁，打开页面不该偷偷把整库解一遍。
- 一条记录解不开（重装系统后 DPAPI 密文失效、钥匙串条目被删、库文件
  损坏）只跳过它自己并计数。以前 candidates 逐行 decrypt 没 try，
  一条坏记录能让整个密码库在解压时静默失效。
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import sqlite3
import time
import urllib.parse
import urllib.request
from pathlib import Path

from gg_agent.core.crypto import Crypto, CryptoUnavailable, default_crypto

BUILTIN_ENV = "GG_AGENT_BUILTIN_PWD_DICT"


class PasswordVault:
    def __init__(
        self,
        conn: sqlite3.Connection,
        crypto: Crypto | None = None,
        builtin: dict[str, list[str]] | None = None,
    ):
        self.conn = conn
        self.crypto = crypto or default_crypto()
        self.builtin = builtin or {}
        # 最近一次 candidates 跳过的坏记录 id。调用方拿它做可观测
        # （op_log 计数、错误 details），不拿它拼任何明文相关信息。
        self.skipped_ids: list[int] = []

    # -- 管理面 -------------------------------------------------------------
    def add_user_password(self, site_pattern: str, password: str, note: str = "") -> int:
        """加密存一条，返回 id。重复添加不拦：拦它得先解密整库比对，

        为防一次误点去弹钥匙串解锁不划算，candidates 本来就去重。
        """
        cur = self.conn.execute(
            "INSERT INTO pwd_entries(site_pattern, encrypted, source, user_confirmed, note) "
            "VALUES (?,?,?,1,?)",
            (site_pattern, self.crypto.encrypt(password.encode()), "user", note or None),
        )
        self.conn.commit()
        return cur.lastrowid

    def entries(self) -> list[dict]:
        """列表元数据，不碰 encrypted 列，连读都不读进内存。"""
        return [
            {
                "id": r[0],
                "site_pattern": r[1],
                "source": r[2],
                "note": r[3] or "",
                "created_at": r[4],
            }
            for r in self.conn.execute(
                "SELECT id, site_pattern, source, note, created_at FROM pwd_entries ORDER BY id"
            )
        ]

    def _row(self, entry_id: int):
        return self.conn.execute(
            "SELECT id, site_pattern, encrypted FROM pwd_entries WHERE id=?", (entry_id,)
        ).fetchone()

    def reveal(self, entry_id: int) -> str | None:
        """显式看一条明文。不存在回 None；解不开抛 CryptoUnavailable。"""
        row = self._row(entry_id)
        if row is None:
            return None
        try:
            return self.crypto.decrypt(row[2]).decode()
        except CryptoUnavailable:
            raise
        except Exception as e:  # 密文损坏/UTF-8 不成立都归这一类，细节不外传
            raise CryptoUnavailable("这条记录解不开（可能损坏，或不是这台机器存的）") from e

    def delete(self, entry_id: int) -> dict | None:
        """真删这一条（密码条目不是文件，不走隔离区那套）。

        Linux 上真值在系统钥匙串、库里只有引用，所以先尽力清钥匙串，
        不然删完库里干净了、钥匙串里还留着孤儿明文。钥匙串清不掉也照样
        删行，把 keyring_cleared=False 如实报回去，让用户知道。
        """
        row = self._row(entry_id)
        if row is None:
            return None
        clear = getattr(self.crypto, "delete", None)
        try:
            cleared = bool(clear(row[2])) if clear else True
        except Exception:
            cleared = False
        self.conn.execute("DELETE FROM pwd_entries WHERE id=?", (entry_id,))
        self.conn.commit()
        return {"id": row[0], "site_pattern": row[1], "keyring_cleared": cleared}

    def check(self) -> dict:
        """逐条试解密，只报哪几条读不了，明文当场扔掉不回传。"""
        unreadable = []
        total = 0
        for entry_id, blob in self.conn.execute("SELECT id, encrypted FROM pwd_entries"):
            total += 1
            try:
                self.crypto.decrypt(blob).decode()
            except Exception:
                unreadable.append(entry_id)
        return {"total": total, "readable": total - len(unreadable), "unreadable_ids": unreadable}

    # -- 解压时 -------------------------------------------------------------
    def candidates(self, archive: str | Path, source_hint: str = "") -> list[str]:
        """按文件名/站点模式排序候选：命中的模式在前，其余在后，去重。

        坏记录逐条跳过，id 留在 self.skipped_ids。钥匙串整个不可用时
        每条用户记录都会落进 skipped，内置字典照样能试——这正是想要的
        降级，而不是整库陪葬。
        """
        hay = f"{Path(archive).name} {source_hint}".lower()
        pools: dict[str, list[str]] = {k: list(v) for k, v in self.builtin.items()}
        self.skipped_ids = []
        for entry_id, pattern, blob in self.conn.execute(
            "SELECT id, site_pattern, encrypted FROM pwd_entries ORDER BY id"
        ):
            try:
                pwd = self.crypto.decrypt(blob).decode()
            except Exception:
                # DPAPI 失效/Secret Service 查不到/密文损坏/UTF-8 不成立，
                # 后端各抛各的，这里按条兜住；KeyboardInterrupt 不是
                # Exception，不会被吞。
                self.skipped_ids.append(entry_id)
                continue
            pools.setdefault(pattern, []).append(pwd)
        return ranked(pools, hay)


def ranked(pools: dict[str, list[str]], hay: str) -> list[str]:
    """各密码池按「站点模式是否出现在 hay 里」排序、去重：命中的在前。

    hay 是小写的「文件名 + 来源提示」。站点模式去掉常见顶级域名再比，
    example.com 和「来自 example.com 的包」能对上。没有凭证后端、读不了
    用户库时，侧车拿内置字典单独走这一步，不必为了排序去建一个密码库对象。
    """
    matched, rest = [], []
    for pattern, pwds in pools.items():
        key = re.sub(r"\.(com|net|cn|org)$", "", pattern.lower())
        (matched if key and key in hay else rest).extend(pwds)
    seen, out = set(), []
    for p in matched + rest:
        if p not in seen:
            seen.add(p)
            out.append(p)
    return out


def try_passwords(
    archive,
    candidates: list[str],
    test_fn,
    *,
    test_none: bool = True,
    deadline: float | None = None,
) -> str | None:
    """逐个验证；无密码能开返回空串，全失败返回 None（报告用户）。

    验证成本看后端：zip 标准库只读首条目 1 字节，7z/rar 后端是全量
    test，大字典逐个试可能很久——deadline（time.monotonic 时刻）给
    调用方一个总预算，超了就停（单条验证本身的耗时不在预算内）。
    test_none=False 供分级调用避免每级重复验无密码。
    """
    if test_none and test_fn(archive, None):
        return ""
    for pwd in candidates:
        if deadline is not None and time.monotonic() >= deadline:
            return None
        if test_fn(archive, pwd):
            return pwd
    return None


def dictionary_candidates(dict_dirs: list[str | Path], limit: int = 20000) -> list[str]:
    """本地字典文件里的密码：*.txt 一行一条，# 开头按注释跳过。

    去重保序，条数上限挡住失控大字典；二进制限长逐行读——文本模式
    迭代会先把整行读进内存，GB 级单行文件/symlink 能在上限生效前
    撑爆内存，所以单行字节数也封顶、超长行整行丢弃后继续下一行。
    只认 UTF-8：解不开的行（GBK 字典等）整行跳过，不拿乱码候选去
    白烧 7z/rar 的全量 test；文件头 BOM 剥掉。带首尾空格或 # 开头
    的密码进不了字典。目录不存在就是空列表。
    """
    if limit <= 0:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for d in dict_dirs:
        root = Path(d)
        if not root.is_dir():
            continue
        for txt in sorted(root.glob("*.txt")):
            try:
                fh = txt.open("rb")
            except OSError:
                continue
            with fh:
                first = True
                while True:
                    raw = fh.readline(4096)
                    if not raw:
                        break
                    if len(raw) == 4096 and not raw.endswith(b"\n"):
                        # 超长行：把这一行剩余部分吃掉再继续，不进候选
                        while True:
                            rest = fh.readline(65536)
                            if not rest or rest.endswith(b"\n"):
                                break
                        first = False
                        continue
                    if first and raw.startswith(b"\xef\xbb\xbf"):
                        raw = raw[3:]
                    first = False
                    try:
                        line = raw.decode("utf-8").strip()
                    except UnicodeDecodeError:
                        continue
                    if not line or len(line) > 1024 or line.startswith("#") or line in seen:
                        continue
                    seen.add(line)
                    out.append(line)
                    if len(out) >= limit:
                        return out
    return out


def md5_fingerprint(path: str | Path, chunk: int = 1 << 20) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


_SHARED_DB_MAX_BODY = 64 * 1024
_SHARED_DB_MAX_ENDPOINTS = 8
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


def endpoint_url_ok(url: str) -> bool:
    """端点 URL 只许 https（本机 http 供自建/测试）。file:// 等 scheme
    会把本地文件读成候选密码，http 公网会让指纹与响应被中间人看/改，
    内网地址则是 SSRF——配置被篡改或被诱导下载时这道门挡放大面：
    https 也不许字面私网/链路本地/保留 IP（云元数据 169.254.169.254
    在内），回环除外（自建端点）；带 userinfo 的 URL 一律拒，免得
    凭据被塞进配置后随请求发出去。域名解析到内网（rebinding）这道
    门挡不住，属已知残余风险，README 写明只配可信端点。"""
    if any(c.isspace() or ord(c) < 0x20 for c in url):
        return False
    try:
        u = urllib.parse.urlparse(url)
        host = u.hostname
        if u.username or u.password:
            return False
    except ValueError:
        return False
    if not host:
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None and not ip.is_loopback and not ip.is_global:
        return False
    if u.scheme == "https":
        return True
    if u.scheme == "http":
        return host in _LOCAL_HOSTS or (ip is not None and ip.is_loopback)
    return False


# 旧名字保留：模块外部若有引用不必跟着改
_endpoint_url_ok = endpoint_url_ok


class _CheckedRedirect(urllib.request.HTTPRedirectHandler):
    """重定向目标过同一道 scheme 门，防公网端点 302 跳内网/本机。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not endpoint_url_ok(newurl):
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def safe_opener() -> urllib.request.OpenerDirector:
    """出网取密码用的 opener：重定向目标过同一道 scheme 门。用之前先拿
    endpoint_url_ok 验过地址本身。"""
    return urllib.request.build_opener(_CheckedRedirect())


def valid_candidate(pwd: str) -> bool:
    """共享库回的候选是不可信输入：限长、拒 NUL/换行（进子进程参数
    会抛 ValueError 崩解压，进 unrar stdin 会串行）。"""
    return bool(pwd) and len(pwd) <= 1024 and not any(c in pwd for c in "\x00\r\n")


# 旧名字保留
_valid_candidate = valid_candidate


def shared_db_candidates(
    path: str | Path, endpoints: list[str], timeout: float = 10.0
) -> list[str]:
    """共享密码库指纹查询：本地算 MD5，只发指纹，文件与文件名都不出网。

    指纹是整个压缩包文件内容的 MD5——端点能反查这是哪个已知资源、
    知道该 IP 此刻持有它，这是用户配端点时要知情的（README 写明）。
    endpoints 每项是 URL 模板，必须含 {md5} 占位符；响应支持
    {"password": "..."} 形态的 JSON，或整段纯文本。端点为空时不算
    指纹、不读文件、零网络请求。失败一律静默跳过，绝不把网络错误
    算成解压失败；响应大小与候选形状都设上限（见 _valid_candidate）。
    """
    # 先验模板再算指纹：端点全不合法时不读整个压缩包白算一遍 MD5，
    # 文件读不了也静默回空——失败静默跳过包括本地这一步。
    urls: list[str] = []
    for tpl in endpoints:
        if not isinstance(tpl, str) or "{md5}" not in tpl:
            continue
        try:
            netloc = urllib.parse.urlparse(tpl).netloc
        except ValueError:
            continue
        if "{md5}" in netloc:
            continue  # 指纹进主机名会漏进 DNS 查询，且多半是配错/诱导
        probe = tpl.replace("{md5}", "0" * 32)
        if _endpoint_url_ok(probe) and tpl not in urls:
            urls.append(tpl)
        if len(urls) >= _SHARED_DB_MAX_ENDPOINTS:
            break
    if not urls:
        return []
    try:
        fingerprint = md5_fingerprint(path)
    except OSError:
        return []
    opener = urllib.request.build_opener(_CheckedRedirect())
    out: list[str] = []
    for tpl in urls:
        url = tpl.replace("{md5}", fingerprint)
        try:
            req = urllib.request.Request(url)
            with opener.open(req, timeout=timeout) as resp:
                raw = resp.read(_SHARED_DB_MAX_BODY + 1)
            if len(raw) > _SHARED_DB_MAX_BODY:
                continue
            body = raw.decode("utf-8", errors="replace")
        except Exception:
            continue
        pwd = ""
        try:
            data = json.loads(body)
            if isinstance(data, dict) and isinstance(data.get("password"), str):
                pwd = data["password"]
        except (json.JSONDecodeError, ValueError):
            pwd = body.strip()
        if _valid_candidate(pwd) and pwd.lower() not in ("no", "null", "none") and pwd not in out:
            out.append(pwd)
    return out


def _ancestor(path: Path, level: int) -> Path | None:
    """往上数 level 层的目录；路径不够深（比如模块被放在很浅的位置）回 None。"""
    return path.parents[level] if len(path.parents) > level else None


def default_builtin_path() -> Path:
    """内置字典在哪：环境变量优先，然后按「源码仓库 → 打包产物 → 包内」找第一个存在的。

    - 源码仓库（src 布局）：<仓库根>/assets/pwd_dict/builtin.json
    - 打包产物（PyInstaller onedir，release.yml 用 --add-data 放进去的）：
      <应用目录>/_internal/assets/pwd_dict/builtin.json。以前漏了这一处，
      发布版里字典明明打进去了却按空字典跑（/api/passwords 自报 0 条）。
    - 包内 assets：<site-packages>/gg_agent/assets/pwd_dict/builtin.json

    三处都没有就回源码布局那个路径（不存在的路径），行为和以前一样：
    文件被删/改坏则按空字典跑，错误留给 status/GUI 明说。打包真要带字典，
    要么走 --add-data，要么把文件放进包内 assets，要么由启动方设
    GG_AGENT_BUILTIN_PWD_DICT 指过去——wheel 本身不含仓库 assets，
    这一点在 docs/sidecar-api.md 里写明了，不假装它会自己跟过去。
    """
    override = os.environ.get(BUILTIN_ENV, "").strip()
    if override:
        return Path(override).expanduser()
    here = Path(__file__).resolve()
    candidates = [
        _ancestor(here, 3) / "assets" / "pwd_dict" / "builtin.json",  # src 布局的仓库根
        _ancestor(here, 2) / "assets" / "pwd_dict" / "builtin.json",  # 打包产物 _internal/assets
        _ancestor(here, 1) / "assets" / "pwd_dict" / "builtin.json",  # 包内 assets
    ]
    candidates = [p for p in candidates if p is not None]
    for candidate in candidates:
        if candidate.exists():
            return candidate
    # 路径浅到三处分不上：给一个稳定的占位路径（不存在的那个），行为同「文件不在」
    return candidates[0] if candidates else here.parent / "assets" / "pwd_dict" / "builtin.json"


def load_builtin(path: str | Path) -> dict[str, list[str]]:
    """读内置字典：文件不存在是空字典（当前常态），文件坏了就大声报错。

    形状必须核：{"站点模式": ["密码", ...]}。不核的话一个把列表写成
    字符串的字典会让 candidates 把字符串逐字当密码试，错得悄无声息。
    错误消息只说形状不对，绝不回显文件内容。
    """
    p = Path(path)
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        raise ValueError(f"内置密码字典不是合法 JSON（{p}）：{type(e).__name__}") from e
    if not isinstance(data, dict):
        raise ValueError(f"内置密码字典顶层必须是对象（{p}）")
    out: dict[str, list[str]] = {}
    for pattern, pwds in data.items():
        if not isinstance(pattern, str) or not pattern.strip():
            raise ValueError(f"内置密码字典有空的站点模式（{p}）")
        if not isinstance(pwds, list) or not all(isinstance(x, str) for x in pwds):
            raise ValueError(f"内置密码字典里 {pattern!r} 的值必须是字符串列表（{p}）")
        kept = [x for x in dict.fromkeys(pwds) if x]  # 去空去重，保序
        if kept:
            out[pattern] = kept
    return out
