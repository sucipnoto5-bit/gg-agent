"""内置轻量翻译层（issue #36）：不依赖 Luna 外部进程的自研翻译。

后端可插拔：OpenAI 兼容 API（用户自备 key）、Ollama 本地、
微软/谷歌免费端点（非官方，默认关闭、显式启用，见下）。
原文来源：Luna WS 通道（server 接线）、剪贴板监听、手动输入；
OCR 只留接口。

免费端点核实结论（2026-12-23 联网核实）：
- 微软：Edge 浏览器 token 端点 edge.microsoft.com/translate/auth +
  api-edge.cognitive.microsofttranslator.com，非官方公开 API，
  官方 Translator 需 Azure 订阅 key。
- 谷歌：translate.googleapis.com/translate_a/single?client=gtx，
  非官方，Google 官方论坛明确不鼓励此类用法，可被限流/封。
两者实现为默认关闭、用户显式启用并标注 unofficial，不作默认后端。
"""

from __future__ import annotations

import hashlib
import json
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from dataclasses import dataclass, field

from gg_agent.m3_translator.quality import detect_refusal

BACKEND_KINDS = ("openai_compatible", "ollama", "microsoft_free", "google_free")
UNOFFICIAL_KINDS = ("microsoft_free", "google_free")
# 支持用户术语表与上下文注入的后端（免费端点吃不到这两个能力）
GLOSSARY_CAPABLE_KINDS = ("ollama", "openai_compatible")


class TranslateError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass
class BackendConfig:
    kind: str
    enabled: bool = False
    base_url: str = ""
    model: str = ""
    api_key: str = ""  # 只在内存；落库走 core.crypto 密文
    priority: int = 100

    @property
    def supports_glossary(self) -> bool:
        return self.kind in GLOSSARY_CAPABLE_KINDS

    @property
    def supports_context(self) -> bool:
        return self.kind in GLOSSARY_CAPABLE_KINDS

    def public_dict(self) -> dict:
        return {
            "kind": self.kind,
            "enabled": self.enabled,
            "base_url": self.base_url,
            "model": self.model,
            "priority": self.priority,
            "has_key": bool(self.api_key),
            "unofficial": self.kind in UNOFFICIAL_KINDS,
            "supports_glossary": self.supports_glossary,
            "supports_context": self.supports_context,
        }


def default_configs() -> list[BackendConfig]:
    return [
        BackendConfig(
            "ollama", base_url="http://127.0.0.1:11434/v1", model="qwen2.5:7b", priority=10
        ),
        BackendConfig(
            "openai_compatible", base_url="https://api.openai.com/v1", model="", priority=20
        ),
        BackendConfig("microsoft_free", priority=30),
        BackendConfig("google_free", priority=40),
    ]


def _http_json(url, *, method="GET", payload=None, headers=None, timeout=30, opener=None):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={"Content-Type": "application/json", **(headers or {})},
    )
    open_fn = opener or urllib.request.urlopen
    try:
        with open_fn(req, timeout=timeout) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as e:
        raise TranslateError("backend_http_error", f"后端返回 HTTP {e.code}") from e
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise TranslateError("backend_unreachable", f"连不上翻译后端：{e}") from e
    try:
        return json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as e:
        raise TranslateError("backend_bad_response", "后端响应不是合法 JSON") from e


def build_prompt(text, source_lang, target_lang, context, glossary, template=None):
    # 指令模板来自提示词包（可编辑，#198）；没给就用包内默认。
    if template is None:
        from gg_agent import prompt_pack

        template = prompt_pack.load_prompt("translate")["text"]
    head = template.replace("{source_lang}", str(source_lang)).replace(
        "{target_lang}", str(target_lang)
    )
    lines = [head]
    if glossary:
        lines.append("术语表（必须按此译法）：")
        lines += [f"- {k} → {v}" for k, v in sorted(glossary.items())]
    if context:
        lines.append("上文（仅供理解语境，不要翻译上文）：")
        lines += [f"原文：{s}\n译文：{t}" for s, t in context]
    lines.append(f"待翻译文本：\n{text}")
    return "\n".join(lines)


class OpenAICompatibleBackend:
    """OpenAI 兼容 chat/completions。

    Ollama / LM Studio 等本地服务走同一形态（/v1 端点）。ollama 后端打在
    回环地址时不发 Authorization（本地推理不需要，个别本地服务对奇怪的
    鉴权头报错）；openai_compatible 照发——127.0.0.1 上也可能跑带鉴权的
    兼容代理（LiteLLM 之类），去掉 key 反而坏了。可用模型列表用 list_models。
    """

    def __init__(self, config: BackendConfig, *, timeout=60, opener=None, prompt_template=None):
        self.config = config
        self.timeout = timeout
        self.opener = opener
        self.prompt_template = prompt_template

    def translate(self, text, source_lang, target_lang, context, glossary):
        if not self.config.model:
            raise TranslateError("backend_not_configured", f"{self.config.kind} 未配置模型名")
        base = (self.config.base_url or "").rstrip("/")
        if not base:
            raise TranslateError("backend_not_configured", f"{self.config.kind} 未配置端点地址")
        headers = {}
        if self.config.api_key and not (self.config.kind == "ollama" and is_local_endpoint(base)):
            headers["Authorization"] = f"Bearer {self.config.api_key}"
        body = _http_json(
            f"{base}/chat/completions",
            method="POST",
            headers=headers,
            timeout=self.timeout,
            opener=self.opener,
            payload={
                "model": self.config.model,
                "messages": [
                    {
                        "role": "user",
                        "content": build_prompt(
                            text,
                            source_lang,
                            target_lang,
                            context,
                            glossary,
                            template=self.prompt_template,
                        ),
                    }
                ],
                "temperature": 0.2,
            },
        )
        try:
            out = body["choices"][0]["message"]["content"].strip()
        except (KeyError, IndexError, TypeError, AttributeError) as e:
            raise TranslateError(
                "backend_bad_response", "后端响应缺少 choices[0].message.content"
            ) from e
        if not out:
            raise TranslateError("backend_empty", "后端返回空译文")
        return out


class MicrosoftFreeBackend:
    """微软 Edge 非官方免费端点。默认关闭，显式启用才用。"""

    AUTH_URL = "https://edge.microsoft.com/translate/auth"
    API_URL = "https://api-edge.cognitive.microsofttranslator.com/translate"

    def __init__(self, config, *, timeout=30, opener=None, auth_url=None, api_url=None):
        self.config = config
        self.timeout = timeout
        self.opener = opener
        self.auth_url = auth_url or self.AUTH_URL
        self.api_url = api_url or self.API_URL
        self._token = ""
        self._token_at = 0.0

    def _get_token(self):
        if self._token and time.time() - self._token_at < 480:
            return self._token
        req = urllib.request.Request(self.auth_url, method="GET")
        open_fn = self.opener or urllib.request.urlopen
        try:
            with open_fn(req, timeout=self.timeout) as resp:
                self._token = resp.read().decode("utf-8").strip()
        except (urllib.error.URLError, OSError) as e:
            raise TranslateError("backend_unreachable", f"微软免费端点取 token 失败：{e}") from e
        self._token_at = time.time()
        return self._token

    def translate(self, text, source_lang, target_lang, context, glossary):
        params = {"api-version": "3.0", "to": target_lang}
        if source_lang and source_lang != "auto":
            params["from"] = source_lang
        url = f"{self.api_url}?{urllib.parse.urlencode(params)}"
        body = _http_json(
            url,
            method="POST",
            payload=[{"Text": text}],
            timeout=self.timeout,
            opener=self.opener,
            headers={"Authorization": f"Bearer {self._get_token()}"},
        )
        try:
            return body[0]["translations"][0]["text"]
        except (KeyError, IndexError, TypeError) as e:
            raise TranslateError("backend_bad_response", "微软免费端点响应形态不对") from e


class GoogleFreeBackend:
    """谷歌 translate_a 非官方免费端点。默认关闭，显式启用才用。"""

    API_URL = "https://translate.googleapis.com/translate_a/single"

    def __init__(self, config, *, timeout=30, opener=None, api_url=None):
        self.config = config
        self.timeout = timeout
        self.opener = opener
        self.api_url = api_url or self.API_URL

    def translate(self, text, source_lang, target_lang, context, glossary):
        params = {
            "client": "gtx",
            "sl": source_lang or "auto",
            "tl": target_lang,
            "dt": "t",
            "q": text,
        }
        url = f"{self.api_url}?{urllib.parse.urlencode(params)}"
        body = _http_json(url, timeout=self.timeout, opener=self.opener)
        try:
            return "".join(seg[0] for seg in body[0] if seg and seg[0])
        except (IndexError, TypeError) as e:
            raise TranslateError("backend_bad_response", "谷歌免费端点响应形态不对") from e


def make_backend(config: BackendConfig, *, opener=None, prompt_template=None):
    if config.kind in ("openai_compatible", "ollama"):
        return OpenAICompatibleBackend(config, opener=opener, prompt_template=prompt_template)
    if config.kind == "microsoft_free":
        return MicrosoftFreeBackend(config, opener=opener)
    if config.kind == "google_free":
        return GoogleFreeBackend(config, opener=opener)
    raise TranslateError("unknown_backend", f"未知翻译后端：{config.kind}")


def is_local_endpoint(base_url: str) -> bool:
    """端点是否本机回环（Ollama/LM Studio 等本地服务）。解析不出主机按云从严。"""
    return backend_scope(BackendConfig("openai_compatible", base_url=base_url or "")) == "local"


def list_models(base_url: str, *, opener=None, timeout=5) -> list[str]:
    """列 OpenAI 兼容端点的可用模型（GET {base}/models → data[].id）。

    Ollama 与 LM Studio 的 /v1/models 都是这一形态；给模型下拉框用，
    列不出来就如实报错，不猜默认值。
    """
    base = (base_url or "").strip().rstrip("/")
    if not base:
        raise TranslateError("backend_not_configured", "端点地址为空")
    body = _http_json(f"{base}/models", timeout=timeout, opener=opener)
    try:
        models = [
            str(item["id"]) for item in body["data"] if isinstance(item, dict) and item.get("id")
        ]
    except (KeyError, TypeError) as e:
        raise TranslateError("backend_bad_response", "端点没有返回模型列表（data[].id）") from e
    return sorted(models)


def cache_key(text, source_lang, target_lang, backend_kind, glossary):
    gloss = json.dumps(sorted(glossary.items()), ensure_ascii=False)
    raw = "\x00".join([backend_kind, source_lang, target_lang, gloss, text])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


# -- 推荐翻译模型清单（#238/#240：不自带模型，用户确认安装） ------------------
# 不自带模型文件（安装包只带应用本体）；推荐清单内置，用户选定后走
# ollama pull 安装（两段式确认），装完可测试。评级维度：日→中翻译质量、
# 显存需求、下载体积、许可证。
RECOMMENDED_TRANSLATION_MODELS = [
    {
        "id": "qwen2.5:7b",
        "label": "Qwen2.5 7B（推荐）",
        "vram": "6GB+",
        "size_mb": 4700,
        "quality": "日→中质量最好，中文语料强，社区验证充分",
        "license": "Apache-2.0（Qwen 许可）",
        "recommended": True,
        "note": "本机 RTX 4050 6GB 可全量 GPU 推理，首选",
    },
    {
        "id": "qwen2.5:3b",
        "label": "Qwen2.5 3B（轻量）",
        "vram": "4GB+",
        "size_mb": 1900,
        "quality": "质量略低于 7B，显存友好，低配机首选",
        "license": "Apache-2.0（Qwen 许可）",
        "recommended": False,
        "note": "4GB 显存或想快装快测用这个",
    },
    {
        "id": "gemma3:4b",
        "label": "Gemma3 4B（备选）",
        "vram": "5GB+",
        "size_mb": 3300,
        "quality": "多语质量好，日→中略逊于 Qwen",
        "license": "Gemma 许可",
        "recommended": False,
        "note": "换风格对照用",
    },
    {
        "id": "llama3.1:8b",
        "label": "Llama3.1 8B（英文强备选）",
        "vram": "6GB+",
        "size_mb": 4900,
        "quality": "英文强、日文尚可，中文弱于 Qwen",
        "license": "Llama 3 社区许可",
        "recommended": False,
        "note": "英文源文本多的用这个",
    },
]


def probe_ollama_local(base_url: str = "http://127.0.0.1:11434/v1", *, timeout=4) -> dict:
    """探测本地 Ollama：服务活不活、已装哪些模型。

    返回 {reachable, installed[]}；服务没起 reachable=False 不抛错
    （调用方据此提示「先启动 Ollama」）。
    """
    base = (base_url or "").strip().rstrip("/")
    try:
        models = list_models(base, timeout=timeout)
        return {"reachable": True, "installed": models}
    except Exception:  # noqa: BLE001
        return {"reachable": False, "installed": []}


def recommended_models_with_status(
    base_url: str = "http://127.0.0.1:11434/v1",
) -> dict:
    """推荐清单 + 本机状态（服务可达性 + 每个模型装没装）。"""
    probe = probe_ollama_local(base_url)
    installed = set(probe["installed"])
    items = []
    for m in RECOMMENDED_TRANSLATION_MODELS:
        items.append(
            {
                **m,
                "installed": m["id"] in installed,
            }
        )
    return {
        "models": items,
        "ollama_reachable": probe["reachable"],
        "note": "不自带模型文件；选定后走确认安装（ollama pull），装完可测试",
    }


@dataclass
class TranslateResult:
    text: str
    translation: str
    backend: str
    cached: bool = False
    attempts: list = field(default_factory=list)

    def to_dict(self):
        return {
            "text": self.text,
            "translation": self.translation,
            "backend": self.backend,
            "cached": self.cached,
            "attempts": self.attempts,
        }


class TranslatorService:
    """降级链 + 缓存 + 上下文 + 术语表 + 拒答检出（#240 E 线）。

    cache 是 dict-like（get/set）。拒答的输出绝不进缓存：检出即如实记
    attempt（refused 字段），带上下文时先去上下文重试一次，仍拒就换链上
    下一个后端；全链都拒答抛 backend_refused，与真失败分开报。整包流水线
    走 refusal_retry=False（批次级重试在 quality.BatchChainTranslator）。
    """

    def __init__(
        self,
        configs,
        *,
        cache=None,
        glossary=None,
        context_size=5,
        opener=None,
        prompt_template=None,
    ):
        self.configs = sorted(configs, key=lambda c: c.priority)
        self.cache = cache if cache is not None else {}
        self.glossary = dict(glossary or {})
        self.context = deque(maxlen=max(0, context_size))
        self.opener = opener
        self.prompt_template = prompt_template
        self._lock = threading.Lock()

    def enabled_kinds(self):
        return [c.kind for c in self.configs if c.enabled]

    def translate(
        self,
        text,
        source_lang="auto",
        target_lang="zh-CN",
        backend=None,
        use_context=True,
        refusal_retry=True,
    ):
        text = (text or "").strip()
        if not text:
            raise TranslateError("empty_text", "原文为空")
        chain = [c for c in self.configs if c.enabled and (backend is None or c.kind == backend)]
        if backend is not None and not chain:
            raise TranslateError("backend_disabled", f"后端 {backend} 未启用或不存在")
        if not chain:
            raise TranslateError(
                "no_backend_enabled",
                "没有启用的翻译后端。先在翻译设置里启用 Ollama 本地模型或填自己的 API。",
            )
        attempts = []

        def ignored_for(cfg):
            """该后端吃不到的能力：glossary/context 静默失效时显式告知调用方。"""
            ignored = []
            if self.glossary and not cfg.supports_glossary:
                ignored.append("glossary")
            if use_context and not cfg.supports_context:
                ignored.append("context")
            return ignored

        # 锁只护上下文快照与缓存读回；后端网络请求必须在锁外，
        # 否则并行翻译会退化成串行（#128 回归用例的两路重叠会被卡死）。
        with self._lock:
            context = list(self.context) if use_context else []
            for cfg in chain:
                key = cache_key(text, source_lang, target_lang, cfg.kind, self.glossary)
                hit = self.cache.get(key)
                if hit:
                    attempts.append(
                        {
                            "backend": cfg.kind,
                            "ok": True,
                            "cached": True,
                            "ignored": ignored_for(cfg),
                        }
                    )
                    self.context.append((text, hit))
                    return TranslateResult(text, hit, cfg.kind, cached=True, attempts=attempts)
        for cfg in chain:
            key = cache_key(text, source_lang, target_lang, cfg.kind, self.glossary)
            with self._lock:
                hit = self.cache.get(key)
                if hit:
                    attempts.append(
                        {
                            "backend": cfg.kind,
                            "ok": True,
                            "cached": True,
                            "ignored": ignored_for(cfg),
                        }
                    )
                    self.context.append((text, hit))
                    return TranslateResult(text, hit, cfg.kind, cached=True, attempts=attempts)
            try:
                out = make_backend(
                    cfg, opener=self.opener, prompt_template=self.prompt_template
                ).translate(text, source_lang, target_lang, context, self.glossary)
            except TranslateError as e:
                attempts.append(
                    {
                        "backend": cfg.kind,
                        "ok": False,
                        "code": e.code,
                        "detail": str(e),
                        "ignored": ignored_for(cfg),
                    }
                )
                continue
            # 拒答检测（#240 E 线）：检出就如实上报，绝不把拒答当译文缓存。
            # 带上下文时先去上下文重试一次——拒答常是上文里的敏感词带出来的。
            verdict = detect_refusal(text, out, target_lang=target_lang)
            retried = False
            if verdict["refused"] and refusal_retry and context:
                try:
                    retried_out = make_backend(
                        cfg, opener=self.opener, prompt_template=self.prompt_template
                    ).translate(text, source_lang, target_lang, [], self.glossary)
                    retried_verdict = detect_refusal(text, retried_out, target_lang=target_lang)
                    if not retried_verdict["refused"]:
                        out, verdict, retried = retried_out, retried_verdict, True
                except TranslateError:
                    pass  # 重试失败不掩盖第一次的判定，按拒答处理
            if verdict["refused"]:
                attempts.append(
                    {
                        "backend": cfg.kind,
                        "ok": False,
                        "refused": verdict["kind"],
                        "code": "backend_refused",
                        "detail": f"后端拒答（{verdict['kind']}）：{verdict['detail']}",
                        "ignored": ignored_for(cfg),
                    }
                )
                continue
            with self._lock:
                self.cache[key] = out
                self.context.append((text, out))
            attempt = {
                "backend": cfg.kind,
                "ok": True,
                "cached": False,
                "ignored": ignored_for(cfg),
            }
            if retried:
                attempt["retried_without_context"] = True
            attempts.append(attempt)
            return TranslateResult(text, out, cfg.kind, attempts=attempts)
        if attempts and all(a.get("refused") for a in attempts):
            raise TranslateError(
                "backend_refused",
                "全部后端都拒答了："
                + "；".join(f"{a['backend']}（{a.get('refused', '')}）" for a in attempts),
            )
        raise TranslateError(
            "all_backends_failed",
            "全部翻译后端都失败了："
            + "；".join(f"{a['backend']}: {a.get('detail', '')}" for a in attempts),
        )


# ---------------------------------------------------------------------------
# 原文来源：剪贴板监听 / OCR 接口
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 剪贴板隐私过滤 + 后端作用域（B3，issue #93）：剪贴板里什么都有，
# 验证码/密码/密钥/链接绝不能被自动送去翻译（尤其云后端）。
# ---------------------------------------------------------------------------

_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def backend_scope(cfg: BackendConfig) -> str:
    """单个后端是本机（local）还是会把文本发出去（cloud）。

    免费端点恒为 cloud；ollama/openai_compatible 看 base_url 主机：
    回环地址才算 local，局域网地址也算 cloud（文本离开了这台机器）。
    base_url 解析不出主机时按 cloud 从严。
    """
    if cfg.kind in UNOFFICIAL_KINDS:
        return "cloud"
    host = urllib.parse.urlparse(cfg.base_url or "").hostname or ""
    return "local" if host in _LOOPBACK_HOSTS else "cloud"


def chain_scope(configs) -> str:
    """启用链整体作用域：链里有任一云后端即 cloud；无启用后端为 none。"""
    enabled = [c for c in configs if c.enabled]
    if not enabled:
        return "none"
    return "cloud" if any(backend_scope(c) == "cloud" for c in enabled) else "local"


# (正则, 人话原因)：命中即跳过，原因进 status 给用户看，不含内部标识符
_CLIPBOARD_SKIP_PATTERNS = (
    (re.compile(r"^\d{4}$|^\d{6}$"), "像验证码，已跳过不翻译"),
    (
        re.compile(r"(?i)password|passwd|verification code|one[- ]time code"),
        "含密码或验证码字样，已跳过不翻译",
    ),
    (re.compile(r"密码|验证码|校验码"), "含密码或验证码字样，已跳过不翻译"),
    (re.compile(r"(?i)^(sk-|ghp_|github_pat_|akia|bearer\s)"), "像密钥或令牌，已跳过不翻译"),
    (re.compile(r"(?i)^https?://\S+$"), "只是链接，已跳过不翻译"),
    (re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$"), "只是邮箱地址，已跳过不翻译"),
)

CLIPBOARD_MIN_LEN = 2
CLIPBOARD_MAX_LEN = 4000
# 纯 ASCII 短文本（如 Press Enter）在云后端下多半是界面/聊天碎片；
# 本地后端不外发，照常翻（小助 2026-12-23 定）。
CLIPBOARD_ASCII_SHORT_LEN = 40


def clipboard_skip_reason(text: str, scope: str = "cloud") -> str:
    """返回跳过原因（人话）；空串表示放行。过滤在入队之前，垃圾不挤队列。"""
    t = (text or "").strip()
    if len(t) < CLIPBOARD_MIN_LEN:
        return "太短，已跳过不翻译"
    if len(t) > CLIPBOARD_MAX_LEN:
        return "太长，已跳过不翻译"
    for pattern, reason in _CLIPBOARD_SKIP_PATTERNS:
        if pattern.search(t):
            return reason
    if scope == "cloud" and len(t) <= CLIPBOARD_ASCII_SHORT_LEN and t.isascii():
        return "纯英文短文本，云端翻译已跳过"
    return ""


def default_clipboard_reader():
    """返回读剪贴板的 callable；平台不支持返回 None（不假装能读）。"""
    if sys.platform == "win32":
        return _read_clipboard_win32
    if sys.platform == "darwin" and shutil.which("pbpaste"):
        return lambda: (
            subprocess.run(
                ["pbpaste"], capture_output=True, text=True, timeout=10, check=False
            ).stdout
        )
    for cmd in (
        ["wl-paste", "--no-newline"],
        ["xclip", "-selection", "clipboard", "-o"],
        ["xsel", "--clipboard", "--output"],
    ):
        if shutil.which(cmd[0]):
            return lambda c=cmd: (
                subprocess.run(c, capture_output=True, text=True, timeout=10, check=False).stdout
            )
    return None


def _read_clipboard_win32() -> str:
    """ctypes 直读 Win32 剪贴板（CF_UNICODETEXT），不再每轮起外部进程。

    Linux 上无法真验，Windows 真机待 Genna 验收（进程树无外部 shell）。
    读不到（被别的程序占用/无文本）返回空串，不抛错杀监听。
    """
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.GetClipboardData.argtypes = [wintypes.UINT]
    user32.GetClipboardData.restype = wintypes.HANDLE
    kernel32.GlobalLock.argtypes = [wintypes.HANDLE]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HANDLE]
    if not user32.OpenClipboard(None):
        return ""
    try:
        handle = user32.GetClipboardData(13)  # CF_UNICODETEXT
        if not handle:
            return ""
        ptr = kernel32.GlobalLock(handle)
        if not ptr:
            return ""
        try:
            return ctypes.wstring_at(ptr)
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()


class ClipboardWatcher:
    """轮询剪贴板，去重后回调。reader 可注入（测试 mock / 平台实现）。"""

    def __init__(self, on_text, *, reader=None, interval=0.8, queue_size=8, scope="cloud"):
        self.on_text = on_text
        self.reader = reader if reader is not None else default_clipboard_reader()
        self.interval = interval
        self._stop = threading.Event()
        self._thread = None
        self._worker = None
        # 翻译回调可能走慢网络：监听线程只入队，单工作线程串行消费，
        # 慢后端不再钉死剪贴板轮询。队列满丢最旧并计数（原文已过期，
        # 补翻旧句不如跟上新句），丢弃数在 status 里可见。
        self._queue: queue.Queue[str] = queue.Queue(maxsize=max(1, queue_size))
        self.dropped_total = 0
        self.scope = scope
        self.skipped_total = 0
        self.last_skip_reason = ""
        self._last = ""
        self.last_error = ""

    @property
    def available(self):
        return self.reader is not None

    def poll_once(self) -> bool:
        if not self.available:
            self.last_error = "本机没有可用的剪贴板读取方式"
            return False
        try:
            text = (self.reader() or "").strip()
        except Exception as e:  # 读失败不杀监听，记下来给 status
            self.last_error = str(e)
            return False
        if not text or text == self._last:
            return False
        self._last = text
        reason = clipboard_skip_reason(text, self.scope)
        if reason:
            self.skipped_total += 1
            self.last_skip_reason = reason
            return False
        try:
            self._queue.put_nowait(text)
        except queue.Full:
            try:
                self._queue.get_nowait()
                self._queue.task_done()
            except queue.Empty:
                pass
            self.dropped_total += 1
            self._queue.put_nowait(text)
        return True

    def _work(self):
        while not self._stop.is_set():
            try:
                text = self._queue.get(timeout=0.2)
            except queue.Empty:
                continue
            try:
                self.on_text(text)
            except Exception as e:  # 回调失败不杀工作线程
                self.last_error = str(e)
            finally:
                self._queue.task_done()

    def wait_idle(self, timeout=5.0) -> bool:
        """等队列消费完（测试与停机用）。"""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._queue.unfinished_tasks == 0:
                return True
            time.sleep(0.01)
        return self._queue.unfinished_tasks == 0

    def start(self):
        if not self.available:
            return self.status()
        if self._thread and self._thread.is_alive():
            return self.status()
        self._stop.clear()
        # 启动时先记下当前剪贴板，不把旧内容当新原文翻
        try:
            self._last = (self.reader() or "").strip()
        except Exception:
            self._last = ""
        self._stop.clear()
        self._worker = threading.Thread(target=self._work, daemon=True, name="clipboard-translate")
        self._worker.start()
        self._thread = threading.Thread(target=self._run, daemon=True, name="clipboard-watch")
        self._thread.start()
        return self.status()

    def _run(self):
        while not self._stop.wait(self.interval):
            self.poll_once()

    def stop(self):
        self._stop.set()
        self._last = ""  # 清记忆：重开后同一句复制仍能触发
        # 暂停即清队列：还没开始翻的旧句不再补翻（已交给回调的那一条无法召回）
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break
            self._queue.task_done()
        return self.status()

    def status(self):
        return {
            "available": self.available,
            "running": bool(self._thread and self._thread.is_alive() and not self._stop.is_set()),
            "queued": self._queue.qsize(),
            "dropped_total": self.dropped_total,
            "skipped_total": self.skipped_total,
            "last_skip_reason": self.last_skip_reason,
            "backend_scope": self.scope,
            "detail": self.last_error
            or (
                "剪贴板监听中，复制日文即自动翻译"
                if self.available
                else "本机没有可用的剪贴板读取方式（Linux 需 wl-paste/xclip/xsel）"
            ),
        }


class OcrSource:
    """OCR 原文来源接口（未实现）：截屏区域 + OCR 引擎待选型，标注不假装。"""

    available = False

    def status(self):
        return {
            "available": False,
            "running": False,
            "detail": "OCR 来源未实现：截屏区域选择与 OCR 引擎（本地模型/系统 OCR）待选型",
        }

    def start(self):
        raise TranslateError("ocr_not_implemented", self.status()["detail"])
