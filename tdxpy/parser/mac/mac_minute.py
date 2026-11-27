# cython: language_level=3
import struct
from collections import OrderedDict

from tdxpy.logger import logger
from tdxpy.parser.base import BaseParser
from tdxpy.parser.mac._frame import build_mac_frame
from tdxpy.tick_fields import classify_ex_asset
from tdxpy.tick_fields import classify_std_asset


class MacMinuteCmd(BaseParser):
    """MAC 通道单日分时（0x122D；35B 头 + 18B/条：minutes+price+avg+vol+field5）。

    与标准通道 get_minute_time_data（0x051D 当日）互补：可查任意历史交易日分时，
    含均价线；当日数据建议用 std 通道 minute()。

    第 5 个 4 字节字段按品种分型（2026-11-20 TQ 官方对照）：期货 = **u32 持仓量**
    （CUL8 末点 214,551 与当日官方 VolInStock 精确相等；按 float 读会得到 denormal
    伪 0）；A 股恒 0；美股为每只股票恒定的内部 ID（非行情数据）。输出追加
    ``asset_class`` 与 ``position`` 两列（期货/期权外的品种 position=None；期货、期权的第 5 个 4 字节 = u32 持仓量）。
    """

    #: 单日点数上限（A 股一天 240 分钟）；EX 通道子类覆写为 None（港股 330/
    #: 美股 390/期货含夜盘 345，一天点数随市场而变，按响应实际条数解析）
    _MAX_POINTS = 240

    #: 通道标记：True 时按 EX 市场分型（期货第 5 float = 持仓量）
    _EX_CHANNEL = False

    def setParams(self, market, code, date=0):
        """
        :param market: 市场（0=SZ 1=SH；EX 子类为 ExMarket id）
        :param code: 6 位数字代码
        :param date: 查询日期 yyyymmdd（0=今天）
        """
        if type(code) is not str:
            code = code.decode("gbk", "replace")

        self.market = market
        self.code = code
        self.asset_class = classify_ex_asset(market) if self._EX_CHANNEL else classify_std_asset(market, code)

        body = struct.pack("<H22sI5H", market, code.encode("gbk"), date, 1, 0, 0, 0, 0)
        self.send_pkg = build_mac_frame(0x122D, body)

    def parseResponse(self, body_buf):
        body = bytes(body_buf)

        if len(body) < 35:
            logger.warning(f"0x122D 响应过短（len={len(body)}），返回空——坏帧与无数据不可区分，请留存原始响应排查")
            return []

        # 头 35B：market(2)+code(22)+date(4)+reserved(1)+ref_price f32+count(2)
        (count,) = struct.unpack_from("<H", body, 33)
        parsable = (len(body) - 35) // 18
        if self._MAX_POINTS is not None:
            parsable = min(self._MAX_POINTS, parsable)
        if count > parsable:
            logger.warning(f"0x122D 声明 {count} 点但负载仅可解析 {parsable} 点（截断帧？），按实际点数解析")
        count = min(count, parsable)

        asset_class = getattr(self, "asset_class", None)
        has_position = asset_class in ("futures", "option")
        # A 股指数分时 0x122D 的 variant_3 位实为成交额/100（百元），无成交量语义 → vol=None、amount=variant_3×100。
        # HK_INDEX(27) EX 分时的 variant_3 位实为成交额/1000（千元）→ vol=None、amount=variant_3×1000。
        # 其他 EX 指数市场（62/102/12 等）是真量，禁止清空。
        ex_channel = getattr(self, "_EX_CHANNEL", False)
        index_like = asset_class == "index" and not ex_channel
        ex27 = asset_class == "index" and ex_channel and getattr(self, "market", -1) == 27
        vol_factor = 1000.0 if ex27 else 100.0
        points = []
        for i in range(count):
            offset = 35 + i * 18
            minutes, price, avg, variant_3, variant_4 = struct.unpack_from("<HffIf", body, offset)
            points.append(
                OrderedDict(
                    [
                        ("hour", minutes // 60 % 24),
                        ("minute", minutes % 60),
                        ("price", price),
                        ("avg_price", avg),
                        ("vol", None if (index_like or ex27) else float(variant_3)),
                        ("amount", float(variant_3) * vol_factor if (index_like or ex27) else None),
                        ("time", "%02d:%02d" % (minutes // 60 % 24, minutes % 60)),
                        ("asset_class", asset_class),
                        # 期货/期权：第 5 个 4 字节是 **u32 持仓量**（按 float 读会得到 denormal
                        # 伪 0；CUL8 末点与当日 VolInStock 精确相等；期权实测
                        # 50ETF购2800=30,608、HO 期权=21）。
                        # 其余品种该字段非行情数据（A 股 0 / 港股 0 / 美股为内部 ID）。
                        ("position",
                         struct.unpack("<I", struct.pack("<f", variant_4))[0] if has_position else None),
                    ]
                )
            )

        return points
