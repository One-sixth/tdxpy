# cython: language_level=3
import struct
from collections import OrderedDict

from tdxpy.frame_residue import residue_hex
from tdxpy.logger import logger
from tdxpy.parser.base import BaseParser
from tdxpy.parser.mac._frame import build_mac_frame
from tdxpy.tick_fields import classify_ex_asset
from tdxpy.tick_fields import classify_std_asset
from tdxpy.tick_fields import decode_tick_fields

MAC_TICKS_PAGE = 1000  # 实测单页上限（请求 2000 时服务器仍只回 1000，2026-10-19 探测）


class MacTicksCmd(BaseParser):
    """MAC 通道逐笔成交（0x122F，秒级精度；29B 头 + 每条 18B：time+price+vol+笔数+bs）。

    trade_count 按有符号 int32 解析（2026-11-04 吸收自 pytdxdata 0.6.5 实测）：
    集合竞价段该字段实为负值，按 uint32 会读出 42 亿量级脏数据。
    EX 通道（ExTicksCmd）同为有符号 int32（2026-11-11 定案：期货侧 = std zengcang
    持仓变化，负值散布全天，与 std zengcang 逐笔精确匹配 98.99%）。

    多义字段按品种解码（2026-11-20，2026-11-20 起原始列不再输出）：``bs_flag`` /
    ``trade_count`` 的语义随品种类型而变（个股/ETF/指数/期货各一套），解码规则见
    :mod:`tdxpy.tick_fields`。输出列（原始两列已移除）：

    - ``asset_class``：品种类型（stock / fund / index / futures / bond / preferred / option）
    - ``bs_label``：方向/属性语义（买/卖/中性/盘后/竞价委托/聚合笔/开盘竞价）
    - ``direction``：方向数值 {-1 卖, 0 中性, 1 买}；盘后/竞价委托/指数聚合笔为 None
    - ``bs_second`` / ``time_bs``：期货专用——秒 = ``bs_flag % 10000``，此处还原
    - ``variant_1_kind``：语义（trades / avg_price / position_change）
    - ``trades``（成交笔数）/ ``avg_price``（指数与 ETF 均价）/ ``position_change``（期货持仓变化）
    - ``unknow_1`` / ``unknow_2``：解不出来的原始值（自增编号：1=方向字段，2=计数字段）
    """

    #: 通道标记：True 时按 EX 市场分型、trade_count 只认期货持仓变化
    _EX_CHANNEL = False

    #: trade_count 解析格式符：A 股与 EX 均为有符号 int32（2026-11-11 定案）
    _TRADE_COUNT_FMT = "i"

    def setParams(self, market, code, date=0, start=0, count=2000):
        """
        :param market: 市场（0=SZ 1=SH；EX 子类为 ExMarket id）
        :param code: 6 位数字代码
        :param date: 查询日期 yyyymmdd（0=今天）
        :param start: 起始偏移
        :param count: 条数（≤2000）
        """
        if type(code) is not str:
            code = code.decode("gbk", "replace")

        self.market = market
        self.code = code
        self.asset_class = classify_ex_asset(market) if self._EX_CHANNEL else classify_std_asset(market, code)

        body = struct.pack("<H22sIIH10x", market, code.encode("gbk"), date, start, count)
        self.send_pkg = build_mac_frame(0x122F, body)

    def parseResponse(self, body_buf):
        body = bytes(body_buf)

        if len(body) < 31:
            logger.warning(f"0x122F 响应过短（len={len(body)}），返回空——坏帧与无数据不可区分，请留存原始响应排查")
            return []

        (count,) = struct.unpack_from("<H", body, 29)
        parsable = (len(body) - 39) // 18
        if count > parsable:
            logger.warning(f"0x122F 声明 {count} 笔但负载仅可解析 {parsable} 笔（截断帧？），按实际笔数解析")
        count = max(0, min(count, parsable))

        asset_class = getattr(self, "asset_class", None)
        records = []
        for i in range(count):
            offset = 39 + i * 18
            time_sec, price, variant_3, variant_1, variant_2 = struct.unpack_from(
                "<IfI" + self._TRADE_COUNT_FMT + "H", body, offset
            )  # variant_3=量载荷 / variant_1=计数字段 / variant_2=方向字段
            hour, minute, second = time_sec // 3600, time_sec % 3600 // 60, time_sec % 60
            # 指数逐笔的量字段无成交量语义 → vol 置 None，真值进 amount：
            #   std/A 股指数：variant_3=成交额/100（百元）→ amount=×100（decode_tick_fields 写）
            #   HK_INDEX(27) EX：variant_3=成交额/1000（千元）→ amount=×1000（此处回填）
            # 个股/ETF/债券/其他 EX 市场 variant_3 是真量，保留。
            ex27 = asset_class == "index" and self._EX_CHANNEL and getattr(self, "market", -1) == 27
            vol_value = None if (asset_class == "index" and (not self._EX_CHANNEL or ex27)) else float(variant_3)
            record = OrderedDict(
                [
                    ("time", "%02d:%02d:%02d" % (hour, minute, second)),
                    ("price", price),
                    ("vol", vol_value),
                    ("hour", hour), ("minute", minute), ("second", second),
                ]
            )
            record.update(
                decode_tick_fields(
                    variant_2,
                    variant_1,
                    asset_class,
                    ex_channel=self._EX_CHANNEL,
                    hour=hour,
                    minute=minute,
                    variant_3=float(variant_3),
                    market=getattr(self, "market", None),
                )
            )
            if ex27:
                # EX27 的 amount 由 decode 恒 None，此处按 ×1000 回填（元）
                record["amount"] = float(variant_3) * 1000.0
            records.append(record)

        # 帧内未解析字节：29B 帧头除 count@29-30、31-38 间隔、记录之后的尾巴
        # 每行挂同一份 hex（字符串对象共享，不额外占内存）
        spans = [(29, 31), (39, 39 + 18 * count)]
        residue = residue_hex(body, spans)
        self.unknow_bytes = residue
        for record in records:
            record["unknow_bytes"] = residue

        return records

