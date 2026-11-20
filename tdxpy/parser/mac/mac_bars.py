# cython: language_level=3
import struct
from collections import OrderedDict

from tdxpy.logger import logger
from tdxpy.parser.base import BaseParser
from tdxpy.parser.mac._frame import build_mac_frame
from tdxpy.tick_fields import classify_ex_asset
from tdxpy.tick_fields import classify_std_asset

MAC_BARS_PAGE = 700  # MAC K 线单页上限（pytdxdata 同值）

# MAC 周期编码（2026-10-19 全周期在线探测 0-11 实锤，bar 间隔判别）：
#   0=5min(300s) 1=15min 2=30min 3=1h 4=day 5=week 6=month 7=1min(60s)
#   8=N分钟（times 参数=N×60s，times=1 即 1min——参数化周期钩子）
#   9=day 10=季 11=年
# 标准通道 category 0-6 与 MAC 同值（直通）；std 7（1min）→ 门面 resolve_mac_period
# 映射到 MAC 8（参数化——MAC 7 是固定 1min，times 被服务器忽略，2026-10-21 三台实测）；
# std 9（RI_K 日线）→ MAC 9；std 10/11（季/年）→ MAC 10/11。
# ⚠️ pytdxdata 原映射表 {7:0, 11:10, 10:11} 有误（其 7→0 会把 1min 变 5min、11→10 把年变季），
#    本表以在线逐周期 bar 间隔实测为准。
#: 参数化周期钩子（std category → MAC period=8 + times=N）：8=N分钟
#: （2026-10-19 在线实测 times=3/5/15/30 → 180/300/900/1800s bar 间隔）
_PARAMETRIC_PERIODS = {8: "times"}

_MAC_PERIOD = {0: 0, 1: 1, 2: 2, 3: 3, 4: 4, 5: 5, 6: 6, 7: 7, 8: 8, 9: 9, 10: 10, 11: 11}

#: 分钟周期（决定是否解析 time_num 为时刻）：5min/15min/30min/1h/1min 系
_MINUTE_CATEGORIES = (0, 1, 2, 3, 7, 8)


class MacBarsCmd(BaseParser):
    """MAC 通道 K 线（0x122E，支持复权；每条 36B：ymd u32 + time u32 + 7×f32）。

    7 个 float 的语义**按品种三分型**（2026-11-20 用 TQ 官方数据逐值对照定案）：

    - 个股 / 基金：``open/high/low/close/amount/vol/float_shares``——第 7 个 float =
      **流通股本（万股 / 万份）**（600000=3,330,583.75 与官方 ActiveCapital 逐位相同；
      000002=971,511.31 用流通股本而非总股本 1,193,071；美股 AAPL=1,453,218.25 股数吻合）
    - 指数（仅标准通道）：第 7 个字段不是 float，而是 **u16 上涨家数 | u16 下跌家数**——
      上证指数 360/1963、深证成指 287/2631、沪深300 118/173 与官方 UpHome/DownHome 逐一相等
    - 期货（MAC EX）：第 5 个 float = **持仓量**（非成交额）、第 6 个 = 成交量、
      第 7 个 = **结算价**（CUL8 2026-11-19 持仓 214,551 与 std EX bars position 相同、
      结算 95,600；恒指 HSI 第 7 字段为 0）

    输出在原列后追加 ``asset_class / position / float_shares / up_count / down_count /
    settlement``；期货行的 ``amount`` 置 0.0（避免把持仓量误当成交额，与 0x23FF 解析一致）。
    """

    #: 通道标记：True 时按 EX 市场分型（期货第 5/7 字段语义不同）
    _EX_CHANNEL = False

    def setParams(self, market, code, category=4, start=0, count=700, adjust=0, times=1):
        """
        :param market: 市场（0=SZ 1=SH；EX 子类为 ExMarket id）
        :param code: 6 位数字代码
        :param category: K 线种类（同标准通道 TDXParams.KLINE_*；未知值 raise 不静默回退）
        :param start: 起始偏移（0=最新一根，向前翻页递增）
        :param count: 条数（≤700）
        :param adjust: 复权（0=不复权 1=前复权 2=后复权）
        :param times: N 分钟参数（category 经 _MAC_PERIOD 映射到 8 时生效：times=N → N 分钟 bar；
                      2026-10-19 在线实测 times=3/5/15/30 → 180/300/900/1800s）
        """
        if type(code) is not str:
            code = code.decode("gbk", "replace")

        if category not in _MAC_PERIOD:
            # 绝不静默回退——曾因 .get(category, 4) 把 5min 静默变日线（复审实锤）
            raise ValueError(
                f"MAC 通道未知 K 线周期 {category!r}（合法值：{sorted(_MAC_PERIOD)}，"
                "0=5min 1=15min 2=30min 3=1h 4=day 5=week 6=month 7=固定1min 8=参数化1min(times=N) 9=day 10=季 11=年）"
            )

        self.market = market
        self.code = code
        self.asset_class = classify_ex_asset(market) if self._EX_CHANNEL else classify_std_asset(market, code)

        mac_period = _MAC_PERIOD[category]
        times_value = 1
        if mac_period == 8 and int(times) > 1:
            # MAC 8 = 参数化 1 分钟编码（times=N → N 分钟 bar）；
            # ⚠️ MAC 7 = 固定 1 分钟——times 被服务器忽略（2026-10-21 三台实测：
            # period=7 时 times=1/5 返回逐字节相同，8 时正常聚合）。门面经
            # resolve_mac_period 把 std "1min"(7) 映射到 8，勿直传 7 期望 times 生效。
            times_value = int(times)

        self.category = category
        self.is_minute = category in _MINUTE_CATEGORIES
        body = struct.pack(
            "<H22sHHIHHbbbbH4s",
            market, code.encode("gbk"), mac_period, times_value, start, count,
            adjust, 1, 1, 0, 1, 0, b"",
        )
        self.send_pkg = build_mac_frame(0x122E, body)

    def parseResponse(self, body_buf):
        body = bytes(body_buf)

        if len(body) < 33:
            logger.warning(f"0x122E 响应过短（len={len(body)}），返回空——坏帧与无数据不可区分，请留存原始响应排查")
            return []

        # 头 33B：market(2)+code(22)+category(2)@24+flag(1)@26+count(2)@27+start(4)@29
        (count,) = struct.unpack_from("<H", body, 27)
        parsable = (len(body) - 33) // 36
        if count > parsable:
            logger.warning(f"0x122E 声明 {count} 条但负载仅可解析 {parsable} 条（截断帧？），按实际条数解析")
        count = min(count, parsable)

        asset_class = getattr(self, "asset_class", None)
        ex_channel = self._EX_CHANNEL
        klines = []
        for i in range(count):
            offset = 33 + i * 36
            ymd, time_num, open_, high, low, close, field5, vol, field7 = struct.unpack_from(
                "<II7f", body, offset
            )
            if ymd < 19900101 or ymd > 20991231:
                continue

            year, month, day = ymd // 10000, (ymd % 10000) // 100, ymd % 100
            # 分钟周期从 time_num 解析时刻（bar 标签=**结束时刻**，与 std 通道一致——
            # 2026-11-19 三通道交叉实测：MAC/EX 与 std 逐 bar 同值对齐）。
            # ⚠️ time_num=0 是 00:00 收尾 bar 的**合法值**（当天第 0 秒）：此前
            # `if self.is_minute and time_num` 把 0 当缺值回落 15:00 默认，导致
            # 每天 00:00 bar 被错标成 15:00（00:00 消失 + 15:00 双行），2026-11-19 修复。
            # 日线 time_num 无语义（实测 55000→15:15），对齐 std 日线惯例 15:00
            if self.is_minute:
                hour = time_num // 3600
                minute = (time_num % 3600) // 60
            else:
                hour, minute = 15, 0

            # 第 5/7 个 float 按品种三分型（2026-11-20 定案，见类 docstring）
            amount = field5
            position = 0.0
            float_shares = None
            up_count = None
            down_count = None
            settlement = None
            if asset_class == "futures":
                position = int(round(field5))       # 期货：第 5 float = 持仓量
                settlement = field7                  # 第 7 float = 结算价
                amount = 0.0                         # 期货无成交额（与 0x23FF 解析一致）
            elif asset_class == "index":
                if not ex_channel:
                    # A 股指数：第 7 字段是 u16 上涨家数 | u16 下跌家数（非 float）
                    raw7 = struct.unpack("<I", struct.pack("<f", field7))[0]
                    up_count = raw7 & 0xFFFF
                    down_count = (raw7 >> 16) & 0xFFFF
            elif asset_class in ("stock", "fund"):
                float_shares = field7                # 个股/基金：第 7 float = 流通股本/份额（万）

            klines.append(
                OrderedDict(
                    [
                        ("open", open_), ("close", close), ("high", high), ("low", low),
                        ("vol", vol), ("amount", amount),
                        ("year", year), ("month", month), ("day", day),
                        ("hour", hour), ("minute", minute),
                        ("datetime", "%d-%02d-%02d %02d:%02d" % (year, month, day, hour, minute)),
                        ("asset_class", asset_class),
                        ("position", position),
                        ("float_shares", float_shares),
                        ("up_count", up_count),
                        ("down_count", down_count),
                        ("settlement", settlement),
                    ]
                )
            )

        return klines

