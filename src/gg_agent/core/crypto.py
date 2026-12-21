"""凭证加密接口（红线3）。Windows 用 DPAPI（待真机），其它平台拒绝明文落盘。

测试可注入 FakeCrypto；生产路径在非 Windows 上直接报错，不降级成明文。
DPAPI 边界：重置 Windows 密码/重装后密文解不开，恢复码导出见待人工清单。
"""

from __future__ import annotations

import sys
from typing import Protocol


class CryptoUnavailable(RuntimeError):
    pass


class Crypto(Protocol):
    def encrypt(self, data: bytes) -> bytes: ...
    def decrypt(self, data: bytes) -> bytes: ...

    def delete(self, data: bytes) -> bool:
        """清掉密文在库外的那一份（如果有）。True=没剩下东西，False=没清掉。"""
        ...


class DpapiCrypto:
    """Windows DPAPI（CryptProtectData）。代码已写，待 Windows 真机验证。"""

    def _call(self, func_name: str, data: bytes) -> bytes:
        if sys.platform != "win32":
            raise CryptoUnavailable("DPAPI 仅 Windows；本机拒绝明文保存凭证")
        import ctypes
        from ctypes import wintypes

        class Blob(ctypes.Structure):
            _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

        src = Blob(len(data), ctypes.create_string_buffer(data, len(data)))
        out = Blob()
        fn = getattr(ctypes.windll.crypt32, func_name)
        if not fn(ctypes.byref(src), None, None, None, None, 0, ctypes.byref(out)):
            raise CryptoUnavailable(f"{func_name} 失败")
        try:
            return ctypes.string_at(out.pbData, out.cbData)
        finally:
            ctypes.windll.kernel32.LocalFree(out.pbData)

    def encrypt(self, data: bytes) -> bytes:
        return self._call("CryptProtectData", data)

    def decrypt(self, data: bytes) -> bytes:
        return self._call("CryptUnprotectData", data)

    def delete(self, data: bytes) -> bool:
        return True  # DPAPI 密文只在数据库那一行里，删行就是删干净


class FakeCrypto:
    """仅测试用：异或混淆，不是加密，生产禁用。"""

    def encrypt(self, data: bytes) -> bytes:
        return b"FAKE" + bytes(b ^ 0x5A for b in data)

    def decrypt(self, data: bytes) -> bytes:
        # 不用 assert：python -O 会把它剥掉，坏记录就解出垃圾而不是报错
        if not data.startswith(b"FAKE"):
            raise CryptoUnavailable("不是 FakeCrypto 存的记录")
        return bytes(b ^ 0x5A for b in data[4:])

    def delete(self, data: bytes) -> bool:
        return True


class LinuxSecretServiceCrypto:
    """Linux：走 Secret Service（secret-tool，GNOME Keyring/KWallet 后端）。

    决策（平台矩阵）：Linux 不自研加密、绝不明文。密文不落我们手里，
    数据库里只存一个随机引用 id，真值在系统钥匙串。没装 secret-tool
    或没钥匙串时直接拒绝保存凭证，功能降级而不是安全降级。
    """

    def __init__(self, exe: str | None = None):
        import shutil

        self.exe = exe or shutil.which("secret-tool")

    def _run(self, args, data=None):
        import subprocess

        if not self.exe:
            raise CryptoUnavailable(
                "Linux 未装 secret-tool（libsecret-tools）或无钥匙串，拒绝明文保存凭证"
            )
        return subprocess.run(
            [self.exe, *args], input=data, capture_output=True, timeout=15, check=False
        )

    def encrypt(self, data: bytes) -> bytes:
        import uuid

        ref = uuid.uuid4().hex
        r = self._run(["store", "--label=gg-agent", "service", "gg-agent", "ref", ref], data=data)
        if r.returncode != 0:
            raise CryptoUnavailable("Secret Service 保存失败，拒绝明文落盘")
        return b"LSS1:" + ref.encode()

    def decrypt(self, data: bytes) -> bytes:
        if not data.startswith(b"LSS1:"):
            raise CryptoUnavailable("不是 Linux Secret Service 引用")
        r = self._run(["lookup", "service", "gg-agent", "ref", data[5:].decode()])
        if r.returncode != 0 or not r.stdout:
            raise CryptoUnavailable("钥匙串里找不到凭证")
        return r.stdout

    def delete(self, data: bytes) -> bool:
        """secret-tool clear 清掉钥匙串里的真值。

        库里只存引用，所以删行不清钥匙串等于把明文孤儿留在系统里。
        不是 LSS1 引用的记录（坏行/别的平台搬来的）在钥匙串里本来就
        没东西，算干净；secret-tool 不在或 clear 失败就如实回 False。
        """
        if not data.startswith(b"LSS1:"):
            return True
        try:
            ref = data[5:].decode()
            r = self._run(["clear", "service", "gg-agent", "ref", ref])
        except (CryptoUnavailable, UnicodeDecodeError, OSError):
            return False
        return r.returncode == 0


def default_crypto():
    """按平台选凭证后端：Windows DPAPI，Linux Secret Service，其余拒绝。"""
    if sys.platform == "win32":
        return DpapiCrypto()
    if sys.platform.startswith("linux"):
        return LinuxSecretServiceCrypto()
    raise CryptoUnavailable(f"{sys.platform} 暂无凭证后端，拒绝明文")
