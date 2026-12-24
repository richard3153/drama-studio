"""Drama Studio 后端包：进程级的两处"原生崩溃"兜底（#384）。


一、**PyYAML 的 C 加速器在本机 Python 3.13 上会随机把整个后端进程打死**
（`Fatal Python error: Illegal instruction`，崩在 `yaml/_yaml` 的
`scanner.py: next_possible_simple_key`）。实测栈：`settings.get()`
→ `yaml.safe_load()` ← `ComfyUIAdapter._run_locked`，即每张图开工前读一次配置；
跑到第 2 张时整进程消失，前端看到的就是"服务重启导致中断"。

历史上那一堆"后端莫名崩溃 / P25 batch_plates 33 镜全停 / 59 条任务腰斩在 40/55"
都是它。C 扩展只影响解析速度（这份配置几百行，纯 Python 也就毫秒级），
所以这里把它屏蔽掉 —— 在 `sys.modules` 里占一个 `None`，`yaml/cyaml.py` 的
`from yaml._yaml import ...` 就会抛 ImportError，PyYAML 自动回退纯 Python 实现。
必须放在包初始化里：任何模块 `import yaml` 之前先执行。


二、**httpx 每建一个 client 都会走 `ssl.create_default_context()`，本机在这条路径上
随机 `Windows fatal exception: access violation`**（栈：`ssl.py:731 create_default_context`
← `httpx/_config.py:40` ← `httpx/_transports/default.py`）。轮询循环里
`async with httpx.AsyncClient(...)` 每 2 秒建一次，一张图 4 分钟就是 120 次 ——
实测后端在第 2–3 张锚点图时整进程消失（0xc0000005）。

本程序所有 HTTP 都打 127.0.0.1 明文（ComfyUI 8188 / Ollama 11434），
**根本不需要证书校验**。所以把 httpx 的 SSL 上下文工厂换成"只造一次、不校验"的
极简 context：不读系统证书库、不枚举证书，从根上绕开崩溃路径。
（`default.py` 是 `from .._config import create_ssl_context`，名字已绑在它自己的
命名空间里，所以两处都要改。）
"""
import ssl as _ssl
import sys as _sys

# ---- 一、PyYAML C 加速器 ----
_sys.modules.setdefault("yaml._yaml", None)


# ---- 二、httpx SSL 上下文 ----
def _install_httpx_ssl_guard() -> None:
    try:
        import httpx._config as _cfg
        try:
            import httpx._transports.default as _dflt
        except Exception:      # pragma: no cover
            _dflt = None

        # 不校验的 context：一次构造，全程复用（构造本身不碰系统证书库）
        _NO_VERIFY = _ssl.SSLContext(_ssl.PROTOCOL_TLS_CLIENT)
        _NO_VERIFY.check_hostname = False
        _NO_VERIFY.verify_mode = _ssl.CERT_NONE

        def _create_ssl_context(verify=True, cert=None, trust_env=True):
            # 调用方显式传了 context 就尊重它，其余一律给"不枚举证书"的轻量 context
            if isinstance(verify, _ssl.SSLContext):
                return verify
            return _NO_VERIFY

        _cfg.create_ssl_context = _create_ssl_context
        if _dflt is not None:
            _dflt.create_ssl_context = _create_ssl_context
    except Exception:          # pragma: no cover - 兜底，绝不因加固失败起不来
        pass


_install_httpx_ssl_guard()