# cython: language_level=3
"""服务器可达性探测（三段业务探测）。

从 client.py 顶部剥离（重构"剥叶子"，2026-12-01）：这是门面选路前的服务器探活
工具，依赖三个通道 API 类（std/ex/mac），层级在通道层之上。client.py 仍从本模块
再导出，``from tdxpy.client import _business_ping`` 等旧引用不变。

（注：未并入 health.py——health 是"零依赖纯状态机"，探测需要拉起真实 API 类，
两者职责不同，混入会破坏 health 的离线可测纯净性。）
"""

import time

from tdxpy.exhq import TdxExHq_API
from tdxpy.hq import TdxHq_API
from tdxpy.mac import TdxMac_API

_PROBE_FLOWS = {
    # kind → (API 类, 业务命令方法名或 None, 命令参数)
    # mac 无显式查询方法——connect 内置的老三条 SETUP 即 3 条真实业务命令往返
    "std": (TdxHq_API, "get_security_count", (0,)),
    "ex": (TdxExHq_API, "get_instrument_count", ()),
    "mac": (TdxMac_API, None, ()),
}


def _business_ping(host, port, timeout, kind="std", detail=False):
    """三段业务探测（F1.3）：TCP 连接 → 协议握手（connect 内置 setup）→ 轻量业务命令。

    探测不再是纯 TCP——必须真实完成协议握手并成功执行一条轻量业务命令
    （std=证券数量、ex=品种数量、mac=老三条 SETUP），防"能建 TCP 但返回
    空/垃圾响应"的假活服务器被误选为最快。

    :param kind: 通道类型 "std"/"ex"/"mac"（决定 API 类与探测命令）
    :param detail: True 时返回 ``(latency_or_None, stage)`` 供测试分类断言；
        stage ∈ {"tcp", "connect", "probe", "ok"}——tcp=TCP 建连失败、
        connect=握手/setup 失败、probe=业务命令失败
    :return: 成功返回总耗时（秒）；失败返回 None
    """
    api_cls, method, args = _PROBE_FLOWS.get(kind, _PROBE_FLOWS["std"])
    stage = "tcp"
    api = None
    try:
        t0 = time.monotonic()
        api = api_cls(multithread=False, heartbeat=False)
        stage = "connect"
        if not api.connect(host, port, time_out=timeout):
            return (None, stage) if detail else None
        stage = "probe"
        if method is not None:
            count = getattr(api, method)(*args)
            if not count or int(count) <= 0:
                return (None, stage) if detail else None
        latency = time.monotonic() - t0
        return (latency, "ok") if detail else latency
    except Exception:  # 探测对任何失败一律静默降级为不可达
        return (None, stage) if detail else None
    finally:
        if api is not None:
            try:
                api.disconnect()
            except Exception:  # noqa: BLE001
                pass
