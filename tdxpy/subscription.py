# cython: language_level=3
"""订阅式实时行情推送（0x0547 游标续期 + 服务端推送统一派发）。

对齐通达信 TQ ``subscribe_hq`` 心智模型：订阅一组代码，行情每推来一帧回调一次。
2026-11-10 盘中实测（协议源自 eltdx v3.3.3 提炼）：
- 首刷（游标 0）后**服务端持续主动推送**（msg_id=0x290000 帧，单只 ≈3 秒一推，
  ETF ≈2 秒），游标自动跟随递增；
- 携带最新游标续期返回增量，紧随再续期返回空（count=0）——增量语义自洽；
- 普通心跳不能替代续期，长时间不续期服务端会停推（eltdx 实测报告）——默认 7 秒续期。

单连接组设计（第一版）：一组 ≤100 只代码独占所属 API 的连接直到 close()；
订阅期间请勿用同一 API 实例发起其他查询（会撕裂 socket 收发）。
超过 100 只请用多个 API 连接分别订阅。断线重连由调用方重建订阅。

典型用法::

    def on_quote(record):
        print(record["code"], record["price"])

    api = TdxHq_API(heartbeat=False, raise_exception=True)
    api.connect("...ip...", 7709)
    sub = api.subscribe(["600000", "000001"], on_quote)   # 传入 (market, code) 对
    sub.run()            # 阻塞接收；Ctrl+C 或 sub.stop() 退出
"""

import socket
import struct
import time
import zlib

from tdxpy.exceptions import TdxFunctionCallError
from tdxpy.parser.std.refresh_stream import CMD_REFRESH_STREAM
from tdxpy.parser.std.refresh_stream import MAX_CODES_PER_REQUEST
from tdxpy.parser.std.refresh_stream import decode_refresh_body

RSP_HEADER_LEN = 0x10
RESP_PREFIX = b"\xb1\xcb\x74\x00"


def normalize_codes(codes):
    """代码归一化：接受 (market, code) 对或 sh600000 形式字符串，去重保序。

    :return: list[(market, code)]
    """
    from tdxpy.markets import StdMarket

    seen = {}
    for item in codes:
        if isinstance(item, str):
            text = item.strip().lower()
            if len(text) < 8 or text[:2] not in ("sh", "sz", "bj"):
                raise ValueError(
                    f"订阅代码须为 sh/sz/bj 前缀形式或 (market, code) 对: {item!r}"
                    "（请检查是否含空格/全角字符）"
                )
            market = int(StdMarket(text[:2]))
            code = text[2:]
        else:
            market, code = item
            market = int(StdMarket(market))
            code = str(code)
        if not (code.isdigit() and len(code) == 6):
            raise ValueError(f"订阅代码须为 6 位数字: {code!r}")
        seen.setdefault((market, code), None)

    if not seen:
        raise ValueError("订阅至少需要 1 个代码")
    if len(seen) > MAX_CODES_PER_REQUEST:
        raise ValueError(
            f"单连接组最多订阅 {MAX_CODES_PER_REQUEST} 只，收到 {len(seen)} 只——"
            "请用多个连接分别订阅"
        )
    return list(seen.keys())


class QuoteSubscription:
    """一组代码的实时行情订阅句柄（独占所属 API 连接）。

    :param api: 已连接的 :class:`~tdxpy.hq.TdxHq_API`（heartbeat 必须 False——
        心跳线程会与订阅轮询抢 socket）
    :param codes: 订阅代码，``["sh600000", "sz000001"]`` 或 ``[(1, "600000"), ...]``，
        去重后 ≤100 只
    :param callback: 每条刷新记录回调一次，参数为 OrderedDict（含 code/price/五档/
        update_time_raw 等，字段见 RefreshStreamCmd.parseResponse）
    :param timeout: 单次推送轮询的 socket 超时（秒），默认 0.5——既能及时响应
        stop()，又不空转烧 CPU
    :param reactivate_interval: 游标续期间隔（秒），默认 7.0；None 禁用自动续期
        （禁用后服务端可能停推）
    :param on_error: 轮询/续期/回调异常兜底；未设置时异常直接上抛
    :param filter_codes: 只派发订阅清单内的记录（默认开启，防串流）

    线程模型：单线程阻塞轮询。``stop()`` 可从信号处理函数或其它线程安全调用。
    """

    def __init__(
        self,
        api,
        codes,
        callback,
        *,
        timeout=0.5,
        reactivate_interval=7.0,
        on_error=None,
        filter_codes=True,
        owns_api=False,
    ):
        if not callable(callback):
            raise TypeError("callback 必须是可调用对象")
        if timeout is None or timeout <= 0:
            raise ValueError("timeout 必须 > 0（0 会令 socket 进入非阻塞模式产生 BlockingIOError）")
        if reactivate_interval is not None and reactivate_interval <= 0:
            raise ValueError("reactivate_interval 必须 > 0")
        if getattr(api, "heartbeat", False):
            raise ValueError("订阅要求 heartbeat=False 的连接（心跳线程会抢 socket）")
        if api.client is None:
            raise ValueError("api 尚未连接（请先 connect）")

        self._api = api
        self._codes = normalize_codes(codes)
        self._code_set = set(self._codes)
        self._callback = callback
        self._timeout = timeout
        self._reactivate_interval = reactivate_interval
        self._on_error = on_error
        self._filter_codes = filter_codes
        self._owns_api = owns_api

        self._cursors = {code_pair: 0 for code_pair in self._codes}
        self._stopped = False
        self._next_renew = None
        self._frames = 0
        self._dispatched = 0
        self._closed = False

    # ------------------------------------------------------------ 属性

    @property
    def codes(self):
        """订阅代码清单（去重后 [(market, code), ...]）。"""
        return list(self._codes)

    @property
    def stopped(self):
        """是否已请求停止。"""
        return self._stopped

    @property
    def cursors(self):
        """当前游标快照 {(market, code): update_time_raw}。"""
        return dict(self._cursors)

    @property
    def frames(self):
        """已轮询到的帧数（含空轮询超时不算，只计实际收到帧）。"""
        return self._frames

    @property
    def dispatched(self):
        """已派发给回调的记录数。"""
        return self._dispatched

    # ------------------------------------------------------------ 动作

    def activate(self):
        """首刷：主动请求当前行情页并记录游标；本方法不派发回调（返回给调用方处理）。

        :return: list[OrderedDict] 首刷记录（服务端可能静默跳过无数据代码）
        """
        self._ensure_active()
        items = [(m, c, self._cursors[(m, c)]) for m, c in self._codes]
        records = self._api.refresh_quotes(items) or []  # raise_exception=False 时失败返回 None
        self._remember(records)
        self._next_renew = (
            None if self._reactivate_interval is None else time.monotonic() + self._reactivate_interval
        )
        return records

    def run(self, duration=None):
        """阻塞接收循环；Ctrl+C 或 stop() 退出，duration 秒后自动停止。

        退出时自动 close()（owns_api 连接一并断开）。
        """
        deadline = None if duration is None else time.monotonic() + duration
        self._ensure_active()
        try:
            while not self._stopped:
                if deadline is not None and time.monotonic() >= deadline:
                    break
                self.run_once()
        finally:
            self.close()

    def run_once(self, timeout=None):
        """单轮：到期续期 + 轮询一帧推送并派发，返回本轮派发的记录数。

        续期、轮询与回调的异常交给 ``on_error``（未设置时上抛）。
        """
        if self._stopped:
            return 0

        effective = self._timeout if timeout is None else timeout

        # 1) 续期到期：携带最新游标刷新（响应与推送帧统一走 _recv 解析）
        if self._next_renew is not None and time.monotonic() >= self._next_renew:
            items = [(m, c, self._cursors[(m, c)]) for m, c in self._codes]
            try:
                records = self._api.refresh_quotes(items) or []  # None 防御（raise_exception=False）
            except Exception as exc:
                self._handle_error(exc)
            else:
                self._dispatch(records)
            self._next_renew = (
                None
                if self._reactivate_interval is None
                else time.monotonic() + self._reactivate_interval
            )
            if self._stopped:
                return 0

        # 2) 轮询一帧（无推送时 socket 超时返回 0）
        try:
            body = self._recv_frame(effective)
        except (socket.timeout, TimeoutError):
            return 0
        except Exception as exc:
            self._handle_error(exc)
            # 断连类异常自动停机：死 socket 下继续轮询只会无限空转
            if isinstance(exc, (ConnectionError, TdxFunctionCallError, OSError)):
                self._stopped = True
            return 0
        if body is None:
            return 0

        try:
            records = decode_refresh_body(body, self._codes)
        except Exception as exc:
            self._handle_error(exc)
            return 0

        self._remember(records)
        return self._dispatch(records)

    def stop(self):
        """请求停止轮询（可从信号处理函数或其它线程调用）。"""
        self._stopped = True

    def close(self):
        """停止轮询；owns_api 时（门面创建）一并断开连接。多线程双调用安全（先置位后执行）。"""
        self._stopped = True
        if self._closed:
            return
        self._closed = True  # 先置位再执行：并发 close 至多重复 disconnect（幂等），不会双跑后续逻辑
        if self._owns_api:
            try:
                self._api.disconnect()
            except Exception:
                pass

    # ------------------------------------------------------------ 内部

    def _ensure_active(self):
        """activate/run 前置校验：close 后禁止再次使用。"""
        if self._closed:
            raise TdxFunctionCallError("订阅已 close，请重新 subscribe 创建新订阅")


    def _remember(self, records):
        """游标跟随：服务端游标是日内时刻非单调序号，次日早盘变小也须更新。"""
        if not records:
            return
        for record in records:
            key = (record["market"], record["code"])
            if key in self._cursors:
                self._cursors[key] = record["update_time_raw"]

    def _dispatch(self, records):
        if not records:
            return 0
        dispatched = 0
        for record in records:
            if self._filter_codes and (record["market"], record["code"]) not in self._code_set:
                continue
            try:
                self._callback(record)
                dispatched += 1
                self._dispatched += 1
            except Exception as exc:
                self._handle_error(exc)
        return dispatched

    def _recv_frame(self, timeout):
        """从底层 socket 收一帧（16B 头 + body + 可选 zlib），返回 body 字节。

        校验响应前缀/命令号，非 0x0547 帧（如心跳杂帧）返回 None 交由上层继续轮询。
        无数据时抛 socket.timeout（由 run_once 捕获）。
        """
        sock = self._api.client
        sock.settimeout(timeout)

        head = self._recv_exact(sock, RSP_HEADER_LEN)
        self._frames += 1

        if head[:4] != RESP_PREFIX:
            # 非标准响应帧（防御）：头 12-13 字节是压缩长度，能读出就按长度吞掉，
            # 否则残留字节会让后续帧永久错位（实测非 0x0547 帧一旦出现即连锁解错）。
            try:
                zip_len = struct.unpack_from("<H", head, 12)[0]
            except struct.error:
                zip_len = 0
            if zip_len:
                self._recv_exact(sock, zip_len)
            return None

        msg_type = struct.unpack_from("<H", head, 10)[0]
        zip_len, unzip_len = struct.unpack_from("<HH", head, 12)
        if msg_type != CMD_REFRESH_STREAM:
            # 非订阅命令的帧（理论上独占连接不应出现）——按长度吞掉防错位
            if zip_len:
                self._recv_exact(sock, zip_len)
            return None

        body = self._recv_exact(sock, zip_len)
        if zip_len != unzip_len:
            body = zlib.decompress(body)
        return body

    @staticmethod
    def _recv_exact(sock, n):
        buf = bytearray()
        while len(buf) < n:
            chunk = sock.recv(n - len(buf))
            if not chunk:
                raise TdxFunctionCallError("订阅轮询中服务器断开连接")
            buf.extend(chunk)
        return bytes(buf)

    def _handle_error(self, exc):
        if self._on_error is None:
            raise exc
        try:
            self._on_error(exc)
        except Exception as callback_exc:
            # on_error 自身抛错：停机并保留原始异常链（不吞根因）
            self._stopped = True
            raise TdxFunctionCallError(f"on_error 回调自身抛错: {callback_exc!r}（原始错误: {exc!r}）") from exc

    def __del__(self):
        """GC 兜底：用户忘记 close 时尽量释放独占连接（CPython refcount 即时触发）。"""
        try:
            self.close()
        except Exception:
            pass
