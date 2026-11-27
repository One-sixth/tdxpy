# cython: language_level=3
"""统一门面 TdxClient：以"更好用、更易用、更易理解"为唯一标准的重塑层。

symbol 语法（2026-09-17 点分式定版，唯一格式）："{市场}.{代码}"，只按第一个 "." 拆分。

- 市场段：strip + lower 后查表——
  1. 标准市场 sh/sz/bj（含 "上海"/"深圳"/"北京"/"北交所" 等中文昵称）→ 7709 通道；
  2. 扩展市场 EX_MARKET_ALIASES 别名（us/美股/hk/main/上期所/zce…，
     全表 tdxpy.markets.ex_market_table() 离线查、client.ex_markets() 实时查）→ 7727 通道；
  3. 都不命中 → raise（教学式错误消息）。
- 代码段：strip 后原样传递（不改大小写），允许数字/字母/下划线
  （601919 / 01398 / AAPL / A_IXIC / cu2510），允许代码段内再含点。
- hk 市场段先细分：5 位数字=主板 31（hk.01398）、"08" 开头=创业板 48（hk.08001）、
  非数字=香港指数 27（hk.HSI，服务器侧大写）。
- 指数自动路由（2026-11-28 统一口径）：bars() 按 get_security_type 的品种类型分支
  （INDEX_TYPES→指数命令、其余已登记→个股命令、未知段 raise）——个股命令对指数返回
  12 字节尾部 bar，按个股格式解析会错位出垃圾数据；SH881/SZ395 不再静默错数据。
- 旧写法一律报错：裸代码（"601919"）、旧式无点前缀（"sh601919"）、
  品种定位方法的 market 参数（已物理删除；ex_instruments 的 market 是查询主体，保留）。

公开方法路由矩阵：

| 方法 | std 7709 | ex 7727 |
|---|---|---|
| bars | get_security_bars（指数段自动 get_index_bars） | get_instrument_bars（700/页） |
| bars_range | raise（EX 专属） | get_history_instrument_bars_range |
| minute | get_minute_time_data | 同名 EX 命令 |
| minute_history | get_history_minute_time_data | 同名 EX 命令 |
| ticks | get_history_transaction_data（std 2000/页，自适应降档） | 同名 EX 命令（1800/页） |
| quotes | get_security_quotes 批量（≤80/次） | get_instrument_quote 逐只 |
| xdxr / finance | 支持 | raise（协议级无此数据） |
| ex_markets / ex_instruments | — | EX 市场清单 / 合约列表 |

其余要点：

- period 用字符串："1min"/"5min"/"15min"/"30min"/"1h"/"day"/"week"/"month"。
- adjust 服务端复权："qfq"/"hfq"/None（仅标准市场；EX 无服务端复权，须 None）。
- all_pages=True 自动翻页拉全量（page_size ≤ 单次上限，max_pages 防失控）。
- ticks(date=None) 内部走历史分笔接口传当天日期——绕开当日分笔接口的
  交易时段限制（time_frame），盘后同样可用。
- 标准市场（7709）与扩展市场（7727）双连接懒加载：用到 EX 品种才连 EX。
- TdxClient.auto() 并发测速选优；断线自动重建连接重试一次。
"""

import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import pandas as pd

from tdxpy.exceptions import CODE_POOL_EXHAUSTED, TdxConnectionError
from tdxpy.exceptions import TdxFunctionCallError
from tdxpy.exhq import TdxExHq_API
from tdxpy.health import health_rank, health_update
from tdxpy.constants import INDEX_TYPES, NON_INDEX_TYPES
from tdxpy.helper import get_security_coefficient, get_security_type
from tdxpy.hq import TdxHq_API
from tdxpy.ex_mac import TdxMacEx_API
from tdxpy.logger import logger
from tdxpy.mac import TdxMac_API
from tdxpy.markets import EX_MARKET_NAMES, StdMarket, resolve_ex_market

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

# 周期/复权常量与解析函数已剥离到 ``tdxpy.facade_params``（重构"剥叶子"，2026-12-01）。
# 保留模块级再导出，``from tdxpy.client import normalize_period`` 等旧引用不变。
from tdxpy.facade_params import (  # noqa: E402,F401
    ADJUST_MAP,
    PERIOD_ALIASES,
    PERIOD_MAP,
    normalize_adjust,
    normalize_date,
    normalize_period,
    resolve_mac_period,
    resolve_std_period,
)

# 服务器池清单已剥离到 ``tdxpy.servers``（重构"剥叶子"，2026-12-01）。
# 保留模块级再导出，``from tdxpy.client import STD_SERVERS`` 等旧引用不变。
from tdxpy.servers import (  # noqa: E402,F401  （本行位于常量区，import 放此处符合原布局）
    EX_SERVERS,
    MAC_EX_SERVERS,
    MAC_SERVERS,
    STD_SERVERS,
)

#: 实时五档单次上限
MAX_QUOTES_PER_CALL = 80

#: 分笔/K线单页上限（std）。K 线服务器硬上限 800（超限「整请求失败」），
#: 因此 K 线/退市股必须 ≤800；分笔上限更宽（2000），见 TICK_PAGE_SIZE。
MAX_PAGE_SIZE = 800

#: std 历史分笔单页上限（服务器实测硬上限 2000，超限会「静默截断」）
TICK_PAGE_SIZE = 2000

#: EX 分笔单页上限
EX_PAGE_SIZE = 1800

#: EX K 线单页上限
EX_BARS_PAGE_SIZE = 700

# ``_is_auction_order``（竞价委托判定：bs_flag=8 = 集合竞价委托，vol 为累计值；
# 2026-11-20 起按解码后的 ``bs_label == "竞价委托"`` 过滤）已随翻页工具箱剥离到
# ``tdxpy.pagination``（见下方再导出）。


#: MAC 逐笔列结构（空结果补列用；与 MacTicksCmd.parseResponse 输出一致）
_MAC_TICK_COLS = [
    "time", "price", "vol", "hour", "minute", "second",
    "asset_class", "bs_label", "direction", "bs_second", "time_bs",
    "variant_1_kind", "trades", "avg_price", "position_change", "amount",
    "unknow_1", "unknow_2", "unknow_bytes",
]

#: std 逐笔列结构（空结果补列用；与两个 std 分笔 parser 输出一致）
STD_TICK_COLS = [
    "time", "price", "vol", "asset_class", "bs_label", "direction",
    "bs_second", "time_bs", "variant_1_kind", "trades",
    "avg_price", "position_change", "amount", "unknow_1", "unknow_2", "unknow_bytes",
]

#: EX 逐笔列结构（空结果补列用；0x0FC6 输出，含 nature 拆分）
#: 2026-11-29 拼音字段全改：zengcang→position_change 持仓变化量、
#: natrue_name/nature_name→position_label 开平性质标签、新增 second 真实秒。
EX_TICK_COLS = [
    "date", "hour", "minute", "second", "price", "vol",
    "position_change", "position_label", "direction", "nature",
    "nature_mark", "nature_value", "amount", "unknow_bytes",
]



# ---------------------------------------------------------------------------
# 点分式 symbol 解析（2026-09-17 定版：唯一格式 "{市场}.{代码}"）
# ---------------------------------------------------------------------------

# 点分式 symbol 解析已剥离到 ``tdxpy.symbols``（重构"剥叶子"，2026-12-01）。
# 保留模块级再导出，``from tdxpy.client import _parse_symbol`` 等旧引用不变。
from tdxpy.symbols import (  # noqa: E402,F401
    HK_EX_MARKET_GROWTH,
    HK_EX_MARKET_INDEX,
    HK_EX_MARKET_MAIN,
    INDEX_CODE_PREFIXES,
    _DELISTED_PREFIX_MARKET,
    _is_index_code,
    _normalize_delisted_symbol,
    _parse_symbol,
    _resolve_hk,
)



# 翻页/校验/守卫工具箱已剥离到 ``tdxpy.pagination``（重构"剥叶子"，2026-12-01）。
# 保留模块级再导出，``from tdxpy.client import _paginate_adaptive`` 等旧引用不变。
from tdxpy.pagination import (  # noqa: E402,F401
    _index_board_code,
    _is_auction_order,
    _page_stall_guard,
    _paginate_adaptive,
    _rows_to_df,
    _sorted_df,
    _validate_batch_quotes,
)

# 服务器探测已剥离到 ``tdxpy.probe``（重构"剥叶子"，2026-12-01）。
# 保留模块级再导出，``from tdxpy.client import _business_ping`` 等旧引用不变。
# ⚠️ ``_PROBE_FLOWS`` 是**可变模块状态的影子绑定**：``_business_ping`` 读的是
# ``tdxpy.probe._PROBE_FLOWS``；测试/工具要替换探针流请 patch ``tdxpy.probe._PROBE_FLOWS``，
# 改 ``tdxpy.client._PROBE_FLOWS`` 不会生效（测试会静默变"没 patch"）。
from tdxpy.probe import (  # noqa: E402,F401
    _PROBE_FLOWS,
    _business_ping,
)

# ---------------------------------------------------------------------------
# 门面
# ---------------------------------------------------------------------------

class TdxClient:
    """通达信数据统一门面（标准市场 + 扩展市场，点分式 symbol）。

    用法::

        client = TdxClient.auto()            # 自动测速选优
        client.bars("sh.601919", period="1min", count=100)
        client.bars("us.AAPL")               # 美股（EX 7727 自动路由）
        client.ticks("sh.601919", date="2020-01-02")
        client.quotes(["sh.600519", "us.AAPL"])   # 混合列表实时快照

        with TdxClient(host="111.229.247.189") as client:
            client.bars("上期所.cu2510", period="1min")
    """

    STD_SERVERS = STD_SERVERS
    EX_SERVERS = EX_SERVERS
    MAC_SERVERS = MAC_SERVERS
    MAC_EX_SERVERS = MAC_EX_SERVERS

    _health = {}  # 类级健康分字典 {(host, port): HealthState}——跨实例/跨 auto() 共享

    def __init__(self, host=None, port=7709, ex_host=None, ex_port=7727,
                 mac_host=None, mac_port=7709, mac_ex_host=None, mac_ex_port=7727,
                 heartbeat=True, timeout=10.0, f10_category_ttl=3600.0):
        """
        :param host: 标准市场服务器；None 时首次调用自动测速选优
        :param ex_host: 扩展市场服务器；None 时首次调用 EX 品种自动测速选优
        :param mac_host: MAC 通道服务器；None 时首次调用 MAC 品种自动测速选优
        :param mac_ex_host: MAC EX 通道服务器；None 时首次调用 MAC EX 品种自动测速选优
        :param heartbeat: 是否开启协议心跳保活
        :param timeout: 连接/读写超时（秒）
        :param f10_category_ttl: F10 分类列表缓存秒数（分类变化频率低，默认 1h）
        """
        self._host = host
        self._port = port
        self._ex_host = ex_host
        self._ex_port = ex_port
        self._mac_host = mac_host
        self._mac_port = mac_port
        self._mac_ex_host = mac_ex_host
        self._mac_ex_port = mac_ex_port
        self._heartbeat = heartbeat
        self._timeout = timeout
        self._f10_category_ttl = f10_category_ttl
        self._f10_category_cache = {}  # {(market_id, code): (monotonic_ts, entries)}
        self._hq_api = None
        self._ex_api = None
        self._mac_api = None
        self._mac_ex_api = None
        self._lock = threading.Lock()  # 懒加载双重检查锁（多线程首次并发调用只建一个连接）

    # -- 构造方式 -----------------------------------------------------------

    @classmethod
    def auto(cls, timeout=2.0, heartbeat=True, servers=None, ex_servers=None, call_timeout=10.0):
        """并发测速选优后创建客户端。

        ⚠️ 内部用 ThreadPoolExecutor 并发测速——**只应在主线程调用**；
        在已开线程池的 worker 线程里再调 auto() 会嵌套卡死（2026-10-19 实测
        CPU 0% 零进度）。多 worker 场景：主线程 auto() 选优后取
        `client._host/_port` 传给 worker，worker 直接 `TdxClient(host, port)` 构造。

        :param timeout: 单服务器探测超时（秒）
        :param servers: 覆盖默认标准市场服务器池 [(host, port), ...]
        :param ex_servers: 覆盖默认扩展市场服务器池
        """
        best = cls._pick(servers or cls.STD_SERVERS, timeout, kind="std")
        best_ex = cls._pick(ex_servers or cls.EX_SERVERS, timeout, kind="ex")
        return cls(host=best[0], port=best[1], ex_host=best_ex[0], ex_port=best_ex[1],
                   heartbeat=heartbeat, timeout=call_timeout)

    @classmethod
    def _pick(cls, servers, timeout, kind="std"):
        """并发业务探测选优（三段判定 + 健康分排序），返回最优 (host, port)。

        F1.3：每台服务器须通过 TCP→握手→轻量业务命令三段判定才算可达；
        F1.4：结果写入类级健康分（冷却期节点让位健康节点，全池冷却时
        仍兜底选延迟最优者）。
        """
        with ThreadPoolExecutor(max_workers=len(servers)) as pool:
            latencies = list(pool.map(lambda s: _business_ping(s[0], s[1], timeout, kind), servers))
        now = time.monotonic()
        candidates = []
        for (host, port), latency in zip(servers, latencies):
            # 读-改-写非原子：并发 _pick 间可能 lost update——benign（健康分
            # 自纠正，下次探测重新记账；CPython GIL 下单条 dict 赋值原子，
            # 字典结构不会损坏），不加锁。
            state = health_update(cls._health.get((host, port)), latency is not None, latency, now)
            cls._health[(host, port)] = state
            if latency is not None:
                candidates.append(((host, port), state))
        ranked = health_rank(candidates, now)
        if not ranked:
            raise TdxConnectionError(
                f"所有服务器均不可达：{servers}", code=CODE_POOL_EXHAUSTED
            )
        return ranked[0][0]

    # -- 连接管理 ------------------------------------------------------------
    def _ensure_hq(self):
        if self._hq_api is None:
            with self._lock:
                if self._hq_api is None:
                    if self._host is None:
                        self._host, self._port = self._pick(self.STD_SERVERS, 2.0)
                    # 门面承诺并发安全：底层 API 显式开锁（multithread=True），
                    # 即使 heartbeat=False 连接锁也存在，多线程共享连接不撕裂。
                    # raise_exception=True：断线时命令抛 TdxFunctionCallError，
                    # _hq_call 才能捕获并重建连接（默认 False 会吞成 None，重试失效）。
                    api = TdxHq_API(multithread=True, heartbeat=self._heartbeat, raise_exception=True)
                    if not api.connect(self._host, self._port, time_out=self._timeout):
                        raise TdxConnectionError(f"无法连接标准市场 {self._host}:{self._port}")
                    self._hq_api = api
        return self._hq_api

    def _ensure_ex(self):
        if self._ex_api is None:
            with self._lock:
                if self._ex_api is None:
                    if self._ex_host is None:
                        self._ex_host, self._ex_port = self._pick(self.EX_SERVERS, 2.0, kind="ex")
                    api = TdxExHq_API(multithread=True, heartbeat=self._heartbeat, raise_exception=True)
                    if not api.connect(self._ex_host, self._ex_port, time_out=self._timeout):
                        raise TdxConnectionError(f"无法连接扩展市场 {self._ex_host}:{self._ex_port}")
                    self._ex_api = api
        return self._ex_api

    def _ensure_mac(self):
        """MAC 通道懒加载（第三连接；老三条 SETUP + MAC 服务器池，T0.4 实测门禁结论）。

        MAC 服务器池小（3 台）且测速扇出无谓，直接按列表顺序首台可用即用。
        MAC 通道固定不开心跳（标准心跳命令在 MAC 专用机上语义未验证）。
        """
        if self._mac_api is None:
            with self._lock:
                if self._mac_api is None:
                    errors = []
                    hosts = [(self._mac_host, self._mac_port)] if self._mac_host else self.MAC_SERVERS
                    for host, port in hosts:
                        api = TdxMac_API(multithread=True, heartbeat=False, raise_exception=True)
                        try:
                            if api.connect(host, port, time_out=self._timeout):
                                self._mac_host, self._mac_port = host, port
                                self._mac_api = api
                                self._health[(host, port)] = health_update(
                                    self._health.get((host, port)), True, None)
                                return self._mac_api
                        except Exception as e:  # noqa
                            errors.append(f"{host}:{e}")
                        self._health[(host, port)] = health_update(
                            self._health.get((host, port)), False, None)
                    raise TdxConnectionError(
                        "无法连接 MAC 通道服务器（老三条 SETUP + MAC 帧）："
                        + "; ".join(errors or [f"{self._mac_host}:{self._mac_port}"])
                    )
        return self._mac_api

    def _ensure_mac_ex(self):
        """MAC EX 通道懒加载（第四连接；0x2454 login + EX 帧，T0.4-EX 实测门禁结论）。

        EX 服务器池小（2 台 login 模式机）且测速扇出无谓，直接按列表顺序
        首台可用即用。通道固定不开心跳（do_heartbeat 走 EX 帧随机 K 线）。
        """
        if self._mac_ex_api is None:
            with self._lock:
                if self._mac_ex_api is None:
                    errors = []
                    hosts = ([(self._mac_ex_host, self._mac_ex_port)]
                             if self._mac_ex_host else self.MAC_EX_SERVERS)
                    for host, port in hosts:
                        api = TdxMacEx_API(multithread=True, heartbeat=False, raise_exception=True)
                        try:
                            if api.connect(host, port, time_out=self._timeout):
                                self._mac_ex_host, self._mac_ex_port = host, port
                                self._mac_ex_api = api
                                self._health[(host, port)] = health_update(
                                    self._health.get((host, port)), True, None)
                                return self._mac_ex_api
                        except Exception as e:  # noqa
                            errors.append(f"{host}:{e}")
                        self._health[(host, port)] = health_update(
                            self._health.get((host, port)), False, None)
                    raise TdxConnectionError(
                        "无法连接 MAC EX 通道服务器（0x2454 login + EX 帧）："
                        + "; ".join(errors or [f"{self._mac_ex_host}:{self._mac_ex_port}"])
                    )
        return self._mac_ex_api

    def _close_hq(self):
        # 与 _ensure_hq 同一把锁：避免 close 与首次连接并发时
        # 新连接引用被清掉导致 socket 泄漏（2026-09-20 复审加固）
        with self._lock:
            if self._hq_api is not None:
                try:
                    self._hq_api.disconnect()
                except Exception:  # noqa
                    pass
                self._hq_api = None

    def _close_ex(self):
        with self._lock:
            if self._ex_api is not None:
                try:
                    self._ex_api.disconnect()
                except Exception:  # noqa
                    pass
                self._ex_api = None

    def _close_mac(self):
        with self._lock:
            if self._mac_api is not None:
                try:
                    self._mac_api.disconnect()
                except Exception:  # noqa
                    pass
                self._mac_api = None

    def _close_mac_ex(self):
        with self._lock:
            if self._mac_ex_api is not None:
                try:
                    self._mac_ex_api.disconnect()
                except Exception:  # noqa
                    pass
                self._mac_ex_api = None

    def close(self):
        """关闭标准市场、扩展市场、MAC 通道与 MAC EX 通道连接。"""
        self._close_hq()
        self._close_ex()
        self._close_mac()
        self._close_mac_ex()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()

    def _hq_call(self, method, *args, **kwargs):
        """调用标准市场命令；连接类异常时重建连接重试一次。

        底层 raise_exception=True：断线时命令抛 TdxFunctionCallError（original 为
        连接类异常），一并捕获触发重建——满足"断线自动重建连接重试一次"承诺。
        """
        last_exc = None
        for _attempt in range(2):
            api = self._ensure_hq()
            try:
                return getattr(api, method)(*args, **kwargs)
            except (TdxConnectionError, TdxFunctionCallError, ConnectionError, socket.timeout, OSError) as exc:
                last_exc = exc
                self._close_hq()
        raise last_exc

    def _ex_call(self, method, *args, **kwargs):
        last_exc = None
        for _attempt in range(2):
            api = self._ensure_ex()
            try:
                return getattr(api, method)(*args, **kwargs)
            except (TdxConnectionError, TdxFunctionCallError, ConnectionError, socket.timeout, OSError) as exc:
                last_exc = exc
                self._close_ex()
        raise last_exc

    def _mac_call(self, method, *args, **kwargs):
        """调用 MAC 通道命令；连接类异常时重建连接重试一次（语义同 _hq_call）。"""
        last_exc = None
        for _attempt in range(2):
            api = self._ensure_mac()
            try:
                return getattr(api, method)(*args, **kwargs)
            except (TdxConnectionError, TdxFunctionCallError, ConnectionError, socket.timeout, OSError) as exc:
                last_exc = exc
                self._close_mac()
        raise last_exc

    def _mac_ex_call(self, method, *args, **kwargs):
        """调用 MAC EX 通道命令；连接类异常时重建连接重试一次（语义同 _hq_call）。"""
        last_exc = None
        for _attempt in range(2):
            api = self._ensure_mac_ex()
            try:
                return getattr(api, method)(*args, **kwargs)
            except (TdxConnectionError, TdxFunctionCallError, ConnectionError, socket.timeout, OSError) as exc:
                last_exc = exc
                self._close_mac_ex()
        raise last_exc

    def _std_symbol(self, symbol):
        """MAC 门面共用：解析点分式 symbol 并限定标准市场（sh/sz/bj）。"""
        kind, market_id, code = _parse_symbol(symbol)
        if kind != "std":
            raise ValueError(f"MAC 通道仅支持标准市场（sh/sz/bj），收到 {symbol!r}")
        return market_id, code

    def _ex_symbol(self, symbol):
        """MAC EX 门面共用：解析点分式 symbol 并限定扩展市场（ExMarket id 空间）。

        ⚠️ std 市场（sh/sz/bj）id 0-2 与 ExMarket id 空间**不通用**（ExMarket
        1=TEMP 临时股，0/2 无定义）——std symbol 直传会被 EX 服务器按 ExMarket
        语义错解释，实测 sh.600000/sz.000001/bj.899050 全部返回空。
        A 股数据请走 MAC 通道（mac_bars/mac_minute/mac_ticks）。
        """
        kind, market_id, code = _parse_symbol(symbol)
        if kind == "std":
            raise ValueError(
                f"MAC EX 通道仅支持扩展市场（ex），收到标准市场 symbol {symbol!r}。"
                "A 股（sh/sz/bj）请用 mac_bars/mac_minute/mac_ticks"
            )
        return market_id, code

    # -- K 线 -----------------------------------------------------------------

    def bars(self, symbol, period="day", start=0, count=100, adjust=None,
             all_pages=False, page_size=MAX_PAGE_SIZE, max_pages=None):
        """K 线万能源（std 个股/债券/基金/指数 + EX 期货/期权/外盘/港股/美股）。

        :param symbol: 点分式 "{市场}.{代码}"，如 "sh.601919"/"sh.000001"（上证指数，
                       指数段自动路由指数命令）/"us.AAPL"/"hk.01398"/"main.AL8"
        :param period: "1min"/"5min"/"15min"/"30min"/"1h"/"day"/"week"/"month"，
                       另支持参数化 N 分钟 "Nmin"（N=2~240，如 "10min"/"45min"；
                       std 通道 category=8 + parameter=N，在线实锤；秒周期暂不支持）
        :param start: 起始偏移（0=最新，向前翻页递增）
        :param count: 条数（std 单次 ≤800）
        :param adjust: None/"qfq"/"hfq"（服务端复权；仅标准市场，EX 须 None）
        :param all_pages: True 时从 start 自动翻页拉全量
        :param page_size: 翻页单页条数（std ≤800，EX ≤700）
        :param max_pages: 翻页页数上限（防失控；None=不限）
        :return: pd.DataFrame（datetime/open/close/high/low/vol/amount，按时间升序）
            ``vol`` 为第 6 字段成交量（权益类/期货=手，102 CNI=万手真量；27/62/68/69/70
            金额型指数未验证置 None）。EX 品种第 5 字段按市场分型：权益类（港美英德新/新三板/港债）
            = ``amount`` 成交额（``position`` 置 0），期货/期权/指数类 = ``position`` 持仓量
            （``amount`` 置 0）——见 ``parser/ext/ex_get_instrument_bars.py`` 登记表。
        """
        kind, market_id, code = _parse_symbol(symbol)
        # 参数化 N 分钟周期（"10min" 等）：std 通道 category=8 + parameter=N；
        # EX 通道不支持参数化——传 "10min" 这类新别名时明确 raise，不静默退化成别的周期。
        if kind == "std":
            category, param = resolve_std_period(period)
        else:
            try:
                category, param = normalize_period(period), 1
            except ValueError as e:
                raise ValueError(
                    f"EX 通道不支持参数化周期 {period!r}（仅 std 支持 Nmin）；请使用固定周期"
                ) from e

        if kind == "ex":
            if adjust is not None:
                market_name = EX_MARKET_NAMES.get(market_id, str(market_id))
                raise ValueError(f"EX 市场（{market_name}）不支持服务端复权，adjust 须为 None")
            # 页大小上限由 _paginate_adaptive 的 hard_limit 统一钳制

            def fetch(pos, cnt):
                return self._ex_call("get_instrument_bars", category, market_id, code, pos, cnt)
        else:
            adjust_id = normalize_adjust(adjust)
            # 品种类型路由（v0.2.8 统一口径）：get_security_type 按官方号段表 +
            # market 维度定品种，未知段直接 raise（fail-closed，不再静默走个股）。
            stype = get_security_type(market_id, code)
            if stype in INDEX_TYPES:
                command = "get_index_bars"
            elif stype in NON_INDEX_TYPES:
                command = "get_security_bars"
            else:
                raise ValueError(
                    f"无法路由的品种类型 {stype!r}（symbol={symbol!r}）"
                )

            def fetch(pos, cnt):
                return self._hq_call(command, category, market_id, code, pos, cnt,
                                     adjust=adjust_id, parameter=param)

        if not all_pages:
            return _sorted_df(fetch(start, count))

        frames, _, _ = _paginate_adaptive(
            fetch, page_size, start=start,
            hard_limit=EX_BARS_PAGE_SIZE if kind == "ex" else MAX_PAGE_SIZE,
            max_pages=max_pages,
            stall_key=lambda r: r.get("datetime"),
            ctx=f"bars({symbol})",
        )
        return _sorted_df(frames)

    def bars_range(self, symbol, start_date, end_date):
        """EX 专属按日期区间的 1 分钟 K 线（原 ex_history_bars_range，EX 专属）。

        单次 ~1500 根上限，区间过大请分段；仅当前在市的合约/主连（品种+L8）有效，
        已摘牌历史合约查不到。标准市场请用 bars() 的 start/count 翻页。

        :param symbol: 点分式 EX symbol，如 "main.AL8"/"上期所.cu2510"/"zce.AP510"
        :param start_date: "2020-01-22" / "20200122" / 20200122
        :param end_date: 同 start_date
        """
        kind, market_id, code = _parse_symbol(symbol)
        if kind == "std":
            raise ValueError("日期区间查询仅 EX 市场支持；标准市场请用 bars() 的 start/count 翻页")
        rows = self._ex_call("get_history_instrument_bars_range", market_id, code,
                             normalize_date(start_date), normalize_date(end_date))
        return _sorted_df(rows)

    def delisted_bars(self, symbol, start=0, count=800, all_pages=False,
                      page_size=MAX_PAGE_SIZE, max_pages=200):
        """退市股不复权日线（0x052B，2026-10 自 eltdx 移植）。

        :param symbol: 单只代码或代码列表，兼容四种写法：
                       "sz.000038"（点分式，与其他门面统一）/ "sz000038"（前缀式）
                       / "T000038"（eltdx 写法）/ "000038"（裸代码按首位推断市场，
                       92/8→BJ、6/9→SH、0/1/2/3→SZ）
        :param start: 起始偏移（0=最新一根，向前翻页递增，语义同 bars()）
        :param count: 条数（all_pages=False 时生效，≤800）
        :param all_pages: True 时从 start 正序自动翻页拉到数据尽头
        :param page_size: 翻页单页条数（≤800）
        :param max_pages: 翻页页数上限（防失控；None=不限）
        :return: 单只 → pd.DataFrame（datetime/open/close/high/low/vol/amount，时间升序）；
                 列表 → dict{标准点分代码: DataFrame}。
                 批量先全部校验归一化（含去重）再开始查询——不产生半成品结果
        """
        if isinstance(symbol, str):
            market_id, code, std_symbol = _normalize_delisted_symbol(symbol)
            return self._delisted_bars_one(market_id, code, start, count, all_pages, page_size, max_pages)

        if not isinstance(symbol, (list, tuple, set)):
            raise TypeError(f"symbol 须为字符串或字符串序列，收到 {type(symbol).__name__}")

        # 先全部校验归一化去重，再开始查询（吸收 eltdx 纪律：避免查到一半发现无效代码）
        normalized = {}
        for item in symbol:
            market_id, code, std_symbol = _normalize_delisted_symbol(item)
            normalized[std_symbol] = (market_id, code)

        if not normalized:
            raise ValueError("symbol 列表为空")

        return {
            std_symbol: self._delisted_bars_one(market_id, code, start, count, all_pages, page_size, max_pages)
            for std_symbol, (market_id, code) in normalized.items()
        }

    def _delisted_bars_one(self, market_id, code, start, count, all_pages, page_size, max_pages):
        """单只退市股查询（归一化之后）。"""
        page_size = int(page_size)  # 上限钳制由 _paginate_adaptive 的 hard_limit 统一处理

        if not all_pages:
            if not isinstance(count, int) or isinstance(count, bool) or not 0 < count <= MAX_PAGE_SIZE:
                raise ValueError(f"count 须为 1~{MAX_PAGE_SIZE} 的整数，收到 {count!r}")
            return _sorted_df(self._hq_call("get_delisted_bars", market_id, code, start, count))

        if max_pages is not None and (
            isinstance(max_pages, bool) or not isinstance(max_pages, int) or max_pages <= 0
        ):
            raise ValueError("max_pages 须为正整数或 None")

        frames, _, _ = _paginate_adaptive(
            lambda pos, cnt: self._hq_call("get_delisted_bars", market_id, code, pos, cnt),
            page_size, start=start, hard_limit=MAX_PAGE_SIZE, max_pages=max_pages,
            stall_key=lambda r: r.get("datetime"), ctx=f"delisted_bars({code})",
        )
        # 语义对齐 bars()：达到 max_pages 静默返回已拉到的部分数据（不 raise）
        return _sorted_df(frames)

    # -- 分时/分笔 ------------------------------------------------------------

    def minute(self, symbol):
        """当日分时（240 个分钟点；price/vol；EX 品种含 open_interest 持仓量，期货含夜盘）。

        :param symbol: 点分式，如 "sh.601919"/"sz.127089"/"hk.01398"/"上期所.cu2510"
        """
        kind, market_id, code = _parse_symbol(symbol)
        if kind == "ex":
            return _rows_to_df(self._ex_call("get_minute_time_data", market_id, code))
        return _rows_to_df(self._hq_call("get_minute_time_data", market_id, code))

    def minute_history(self, symbol, date=None):
        """指定交易日分时。date 缺省=今天；支持 "2020-01-02"/20200102。

        :param symbol: 点分式，如 "sh.601919"/"hk.01398"/"main.AL8"
        :param date: None=今天；"YYYY-MM-DD" / "YYYYMMDD" / 8 位整数
        """
        kind, market_id, code = _parse_symbol(symbol)
        trade_date = normalize_date(date) if date is not None else int(datetime.now().strftime("%Y%m%d"))
        if kind == "ex":
            return _rows_to_df(self._ex_call("get_history_minute_time_data", market_id, code, trade_date))
        return _rows_to_df(self._hq_call("get_history_minute_time_data", market_id, code, trade_date))

    def ticks(self, symbol, date=None, all=True, ignore_invalid_second=False,
              ignore_invalid_time=False):
        """逐笔成交。

        :param symbol: 点分式，如 "sh.601919"/"hk.01398"/"上期所.cu2510"
        :param date: None=当天（内部走历史分笔接口传今天日期，盘后/非交易时段可用）
        :param all: True 自动翻页拉全天并按时间排序（std 2000/页，ex 1800/页）；False 只取第一页
        :param ignore_invalid_second: 仅 EX 通道——秒位越界（低4位>59）默认 raise 立刻暴露
            异常；True 则该笔 second=None（不编造 0 秒），用于确认是已知合法编码后临时绕过。
            港股系（31/48/49）用「方向码×256+秒」独立编码，天然豁免此检查。
        :param ignore_invalid_time: 仅 EX 通道——时分越界（raw_time>=1440）默认 raise；
            True 则该笔 hour/minute=None（date 用 0 占位），与秒位开关对称。

        :return: pd.DataFrame。列结构分市场：
            - std: ``time(HH:MM) / price / vol`` + 解码列（``asset_class / bs_label /
              direction / bs_second / time_bs / variant_1_kind / trades /
              avg_price / position_change / unknow_1 / unknow_2 / unknow_bytes``）；
              历史分笔无笔数字段，``trades`` 恒 None
            - ex:  ``date(datetime) / hour / minute / second / price / vol /
              position_change（持仓变化量）/ position_label（开平性质标签）/
              direction / nature / nature_mark / nature_value / amount / unknow_bytes``
            无数据日期（服务器未存该日分笔）返回同列结构的空 DataFrame。

        .. note:: EX 分笔服务器仅保留数月级深度（2026-09 实测：CUL8 2026-06 仍有
           18851 条、2024-01 已为空；2026-11-11 复核深度 ~5-7 个月滚动保留），更早日期
           请用 bars_range 的 1 分钟 K 线（深度更深）。非交易日返回空属正常。
           ⚠️ 期货 EX tick 字段（2026-11-11 实测）：``price`` 为定点 ×1000（÷1000 还原）；
           ``direction`` ∈ {-1,0,1}（买/中性/卖）；``position_label`` 为开平性质中文
           （多开/多平/空开/空平/多换/空换/双开/双平/开仓/平仓/换手），由
           ``direction + position_change + vol`` 三字段推导（非黑盒：2026-11-11 实测按源码
           逻辑推导与 position_label 一致率 100%）；``nature`` 数字字段 **= 方向码×10000+秒**
           （与 MAC EX bs_flag 同构：`//10000` = 方向码 0买/1卖/2中性、`%10000` = 秒，**不直接编码开平
           性质**——开平性质由上述三字段推导，nature 数字本身只含方向+秒），并拆出
           ``nature_mark``（//10000=方向码）与 ``nature_value``（%10000=秒）两列；港股系
           （31/48/49）独立编码 0=B/256=S/512=中性（方向码×256+秒），拆分列为 None；
           ``position_change`` 为每笔持仓量**变化量**（非绝对持仓量，绝对值用 bars 的 VolInStock）。
           退市合约（已摘牌月合约）tick/日线/分钟线全空，仅主连 L8/加权 L9 可查。
        """
        kind, market_id, code = _parse_symbol(symbol)
        trade_date = normalize_date(date) if date is not None else int(datetime.now().strftime("%Y%m%d"))

        # 空结果补标准列：无数据日期（服务器未存该日分笔）返回空但列结构与有数据时
        # 一致，下游按列访问不 KeyError（2026-10-19 tick 全量任务实测踩坑）。
        if kind == "ex":
            if not all:
                rows = self._ex_call("get_history_transaction_data", market_id, code, trade_date, 0, EX_PAGE_SIZE,
                                     ignore_invalid_second=ignore_invalid_second,
                                     ignore_invalid_time=ignore_invalid_time)
                return _sorted_df(rows) if rows else pd.DataFrame(columns=EX_TICK_COLS)
            rows, _, _ = _paginate_adaptive(
                lambda pos, cnt: self._ex_call(
                    "get_history_transaction_data", market_id, code, trade_date, pos, cnt,
                    ignore_invalid_second=ignore_invalid_second,
                    ignore_invalid_time=ignore_invalid_time),
                EX_PAGE_SIZE, hard_limit=EX_PAGE_SIZE,
                stall_key=lambda r: (r.get("date"), r.get("price"), r.get("vol")),
                ctx=f"ticks(ex,{code})",
            )
            if not rows:
                return pd.DataFrame(columns=EX_TICK_COLS)
            # 分页拼接后页间逆序（start=0 取最新段，递增翻页往回翻）——统一按时间重排。
            # EX tick 字段为 date(datetime 含秒)；std 为 time(HH:MM 字符串)。
            rows.sort(key=lambda r: r["date"] if "date" in r else r["time"])
            return _sorted_df(rows)

        if not all:
            rows = self._hq_call("get_history_transaction_data", market_id, code, 0, MAX_PAGE_SIZE, trade_date)
            return _sorted_df(rows) if rows else pd.DataFrame(columns=STD_TICK_COLS)
        rows, _, _ = _paginate_adaptive(
            lambda pos, cnt: self._hq_call(
                "get_history_transaction_data", market_id, code, pos, cnt, trade_date),
            TICK_PAGE_SIZE, hard_limit=TICK_PAGE_SIZE,
            stall_key=lambda r: (r.get("time"), r.get("price"), r.get("vol")),
            ctx=f"ticks(std,{code})",
        )
        if not rows:
            return pd.DataFrame(columns=STD_TICK_COLS)
        # 同上：分页拼接页间逆序，统一按 time 重排（time 为 HH:MM 带前导零，字符串序=时间序）。
        # ⚠️ 同一分钟内的笔序依赖服务器返回顺序（分笔实为 3 秒快照聚合，HH:MM 粒度
        # 内无更细时间戳），跨页同分钟笔序不保证稳定——协议口径如此，非实现缺陷。
        rows.sort(key=lambda r: r["time"])
        return _sorted_df(rows)

    # -- MAC 通道（第三连接：老三条 SETUP + MAC 帧 + MAC 服务器池）-------------

    def mac_bars(self, symbol, period="day", start=0, count=700, adjust=None, times=None):
        """MAC 通道 K 线（0x122E；支持复权、含 amount，秒级分时周期可用）。

        与 bars() 的差异：走 MAC 服务器池（独立连接，老三条 SETUP 会话）；
        页上限 700；数据面与标准通道互相独立（部分品种两边都有，MAC 侧更新更快）。

        返回除 OHLC/vol/amount 外追加解码列（2026-11-20 TQ 官方对照）：
        ``asset_class / position / float_shares / up_count / down_count / settlement``——
        个股/基金 ``float_shares`` = 流通股本（万股/万份）；A 股指数 ``up_count``/``down_count``
        = 上涨/下跌家数（第 7 字段为 u16 对，不是 float）；期货（MAC EX）``position`` = 持仓量、
        ``settlement`` = 结算价、``amount`` 置 0（第 5 字段是持仓量不是成交额）。

        :param symbol: 点分式标准市场 symbol，如 "sh.600000"/"sz.000001"
        :param period: "1min"/"5min"/"day" 等（同 bars()）；另支持参数化 N 分钟
                      别名 "Nmin"（N=2~240，如 "10min" → 10 分钟 bar）；详见 times
        :param start: 起始偏移（0=最新一根，向前翻页递增）
        :param count: 条数（≤700）
        :param adjust: None/0=不复权，1="qfq"，2="hfq"
        :param times: 参数化 N 分钟（MAC 协议钩子，仅 1 分钟系生效）：period="1min"
                      且 times=N → N 分钟 bar（实测 2~120 全通）；None=默认 1 分钟。
                      例：mac_bars(sym, period="1min", times=5) ≡ mac_bars(sym, period="5min")。
                      ⚠️ MAC 侧编码 7=固定 1min（times 被忽略）、8=参数化 1min——
                      门面经 resolve_mac_period 自动映射，勿绕过门面直传 std cat=7
        """
        market_id, code = self._std_symbol(symbol)
        category, times_value = resolve_mac_period(period, times)
        adjust_id = normalize_adjust(adjust)
        return _sorted_df(self._mac_call("get_mac_bars", market_id, code, category, start, count, adjust_id, times_value))

    def mac_minute(self, symbol, date=None):
        """MAC 通道单日分时（0x122D；240 点含均价 avg_price，可查历史交易日）。

        与 minute_history() 的差异：走 MAC 通道（独立数据面），含均价线。

        返回追加 ``asset_class`` 与 ``position``：期货（MAC EX）第 5 字段 = u32 持仓量
        （逐分钟 OI），A 股/港股为 None；美股该字段是内部 ID 不输出。

        :param symbol: 点分式标准市场 symbol，如 "sh.600000"
        :param date: None=今天；"YYYY-MM-DD" / "YYYYMMDD" / 8 位整数
        """
        market_id, code = self._std_symbol(symbol)
        trade_date = normalize_date(date) if date is not None else 0
        return _rows_to_df(self._mac_call("get_mac_minute", market_id, code, trade_date))

    def mac_ticks(self, symbol, date=None, start=0, count=1000, drop_auction_orders=True):
        """MAC 通道逐笔成交（0x122F；秒级精度，含成交笔数 trade_count 与买卖方向 bs_flag）。

        与 ticks() 的差异：走 MAC 通道（独立数据面），时间戳精确到秒、每笔含成交笔数；
        深度实测达 2000 年（26 年，远超 std 历史分笔的 2006 年末）；
        老数据（约 2015 前）trade_count 恒 0（当年未记录该字段）。

        bs_flag 语义（2026-11-11 定案）：小值编码空间 {0,1,2,5,8}——**0=买（主动买）、
        1=卖（主动卖）、2=中性、5=盘后段（15:05–15:29）属性、8=集合竞价委托**
        （8 见 drop_auction_orders）。与 std ticks() 的 buyorsell **同编码空间**
        （sh.600000 实测值域完全一致 {0,1,2,5}，同分钟对角验证 0↔0/1↔1/2↔2/5↔5 全对角；
        0/1 方向偏置实锤：0 笔后涨 39.5% vs 跌 3.4%、1 笔后涨 3.7% vs 跌 39.9%）。
        ETF 与个股同编码空间（510300 实测同构）。
        ⚠️ 与 EX 市场（期货）编码不同——EX 侧 bs_flag = 方向码×10000+秒（见
        mac_ex_ticks），勿跨市场套用。北交所个股 bs_flag 为 {0,1,2}（沪深子集；
        5 缺失=北交所无盘后固定价格交易、8 在 MAC tick 成交序列不出现——9:25 开盘笔
        bs=2 非 8，8 推测=竞价委托未成交不入库；MAC 通道有效代码段为 920 段，430/830
        旧段全空）。
        指数 {2,3} 是独立编码空间（2=聚合笔标记非方向码，涨/跌各 49.3% 无偏置；
        3=开盘集合竞价撮合笔，09:25 每天恰 1 笔）。
        trade_count 语义按品种类型分（2026-11-11 14 品种全景实测）：个股=成交笔数、
        指数/ETF=均价×1000（同一套，非笔数）、北交所个股恒 0（数据缺失）。

        解码列（2026-11-20 引入，同日晚间起原始 ``trade_count`` / ``bs_flag`` 不再输出）：
        按品种类型输出 ``asset_class / bs_label / direction / bs_second / time_bs /
        variant_1_kind / trades / avg_price / position_change / amount / unknow_1 / unknow_2``——
        ``amount``（成交额元，指数 vol 改造后承载真值：A股指数 vol_raw×100、HK27 vol_raw×1000；
        个股/ETF/债券为 None）
        个股得 ``trades``（成交笔数）、ETF 与指数得 ``avg_price``（trade_count÷1000；
        注意 ETF 盘后固定价格段 bs_flag=5 该字段转为成交笔数，此时输出 ``trades``）、
        北交所 ``trades`` 恒 0（数据缺失）；``direction`` ∈ {-1 卖, 0 中性, 1 买}，
        盘后(5)/竞价委托(8)/指数聚合笔不编码方向（None）。解不出来的原始码值按自增编号
        写入 ``unknow_1``（方向字段）/ ``unknow_2``（计数字段）。``unknow_bytes`` 为
        整帧未被解析的字节（``"offset:length=hex"`` 片段，多段 ``;`` 分隔），便于回头调查
        帧头/尾部。规则见 ``tdxpy.tick_fields``。

        :param symbol: 点分式标准市场 symbol，如 "sh.600000"
        :param date: None=今天；"YYYY-MM-DD" / "YYYYMMDD" / 8 位整数
        :param start: 起始偏移（0=最新一笔，向前翻页递减；单页 ≤1000）
        :param count: 条数（≤1000）
        :param drop_auction_orders: True（默认）剔除集合竞价委托记录（已解码品种按
                ``bs_label == "竞价委托"``；未解码品种按原始码值 8 兜底——小值空间口径，
                期货/指数不适用），非成交、vol 为累计值，计入会虚高 Σvol 20%~160%
                （2026-11-04 吸收自 pytdxdata 0.6.5 实测）；过滤后行数可少于 count。
                False 保留原始记录
        """
        market_id, code = self._std_symbol(symbol)
        trade_date = normalize_date(date) if date is not None else 0
        rows = self._mac_call("get_mac_ticks", market_id, code, trade_date, start, count)

        if not rows:
            # 空结果补标准列（含解码列）：下游按列访问不 KeyError（与 ticks() 同约定）
            return pd.DataFrame(columns=_MAC_TICK_COLS)

        if drop_auction_orders:
            # 逐笔无自动翻页（单页调用），此处过滤不影响任何翻页终止语义
            # 2026-11-20：原始 bs_flag 不再输出，改按解码后的 bs_label 过滤；
            # 未解码品种按原始码值 8 兜底（见 _is_auction_order）
            rows = [r for r in rows if not _is_auction_order(r)]
            if not rows:
                return pd.DataFrame(columns=_MAC_TICK_COLS)

        return _rows_to_df(rows)

    # -- MAC EX 通道（第四连接：0x2454 login + EX 帧 + EX 服务器池）-------------
    # 港股/美股/全球指数/国内期货扩展行情；symbol 仅扩展市场（ExMarket id 空间）。

    def mac_ex_bars(self, symbol, period="day", start=0, count=700, adjust=None, times=None):
        """MAC EX 通道 K 线（0x122E；港股/美股/指数/期货，含复权与成交额/持仓量/结算价）。

        与 bars()/mac_bars() 的差异：走 MAC EX 服务器池（独立连接，0x2454 login
        会话 + 帧首字节 0x01）；symbol 仅扩展市场
        （"hk.01398"/"us.AAPL"/"hk.HSI"/"上期所.RBL8"…）——std 市场（sh/sz/bj）
        id 与 ExMarket 空间不通用，A 股请走 mac_bars/mac_minute/mac_ticks。
        实测深度：美股日线 ~6945 根（1999-03 起）、港股 ~3500 根（2012-07 起）、
        期货主力连续 ~3171 根（2013-09 起）；页上限 700。

        字段分型（2026-11-20 TQ 官方对照）：期货第 5 字段 = 持仓量（``position``）、
        第 7 = 结算价（``settlement``）、``amount`` 置 0；港股/美股第 5 = 成交额、
        第 7 = 流通股本（``float_shares``，万股）；恒指第 7 字段为 0。

        :param symbol: 点分式 symbol，仅扩展市场（ex）
        :param period: "1min"/"5min"/"day" 等（同 bars()）；period="1min"+times=N
                       → 参数化 N 分钟（与 mac_bars 同钩子）
        :param adjust: None/0=不复权，1="qfq"，2="hfq"
        """
        market_id, code = self._ex_symbol(symbol)
        category, times_value = resolve_mac_period(period, times)
        adjust_id = normalize_adjust(adjust)
        return _sorted_df(self._mac_ex_call("get_ex_bars", market_id, code, category, start, count, adjust_id, times_value))

    def mac_ex_minute(self, symbol, date=None):
        """MAC EX 通道单日分时（0x122D；港股 330 点/期货 345 点含夜盘/含均价线）。

        期货与期权追加 ``position``（逐分钟持仓量，期货末点 = 当日官方 VolInStock；
        期权实测 50ETF 购 2800 = 30,608、HO 期权 = 21）；港股/美股该字段非行情数据（None）。

        :param symbol: 点分式 symbol，仅扩展市场（ex；std 请走 mac_minute）
        :param date: None=今天；"YYYY-MM-DD" / "YYYYMMDD" / 8 位整数
        """
        market_id, code = self._ex_symbol(symbol)
        trade_date = normalize_date(date) if date is not None else 0
        return _rows_to_df(self._mac_ex_call("get_ex_minute", market_id, code, trade_date))

    def mac_ex_ticks(self, symbol, date=None, start=0, count=1000):
        """MAC EX 通道逐笔成交（0x122F；美股/指数为分钟级聚合笔）。

        ⚠️ 期货主连/加权（2026-11-11 实测 + bs_flag 语义定案）：symbol 须交易所前缀
        （"上期所.CUL8"），"main." 前缀（市场 60）全空。**bs_flag = 方向码 × 10000 + 秒**：
        `% 10000` = 秒 [0-59]（十进制取模，非位运算；与 std 秒位精确匹配 95.7%），`// 10000`
        = 方向码（0=买 / 1=卖 / 2=中性，与 std direction 交叉纯度 86~94%）——即本通道
        实际是秒级精度，只是秒藏在 bs_flag 低位而非 time 字段（time 的 second 恒 0）。
        无开平性质/持仓字段——**期货 tick 首选 std ticks()**（EX 路由：direction/
        natrue_name/zengcang 全有且 time 字段直接秒级）；深度 ~5-7 个月（滚动保留）；
        退市合约全空（仅主连 L8/加权 L9 可查）。⚠️ A 股 MAC tick（std 市场）bs_flag
        是小值 {0,1,2,5,8}（8=集合竞价委托），没有秒位（`%10000` 不是秒）——同一字段两市场编码不同。
        trade_count 有符号 int32（2026-11-11 定案 = std zengcang 逐笔持仓变化，
        负值散布全天各时段，与 std zengcang 逐笔精确匹配 98.99%）；港股逐笔无数据（分时可用）。
        ⚠️ 跨市场覆盖（2026-11-11 14 品种全景）：bs_flag×10000+秒 编码**仅期货**
        （跨五所成立）；美股/恒指 bs_flag 为小值方向码 {0,1,2}/{2}（分钟级聚合笔），
        trade_count 恒 0（无持仓概念，字段空转）——勿跨市场套用 %10000 取秒。
        小值空间语义（2026-11-11 定案）：0=买/1=卖/2=中性/5=盘后段/8=竞价委托，
        与期货方向码 0/1/2 语义巧合一致（0买/1卖/2中性）。

        解码列（2026-11-20 引入，同日晚间起原始 ``trade_count`` / ``bs_flag`` 不再输出）：
        按 EX 市场分型输出 ``asset_class / bs_label / direction / bs_second / time_bs /
        variant_1_kind / trades / avg_price / position_change / amount / unknow_1 / unknow_2``——
        ``amount``（成交额元，仅 HK_INDEX(27) 有值=vol_raw×1000，其余 EX 市场为 None）
        期货得 ``direction``、``bs_second``（真实秒）、``time_bs`` 与
        ``position_change``（= trade_count，持仓变化）；美股/港股/指数只解出小值方向码
        （恒指 {2}=聚合笔），trade_count 恒 0 空转不出数值列；实测期权 4/6/7/8/9/67 与外盘期货
        16/17/18/23 编码同构已并入 futures（外盘逐笔 trade_count 是日级 ΔOI 错配伪值，
        0 和非 0 一律不写 position_change，真 ΔOI 走 bars().position；2026-11-30），
        仅无样本期权 5/24/26 等原始值按自增编号落 ``unknow_1`` / ``unknow_2``。
        ``unknow_bytes`` 为整帧未解析字节（``"offset:length=hex"``）。

        :param symbol: 点分式 symbol，仅扩展市场（ex；std 请走 mac_ticks）
        :param date: None=今天；"YYYY-MM-DD" / "YYYYMMDD" / 8 位整数
        :param start: 起始偏移（0=最新一笔，向前翻页递减）
        :param count: 条数（≤1000）
        """
        market_id, code = self._ex_symbol(symbol)
        trade_date = normalize_date(date) if date is not None else 0
        rows = self._mac_ex_call("get_ex_ticks", market_id, code, trade_date, start, count)
        if not rows:
            return pd.DataFrame(columns=_MAC_TICK_COLS)
        return _rows_to_df(rows)

    def mac_boards(self, board_type=0, start=0, count=100):
        """A 股板块列表（0x1231 MAC 通道；板块 + 领涨股快照，2026-10-20 实测）。

        板块码 881xxx（market=1）；board_type 实测：0=全部（total=128）/
        1=行业（total=345）；每行含 leader_*（领涨股市场/代码/名称/价格）。
        翻页：start 递增（count≤页上限 150 实测可通）。

        :param board_type: 板块类别（0=全部 / 1=行业；其余类别语义待探）
        :param start: 起始偏移
        :param count: 条数
        """
        return _rows_to_df(self._mac_call("get_mac_boards", board_type, start, count))

    def mac_ex_boards(self, board_type=0, start=0, count=100):
        """港股板块列表（0x1231 MAC EX 通道；板块码 HK0xxx，market=70）。

        每行含 leader_*（领涨股市场 31/48/代码/名称/价格）；翻页同 mac_boards。
        """
        return _rows_to_df(self._mac_ex_call("get_ex_boards", board_type, start, count))

    def mac_ex_quotes(self, symbols, bits=None, on_missing="warn"):
        """EX 批量报价（0x122B EX 帧；港股/美股/指数/期货，≤80 只/页自动分批）。

        :param symbols: 点分式 symbol 或其列表，如 "hk.01398"/"us.AAPL"/"hk.HSI"
                       （市场别名见 ex_markets()；std 市场不支持——走 mac_quotes）
        :param bits: 请求字段位（默认 0x00~0x07 八位全字段）
        :param on_missing: 缺失处理（2026-11-05 MEDIUM⑤）：默认 "warn" 告警缺失
                          名单与全零占位行；"raise" 缺失即 ValueError；"ignore"。
                          ⚠️ EX 侧无行对应承诺——服务器可丢弃无报价成员（实测
                          6 请求回 5），返回行数 ≤ 请求数属正常（告警不炸）
        :return: DataFrame（market/code/name/pre_close/open/high/low/close/vol/
                volume_ratio/amount）

        例：mac_ex_quotes(["hk.01398", "hk.00700", "us.AAPL", "hk.HSI"])
        """
        if isinstance(symbols, str):
            symbols = [symbols]
        if not symbols:
            return _rows_to_df([])
        pairs = [self._ex_symbol(s) for s in symbols]  # (ex_market_id, code)
        pages = []
        for i in range(0, len(pairs), 80):
            batch = pairs[i:i + 80]
            page = _rows_to_df(self._mac_ex_call("get_ex_batch_quotes", batch, bits))
            _validate_batch_quotes(batch, page, on_missing=on_missing, ctx="mac_ex_quotes/0x122B")
            pages.append(page)
        if len(pages) == 1:
            return pages[0]
        return pd.concat(pages, ignore_index=True)


    def mac_members(self, board, sort_type=0, start=0, count=80):
        """板块成分报价（0x122C MAC 通道；成分跨深沪北市场，2026-10-20 实测）。

        :param board: 板块码 '881248'（自动换算 881xxx→2xxxx；也可传换算后 int）
        :param sort_type: 排序方式（0=默认序，其余语义待探）
        :param start: 翻页偏移
        :param count: 条数
        """
        return _rows_to_df(self._mac_call("get_mac_board_members", board, sort_type, start, count))

    def mac_auction(self, symbol, start=0, count=100):
        """集合竞价逐笔（0x123D MAC 通道；09:15-09:25 3 秒一条，末条价格=开盘价）。

        :param symbol: 标准市场 symbol（sh.600000 / sz.000001）
        """
        market_id, code = self._std_symbol(symbol)
        return _rows_to_df(self._mac_call("get_mac_auction", market_id, code, start, count))

    def mac_unusual(self, market=0, start=0, count=600, all_pages=False, max_pages=50):
        """市场异动列表（0x1237 MAC 通道；type/type_name/触发时点价格）。

        price/unmatched_vol 为异动触发时点快照（竞价时段为虚拟撮合值），非全天口径。
        ``unmatched_vol`` 是触发时点的量（手，与 0x123D 竞价字段相关但不严格等值），
        旧名 ``amount`` 语义错误（非成交额），2026-11-29 已改名。**该列真实语义看
        ``qty_kind``**（2026-11-30 开市 oracle 定案，列旁另有原始 ``b1``/``b2``）：
        仅 type=20（竞价涨跌）时按 ``b2`` 分型——b2∈{2,4}=未匹配量、b2∈{1,5}=
        委托总量（matched+|unmatched|，触发时点快照/近似）；其余 type 的
        ``qty_kind=None``（该字节全值域、不编码语义）。仅竞价类 type=20 有非零量值。
        ⚠️ 竞价段（09:15–09:25）有同刻 0x123D oracle 验证（b2∈{2,4} 100%、
        b2∈{1,5} 深圳93%/上海57%）；盘中段（09:30+）的分型是外推、无同刻 oracle
        （实测约 39% 的 type=20 行无同刻样本），勿当精确值。

        :param all_pages: True=循环翻页拉全（start 递增 600/页，直到短页或空；
                          上限 max_pages 页防失控）。异动按时间序，盘后拉全即全天异动
        """
        rows = _rows_to_df(self._mac_call("get_mac_unusual", market, start, count))
        if not all_pages:
            return rows
        pages = [rows]
        page_size = min(int(count), 600)
        for _ in range(int(max_pages) - 1):
            start += page_size
            more = _rows_to_df(self._mac_call("get_mac_unusual", market, start, count))
            if more.empty or len(more) < page_size:
                if not more.empty:
                    pages.append(more)
                break
            pages.append(more)
        import pandas as pd
        return pd.concat(pages, ignore_index=True) if pages else rows

    def index_trade_stats(self, index, date=None, workers=4, max_members=3000, skip_errors=True):
        """指数每分钟成交量/成交笔数（成分股逐笔聚合；2026-11-05 LOW 批次立项）。

        为什么绕成分聚合：协议里**指数逐笔的 trade_count 是"当时均价×1000"，不是笔数**
        （pytdxdata b84a6c8 定性）——指数自身没有真实笔数，只能用成分股逐笔累加。

        实现走 MAC 通道：0x122C 板块成分（指数→板块码映射，pytdxdata 实测 sh000300
        300 只/sh000016 50 只等全数返回）+ 0x122F 逐笔翻页聚合。并发模式同
        finance_all（每 worker 独立 TdxClient + 轮转分片 + 单只失败隔离）。

        ⚠️ 口径注意（实测 2026-11-05）：
        - vol 单位 = **手**（股票段逐笔 raw 单位沪深同构，全天 Σ 与日线 vol 比值
          实测 0.010001）；成分含非股票（指数成分通常全为股票）时单位可能异构
        - 北交所成分逐笔 trade_count 恒 0（服务器不存）→ cum_trades 列全 0
        - 综合指数（000xxx）成员名单不完整（服务器板块成分缺近期上市新股，
          pytdxdata 实测 sh000001 返回 2230/实有 2318 只、成交额低估 ~4.6%）；
          样本指数（000016/000300/000905 等）实测无此问题

        :param index: 指数 symbol（"sh.000300"/"sz.399001"/"bj.899050"/"sh.880xxx"）
        :param date: None=最近交易日；"YYYY-MM-DD"/YYYYMMDD（回溯深度同 mac_ticks）
        :param workers: 并发连接数（默认 4，建议 2~6）
        :param max_members: 成分拉取上限（翻页防失控）
        :param skip_errors: True 单只成分逐笔失败忽略（计入告警）；False 直接 raise
        :return: pd.DataFrame[minute, vol, trades, cum_vol, cum_trades]
                （minute="HH:MM" 升序；vol/trades 为每分钟增量，cum_* 为累计；2026-12-03 原 trade_count→trades）
        """
        from concurrent.futures import ThreadPoolExecutor

        kind, market_id, code = _parse_symbol(index)
        if kind != "std":
            raise ValueError(f"index_trade_stats 仅支持标准市场指数，收到 {index!r}")
        board = _index_board_code(market_id, code)

        # 1) 成分全量（mac_members 翻页；total 列可交叉核对成分数）
        pages, start = [], 0
        while start < int(max_members):
            page = self.mac_members(board, start=start, count=80)
            if page is None or not len(page):
                break
            pages.append(page)
            start += len(page)
            if len(page) < 80:
                break
        if not pages:
            raise ValueError(f"{index} 无成分返回（board={board}）")
        members = pd.concat(pages, ignore_index=True)
        if code in ("000001", "000002", "000003", "000008", "000009", "000010",
                    "399106", "399107", "399108"):
            logger.warning(  # 已知综合指数（服务器成分缺近期新股，pytdxdata 实测低估 ~4.6%）
                f"index_trade_stats({index}): 综合指数成分可能不完整（服务器缺近期新股，"
                f"本次返回 {len(members)} 只）——Σvol/笔数系统性低估，精确汇总请用全市场股票列表"
            )

        # 2) 并发逐笔聚合（finance_all 模式；tick 翻页含停滞守卫）
        _MKT_NAMES = {0: "sz", 1: "sh", 2: "bj"}
        symbols = [_MKT_NAMES.get(int(m), f"m{int(m)}") + "." + str(c)
                   for m, c in zip(members["market"], members["code"])]
        workers = max(1, min(int(workers), len(symbols)))

        failed = []

        def _worker(chunk):
            client = TdxClient()
            agg = {}  # "HH:MM" -> [vol, trades]
            try:
                for sym in chunk:
                    try:
                        pos, prev_key = 0, None
                        while True:
                            # drop_auction_orders=False：翻页终止/推进必须按原始行数
                            # （过滤后行数判短页会提前 break 静默丢数据——复审 R2 MEDIUM），
                            # 竞价委托由下方自过滤剔除
                            page = client.mac_ticks(sym, date=date, start=pos, count=1000,
                                                    drop_auction_orders=False)
                            rows = page.to_dict("records") if len(page) else []
                            if not rows:
                                break
                            prev_key = _page_stall_guard(
                                prev_key, rows,
                                lambda r: (r.get("time"), r.get("price"), r.get("vol")),
                                ctx=f"index_trade_stats({sym})")
                            for r in rows:
                                if _is_auction_order(r):
                                    continue  # 竞价委托 vol 为累计值（批次八教训），不计增量
                                slot = agg.setdefault(str(r["time"])[:5], [0.0, 0])
                                slot[0] += float(r["vol"])
                                slot[1] += int(r.get("trades") or 0)
                            if len(rows) < 1000:
                                break
                            pos += len(rows)
                    except Exception as exc:
                        if not skip_errors:
                            raise
                        failed.append(f"{sym}: {type(exc).__name__}: {exc}")
            finally:
                client.close()
            return agg

        chunks = [symbols[i::workers] for i in range(workers)]
        merged = {}
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for agg in pool.map(_worker, chunks):
                for k, (v, t) in agg.items():
                    slot = merged.setdefault(k, [0.0, 0])
                    slot[0] += v
                    slot[1] += t

        if failed:
            logger.warning(f"index_trade_stats({index}): {len(failed)}/{len(symbols)} 只成分逐笔失败"
                           f"（前 3：{failed[:3]}）")
        if not merged:
            return pd.DataFrame(columns=["minute", "vol", "trades", "cum_vol", "cum_trades"])
        rows = [(k, v[0], v[1]) for k, v in sorted(merged.items())]
        out = pd.DataFrame(rows, columns=["minute", "vol", "trades"])
        out["cum_vol"] = out["vol"].cumsum()
        out["cum_trades"] = out["trades"].cumsum()
        return out

    def mac_quotes(self, symbols, bits=None, on_missing="warn"):
        """批量自定义字段位报价（0x122B MAC 通道；≤80 只/批自动分批，2026-10-21 复活）。

        与 quotes()（std 五档）的区别：本方法走 MAC 通道、支持 bits 自定义字段位、
        无五档盘口；字段（默认八位）= pre_close/open/high/low/close/vol/volume_ratio/amount。

        :param symbols: 标准市场 symbol 或列表（["sh.600000", "sz.000001"]）
        :param bits: 字段位列表（如 [0x00, 0x04, 0x38]；0x38 主力净流入语义未验证）
        :param on_missing: 缺失处理（同 mac_ex_quotes）：默认 "warn"/"raise"/"ignore"
        """
        if isinstance(symbols, str):
            symbols = [symbols]
        if not symbols:
            return _rows_to_df([])
        pairs = [self._std_symbol(s) for s in symbols]
        pages = []
        for i in range(0, len(pairs), 80):
            batch = pairs[i:i + 80]
            page = _rows_to_df(self._mac_call("get_mac_batch_quotes", batch, bits))
            _validate_batch_quotes(batch, page, on_missing=on_missing, ctx="mac_quotes/0x122B")
            pages.append(page)
        import pandas as pd
        if len(pages) == 1:
            return pages[0]
        return pd.concat(pages, ignore_index=True)

    def mac_belong_boards(self, symbol):
        """个股所属板块（0x1218 MAC 通道；板块码 880/881xxx + 板块指数点位，GBK JSON）。

        :param symbol: 标准市场 symbol（sh.600000 / sz.000001）
        """
        market_id, code = self._std_symbol(symbol)
        return _rows_to_df(self._mac_call("get_mac_belong_boards", market_id, code))

    def mac_capital_flow(self, symbol):
        """个股资金流（0x1218 + 报表名 Stock_ZJLX；当日主力/散户四值 + 5 日六值，2026-11-05 实测复活）。

        列结构：main_in/main_out/main_net（当日主力流入/流出/净额，元）；
        retail_in/retail_out/retail_net（当日散户）；5 日六值（2026-11-29 定性改名）：
        buy_amount_5d/sell_amount_5d = 5日主动买/卖总额（之和=5日成交额），
        xlarge_net_5d/large_net_5d/mid_net_5d/small_net_5d = 超大/大/中/小单净额
        （四者相加≈0，5日累计元，与东财分档阈值不同、非逐值等价）。
        std 通道资金流（0x0FFC）已下线，本命令是 MAC 通道替代（当日主力净额
        与 0x0FFC 同量级旁证）。

        :param symbol: 标准市场 symbol（sh.600000 / sz.000001）
        """
        market_id, code = self._std_symbol(symbol)
        return _rows_to_df(self._mac_call("get_mac_capital_flow", market_id, code))

    def mac_snapshot(self, symbol):
        """个股特征快照（0x122A MAC 通道；OHLC/量额同 std 口径，另含内外盘/activity）。

        ``unknow_bytes`` 列 = 整帧未被解析的字节（``"offset:length=hex"`` 片段，多段
        ``;`` 分隔）；0x122A 当前为头部 0-7 / 76-95 与尾部 148 之后的 68B。

        :param symbol: 标准市场 symbol（sh.600000 / sz.000001）
        """
        market_id, code = self._std_symbol(symbol)
        return _rows_to_df(self._mac_call("get_mac_snapshot", market_id, code))

    # -- 行情/公司 ------------------------------------------------------------

    def quotes(self, symbols):
        """实时快照（支持混合列表；std 批量五档 ≤80 只/次，EX 逐只单档）。

        EX 行字段已对齐标准快照命名（pre_close→last_close；vol/cur_vol 由 parser 直接
        输出，原 zongliang/xianliang 拼音已全改），另保留 EX 特有字段（today_open 今开仓量/
        open_interest 持仓/inner_vol 内盘/outer_vol 外盘）；std 行的 EX 特有列与 EX 行的
        std 特有列（servertime/s_vol/b_vol/amount 等）互为 NaN。

        :param symbols: 单个 symbol 或列表（std/ex 可混），如 ["sh.600519", "us.AAPL"]
        :return: pd.DataFrame（列取并集，缺失填 NaN）；全部无记录返回空 DataFrame
        """
        if isinstance(symbols, str):
            symbols = [symbols]

        std_pairs, ex_items = [], []
        for item in symbols:
            kind, market_id, code = _parse_symbol(item)
            if kind == "std":
                std_pairs.append((market_id, code))
            else:
                ex_items.append((market_id, code))

        frames = []
        for offset in range(0, len(std_pairs), MAX_QUOTES_PER_CALL):
            page = self._hq_call("get_security_quotes", std_pairs[offset:offset + MAX_QUOTES_PER_CALL])
            if page:
                frames.append(pd.DataFrame(list(page)))
        for market_id, code in ex_items:
            rows = self._ex_call("get_instrument_quote", market_id, code)
            for row in rows or []:
                record = dict(row)
                record["last_close"] = record.pop("pre_close", None)
                # vol/cur_vol 已由 parser 直接输出（2026-11-29 拼音全改，无需别名映射）
                frames.append(pd.DataFrame([record]))

        if not frames:
            return _rows_to_df([])
        return pd.concat(frames, ignore_index=True, sort=False)

    def subscribe(
        self,
        codes,
        callback,
        *,
        timeout=0.5,
        reactivate_interval=7.0,
        on_error=None,
        filter_codes=True,
    ):
        """实时行情订阅推送（0x0547 增量刷新 + 服务端主动推送）。

        使用**独立连接**（不占门面四连接池），订阅期间该连接独占，
        close() 时自动断开。仅标准市场（sh/sz/bj——A 股三板/ETF/转债/B股/
        逆回购/指数）；EX 扩展市场协议级不支持增量订阅（2026-11-10 实测）。

        :param codes: 点分式 symbol 列表（"sh.600000"/"sz.000001"/"bj.920002"），
            去重后 ≤100 只（单连接组上限，更多请多门面实例订阅）
        :param callback: 每条刷新记录回调一次，参数为 OrderedDict
            （code/price/五档/servertime/update_time_raw 等）
        :param timeout: 单次推送轮询超时（秒），默认 0.5
        :param reactivate_interval: 游标续期间隔（秒），默认 7；None 禁用
            （禁用后服务端可能停推）
        :param on_error: 轮询/续期/回调异常兜底；未设置时异常上抛
        :param filter_codes: 只派发订阅清单内的记录（默认 True）
        :return: :class:`~tdxpy.subscription.QuoteSubscription` 句柄——
            ``activate()`` 首刷基线 → ``run()`` 阻塞接收（或循环 ``run_once()``）；
            stop() 后 close() 释放

        用法::

            sub = client.subscribe(["sh.600000", "sz.000001"], on_quote)
            sub.run()   # 阻塞接收，Ctrl+C / sub.stop() 退出
        """
        from tdxpy.hq import TdxHq_API
        from tdxpy.subscription import QuoteSubscription

        # 点分式 → (market, code) 对
        pairs = []
        for item in codes if isinstance(codes, (list, tuple)) else [codes]:
            if isinstance(item, str):
                kind, market_id, code = _parse_symbol(item)
                if kind != "std":
                    raise ValueError(
                        f"订阅仅支持标准市场（sh/sz/bj），收到扩展市场 {item!r}——"
                        "EX 协议级无增量订阅命令（2026-11-10 实测）"
                    )
                pairs.append((market_id, code))
            else:
                market_id, code = item
                pairs.append((int(market_id), str(code)))

        with self._lock:
            if self._host is None:
                self._host, self._port = self._pick(self.STD_SERVERS, 2.0)
        # _pick（43 台并发探测可达数秒）与 connect 均在锁外执行，避免阻塞门面其他通道；
        # 锁只保护 _host 缓存的检查-写入。连接失败时重选服务器（主连接宕机场景）
        last_error = None
        for attempt_servers in (None, self.STD_SERVERS):
            host, port = (
                (self._host, self._port)
                if attempt_servers is None
                else self._pick(attempt_servers, 2.0)
            )
            api = TdxHq_API(heartbeat=False, raise_exception=True)
            if api.connect(host, port, time_out=self._timeout):
                break
            last_error = f"无法连接标准市场 {host}:{port}"
            api.disconnect()
        else:
            raise TdxConnectionError(last_error or "订阅连接失败")

        # 连接已建立（独占，不占四池）：构造 QuoteSubscription 时若参数校验失败
        # （如非法代码），必须自己关掉这条连接——句柄还没交给调用方，没人能替它关。
        try:
            return QuoteSubscription(
                api,
                pairs,
                callback,
                timeout=timeout,
                reactivate_interval=reactivate_interval,
                on_error=on_error,
                filter_codes=filter_codes,
                owns_api=True,
            )
        except Exception:
            api.disconnect()
            raise

    def xdxr(self, symbol):
        """除权除息事件历史（分红/送股/配股/股本变动）。仅标准市场。

        :param symbol: 点分式，如 "sh.601919"/"sz.000001"
        """
        kind, market_id, code = _parse_symbol(symbol)
        if kind == "ex":
            raise ValueError("除权除息数据仅标准市场（sh/sz/bj）存在，EX 协议无此命令")
        return _rows_to_df(self._hq_call("get_xdxr_info", market_id, code))

    def finance(self, symbol, drop_shell=False):
        """个股即时财务数据（股本/EPS/资产负债等）。仅标准市场。

        退市/无效票服务器返回全零空壳行（code 全 \\x00、ipo_date=0）——响应行
        附 is_shell 标记（bool）；drop_shell=True 时过滤空壳行并告警。

        :param symbol: 点分式，如 "sh.601919"/"sz.000001"
        :param drop_shell: True=过滤空壳行（默认 False 保持原始行，向后兼容）
        """
        kind, market_id, code = _parse_symbol(symbol)
        if kind == "ex":
            raise ValueError("财务数据仅标准市场（sh/sz/bj）存在，EX 协议无此命令")
        rows = self._hq_call("get_finance_info", market_id, code)
        if drop_shell:
            # parser 返回单 dict（0x0C1F 单票查询）——dict/list 两形态都要处理
            if isinstance(rows, dict):
                if rows.get("is_shell"):
                    logger.warning(f"finance({symbol}) 过滤空壳行 1 条")
                    rows = []
            else:
                kept = [r for r in rows if isinstance(r, dict) and not r.get("is_shell")]
                if len(kept) != len(rows):
                    logger.warning(f"finance({symbol}) 过滤空壳行 {len(rows) - len(kept)} 条")
                rows = kept
        return _rows_to_df(rows)

    # -- F10 公司资料（0x9B0F/0x9C07，修复 filename GBK 编码往返 bug 后的门面） -

    def _f10_entries(self, kind, market_id, code, symbol):
        """取 F10 分类条目（含 filename_raw），带实例级 TTL 缓存。"""
        if kind == "ex":
            raise ValueError("F10 公司资料仅标准市场（sh/sz）存在，EX 协议无此命令")
        if market_id == StdMarket.BJ.value:
            raise ValueError(
                f"F10 公司资料仅验证过沪/深市场，不支持北证：{symbol}（请用 sh./sz. 前缀）"
            )
        key = (market_id, code)
        cached = self._f10_category_cache.get(key)
        now = time.monotonic()
        if cached is not None and now - cached[0] < self._f10_category_ttl:
            return cached[1]
        entries = self._hq_call("get_company_info_category", market_id, code)
        if not entries:
            raise ValueError(f"F10 分类列表为空：{symbol}（该股可能无公司资料）")
        self._f10_category_cache[key] = (now, entries)
        return entries

    def f10_categories(self, symbol):
        """F10 分类列表（公司概况/财务分析/股东研究等）。仅 sh/sz。

        :param symbol: 点分式，如 "sh.600519"/"sz.000001"
        :return: DataFrame（name/filename/start/length/size_kb；分类列表实例级缓存 TTL 1h）
        """
        kind, market_id, code = _parse_symbol(symbol)
        entries = self._f10_entries(kind, market_id, code, symbol)
        rows = [{k: v for k, v in e.items() if k != "filename_raw"} for e in entries]
        df = _rows_to_df(rows)
        df["size_kb"] = (df["length"] / 1024).round(1)
        return df

    def f10_content(self, symbol, name):
        """按分类名取 F10 正文（GBK 文本）。仅 sh/sz。

        :param symbol: 点分式，如 "sh.600519"
        :param name: 分类名（`f10_categories` 返回的 name，如 "公司概况"）
        :return: str 正文
        """
        kind, market_id, code = _parse_symbol(symbol)
        entries = self._f10_entries(kind, market_id, code, symbol)
        for e in entries:
            if e["name"].strip() == name.strip():
                # filename_raw 原样回传（GBK 原始字节），禁止经 str 编码往返
                return self._hq_call(
                    "get_company_info_content", market_id, code,
                    e["filename_raw"], e["start"], e["length"],
                )
        available = "、".join(e["name"] for e in entries)
        raise ValueError(f"F10 分类 {name!r} 不存在：{symbol}。可用分类：{available}")

    def f10_all(self, symbol):
        """F10 全量正文（逐分类拉取，单分类失败告警跳过）。仅 sh/sz。

        :param symbol: 点分式，如 "sh.600519"
        :return: dict {name: str}
        """
        kind, market_id, code = _parse_symbol(symbol)
        entries = self._f10_entries(kind, market_id, code, symbol)
        out = {}
        for e in entries:
            try:
                out[e["name"]] = self._hq_call(
                    "get_company_info_content", market_id, code,
                    e["filename_raw"], e["start"], e["length"],
                )
            except (
                TdxFunctionCallError, TdxConnectionError, ConnectionError, socket.timeout, OSError
            ) as exc:  # 对齐 _hq_call 的捕获集：重试耗尽可能抛裸 OSError/timeout（复审 B-M1）
                logger.warning(f"f10_all({symbol}) 分类 {e['name']!r} 拉取失败跳过：{exc}")
        return out

    def finance_all(self, symbols, workers=6, drop_shell=False):
        """并发批量财务数据（多连接分片 + 线程池；全市场量级采集用）。

        每线程独立 TdxClient（自动选优建连，类级健康分缓存共享），分片内串行
        复用连接；单只失败不炸线程，失败行保留 symbol 并附 error 说明。
        服务器 ~4s/请求限速为服务端策略，只能靠并发摊——workers 建议克制（5~10）。

        :param symbols: symbol 列表（["sh.600000", ...]，仅标准市场；单字符串亦可）
        :param workers: 并发连接数（默认 6，建议 5~10）
        :param drop_shell: 透传 finance()（True=过滤空壳行）
        :return: pd.DataFrame（成功行为完整财务字段 + is_shell；失败行仅 symbol/error 列）
        """
        from concurrent.futures import ThreadPoolExecutor

        if isinstance(symbols, str):
            symbols = [symbols]
        symbols = [s for s in symbols if s]
        if not symbols:
            return _rows_to_df([])
        workers = max(1, min(int(workers), len(symbols)))

        def _worker(chunk):
            client = TdxClient()
            frames = []
            try:
                for sym in chunk:
                    try:
                        df = client.finance(sym, drop_shell=drop_shell)
                        if len(df):
                            df = df.copy()
                            df["symbol"] = sym  # 成功行也回填输入 symbol（复审 R2-#1：对号需求不只失败行）
                            frames.append(df)
                        else:
                            frames.append(pd.DataFrame([{"symbol": sym, "error": "empty response"}]))
                    except Exception as exc:  # 失败隔离：单只异常不炸线程
                        frames.append(pd.DataFrame([{"symbol": sym, "error": f"{type(exc).__name__}: {exc}"}]))
            finally:
                client.close()
            return frames

        # 轮转分片（均衡各线程负载）；类级 _health 分选缓存跨实例共享，选优无重复开销
        chunks = [symbols[i::workers] for i in range(workers)]
        all_frames = []
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for frames in pool.map(_worker, chunks):
                all_frames.extend(frames)
        if not all_frames:
            return _rows_to_df([])
        return pd.concat(all_frames, ignore_index=True, sort=False)

    def audit_price_scale(self, markets=(0, 1), max_pages=200):
        """系数表 × 协议 decimal_point 交叉审计（2026-11-05 MEDIUM⑥；独立按需调用，不污染解析热路径）。

        全量拉取证券列表，逐 code 对照 SECURITY_COEFFICIENT 价格系数与协议上报
        decimal_point（期望 coef == 10**-decimal_point）；不一致汇总告警并返回报告。
        pytdxdata 全量 51982 只实测协议值与静态规则零分歧——本审计为系数表漂移
        的保险机制（未登记代码段系系数表盲区，跳过不算分歧）。

        :param markets: 审计市场（默认 (0 深, 1 沪)）
        :param max_pages: 单市场翻页上限（防失控）
        :return: pd.DataFrame（分歧行：market/code/name/decimal_point/coef_price/expect；
                 空表 = 零分歧）
        """
        mismatches = []
        audited = 0
        skipped_unregistered = 0
        for market in markets:
            start = 0
            for _ in range(int(max_pages)):
                rows = self._hq_call("get_security_list", int(market), start)
                if not rows:
                    break
                for r in rows:
                    code = str(r.get("code", "")).strip()
                    if not code:
                        continue
                    dp = r.get("decimal_point")
                    if dp is None:
                        continue
                    try:
                        coef = get_security_coefficient(market=int(market), code=code)
                    except NotImplementedError:
                        skipped_unregistered += 1
                        continue
                    expect = 10.0 ** (-int(dp))
                    audited += 1
                    if abs(coef - expect) > expect * 0.01:  # 1% 相对容差
                        mismatches.append({
                            "market": int(market), "code": code, "name": r.get("name", ""),
                            "decimal_point": int(dp), "coef_price": coef, "expect": expect,
                        })
                start += len(rows)
        if mismatches:
            logger.warning(
                f"audit_price_scale: 审计 {audited} 只，发现 {len(mismatches)} 处系数表与协议 "
                f"decimal_point 分歧（未登记跳过 {skipped_unregistered}）——详见返回报告"
            )
        else:
            logger.info(f"audit_price_scale: 审计 {audited} 只零分歧（未登记跳过 {skipped_unregistered}）")
        return pd.DataFrame(mismatches)

    def security_count(self, market=1):
        """市场证券总数（sh=1 / sz=0）。"""
        return self._hq_call("get_security_count", int(StdMarket(market)))

    # -- zhb.zip 盘后配置总包 ---------------------------------------------------

    def _zhb(self):
        """获取 ZHB 实例（懒加载，实例内缓存）。"""
        if not hasattr(self, "_zhb_cache"):
            from tdxpy.zhb import ZHB
            self._zhb_cache = ZHB()
        return self._zhb_cache

    def zhb_stat(self):
        """全市场个股综合统计（PE_TTM/静态市盈/股息率/连涨连跌/区间涨跌幅）。

        来自 zhb.zip 内 tdxstat.cfg，8124 只股票一次拿全。
        列：market/code/pe_ttm/trend_days/date/change_pct/pe_static/div_yield/
            chg_5d/chg_10d/chg_20d/chg_60d/chg_ytd/raw_fields
        """
        from tdxpy.zhb import parse_tdxstat
        files = self._zhb().load(self)
        return parse_tdxstat(files["tdxstat.cfg"])

    def zhb_stat2(self):
        """个股资金流向 + 板块归属 + 52周高低 + IPO发行价。

        来自 zhb.zip 内 tdxstat2.cfg。
        列：market/code/date/amount_today_wan/amount_prev_wan/block_index/
            ipo_price/high_52w/low_52w/raw_fields
        """
        from tdxpy.zhb import parse_tdxstat2
        files = self._zhb().load(self)
        return parse_tdxstat2(files["tdxstat2.cfg"])

    def zhb_block_index(self):
        """板块指数代码映射（板块名↔880xxx/881xxx 指数代码）。

        合并 tdxzs.cfg（基础）+ tdxzs3.cfg（扩展），覆盖全市场板块指数。
        列：name/index_code/type/sub_type/ref/source
        """
        from tdxpy.zhb import parse_tdxzs
        files = self._zhb().load(self)
        df1 = parse_tdxzs(files["tdxzs.cfg"])
        df1["source"] = "tdxzs"
        if "tdxzs3.cfg" in files:
            df2 = parse_tdxzs(files["tdxzs3.cfg"])
            df2["source"] = "tdxzs3"
            import pandas as pd
            return pd.concat([df1, df2], ignore_index=True)
        return df1

    def zhb_block_alias(self):
        """概念板块简称↔全称桥接。

        来自 zhb.zip 内 tdxbk.cfg。
        列：short/full
        """
        from tdxpy.zhb import parse_tdxbk
        files = self._zhb().load(self)
        return parse_tdxbk(files["tdxbk.cfg"])

    def zhb_sp_block(self):
        """大型指数成分（中证2000/1000/500/A500/国证2000 等）。

        来自 zhb.zip 内 spblock.dat，无成分数量上限。
        列：name/market/code
        """
        from tdxpy.zhb import parse_spblock
        files = self._zhb().load(self)
        return parse_spblock(files["spblock.dat"])

    def zhb_new_stock(self):
        """新股申购信息（代码/日期/发行价/名称）。

        来自 zhb.zip 内 xgsg.cfg。
        列：market/code/date/issue_price/name/raw_fields
        """
        from tdxpy.zhb import parse_xgsg
        files = self._zhb().load(self)
        return parse_xgsg(files["xgsg.cfg"])

    def zhb_bj_codes(self):
        """北交所代码+名称列表（含已分配未上市代码）。

        来自 zhb.zip 内 tdxbjmore.cfg。
        列：market/code/type/name
        """
        from tdxpy.zhb import parse_tdxbjmore
        files = self._zhb().load(self)
        return parse_tdxbjmore(files["tdxbjmore.cfg"])

    def zhb_industry(self):
        """全市场行业归属（通达信新行业 T + 申万行业 X）。

        来自 tdxhy.cfg（不在 zhb.zip 内，单独拉取）。
        列：market/code/tdx_hy/sw_hy
        """
        from tdxpy.zhb import parse_tdxhy
        files = self._zhb().load(self)
        return parse_tdxhy(files["tdxhy.cfg"])

    # -- 扩展市场 -------------------------------------------------------------

    def ex_markets(self):
        """扩展市场列表（51~60 个随服务器；期货/期权/外盘/港股等）。"""
        rows = self._ex_call("get_markets")
        return pd.DataFrame([dict(item) for item in rows or []])

    def ex_instruments(self, market, limit=600):
        """扩展市场指定市场的商品列表（内部二分定位市场边界后翻页）。

        :param market: int / ExMarket 成员 / 字符串别名（"hk"/"us"/"美股"/"上期所"等；
                       查询主体参数，非品种定位，故保留）
        :param limit: 最多返回条数
        """
        market = resolve_ex_market(market)
        total = self._ex_call("get_instrument_count")
        if not total:
            return pd.DataFrame()

        # 二分找 market 起始偏移
        lo, hi = 0, total
        while lo < hi:
            mid = (lo + hi) // 2
            batch = self._ex_call("get_instrument_info", mid, 1)
            if not batch:
                hi = mid
                continue
            if batch[0]["market"] < market:
                lo = mid + 1
            else:
                hi = mid

        items, pos = [], lo
        while pos < total and len(items) < limit:
            batch = self._ex_call("get_instrument_info", pos, 1000)
            if not batch:
                break
            for item in batch:
                if item["market"] == market:
                    items.append(item)
                    # 2026-09-16 父Agent 审核修复：limit 必须在 batch 内逐条检查，
                    # 否则单批 1000 条会整批收满（limit=5 返回 306 条）
                    if len(items) >= limit:
                        return pd.DataFrame([dict(x) for x in items])
                elif item["market"] > market:
                    return pd.DataFrame([dict(x) for x in items])
            pos += 1000
        return pd.DataFrame([dict(x) for x in items[:limit]])
