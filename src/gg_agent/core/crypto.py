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


class FakeCrypto:
    """仅测试用：异或混淆，不是加密，生产禁用。"""

    def encrypt(self, data: bytes) -> bytes:
        return b"FAKE" + bytes(b ^ 0x5A for b in data)

    def decrypt(self, data: bytes) -> bytes:
        assert data.startswith(b"FAKE")
        return bytes(b ^ 0x5A for b in data[4:])
