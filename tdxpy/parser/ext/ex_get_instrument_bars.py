# cython: language_level=3
import struct
from collections import OrderedDict

from tdxpy.helper import get_datetime
from tdxpy.parser.base import BaseParser

#: 权益类 EX 市场（28B 记录第 5 字段 = float 成交额）：港股主板 31 / 香港创业板 48 /
#: 香港基金 49 / 新三板 44 / 美股 74；2026-11-20 恒等式补测新增 德国股票 73 / 新加坡股票 78 /
#: 英国股票 75 / B股转H股 43 / 香港债券 22（float 重解释后 amount/(close×vol) 实测
#: 0.99~1.02：de.SAP/de.SIE/sg.D05/sg.O39/us.MSFT ≈1.0、uk.HSBA/VOD/BP./AZN ≈1.005、
#: hk.04273/04286/04701 ≈1.0、43.299601 ≈1.0；港股主板/基金 vol 单位=手，恒等式 ×100）。
#: 2026-12-03 字段命名统一：K 线成交量输出列 trade→vol（语义不变，恒等式改读 vol）。
#: 其余市场（期货/期权/指数类）第 5 字段 = int 持仓量。港股暗盘 98 无数据未验证不登记。
#: 未登记市场保持期货分支（position=int），新增市场须先做恒等式实测再加。
_AMOUNT_MARKETS = frozenset({31, 48, 49, 44, 74, 73, 78, 75, 43, 22})

#: EX 金额型指数市场（第 5 字段 = f32 成交额百万元，铁律 amount=元 → ×1e6）：
#: 27 HK_INDEX / 62 CSI / 102 CNI / 68-70（oracle 逐值确证 2026-11-28/29）。
#: 这些市场走期货分支会把 f32 位当 u32 持仓量读出垃圾（~1.2e9），且无 amount——按 market 特化。
#: ⚠️ 禁按 asset_class 一刀切；未确证市场（如 GLOBAL12）保持期货分支 fail-closed。
_EX_INDEX_AMOUNT_MARKETS = frozenset({27, 62, 68, 69, 70, 102})


class GetInstrumentBars(BaseParser):
    def setParams(self, category, market, code, start, count):
        """

        :param category:
        :param market:
        :param code:
        :param start:
        :param count:
        """
        if type(code) is str:
            code = code.encode("utf-8")

        pkg = bytearray.fromhex("01 01 08 6a 01 01 16 00 16 00")
        pkg.extend(bytearray.fromhex("ff 23"))

        self.category = category
        self.market = market
        pkg.extend(struct.pack("<B9sHHIH", market, code, category, 1, start, count))

        # 这个1还不确定是什么作用，疑似和是否复权有关
        self.send_pkg = pkg

    def parseResponse(self, body_buf):
        """

        :param body_buf:
        :return:
        """
        pos = 0
        pos += 18

        (ret_count,) = struct.unpack("<H", body_buf[pos : pos + 2])
        pos += 2

        klines = []

        for _ in range(ret_count):
            year, month, day, hour, minute, pos = get_datetime(self.category, body_buf, pos)

            if self.market in _EX_INDEX_AMOUNT_MARKETS:
                # EX 金额型指数（27 HK_INDEX / 62 CSI / 102 CNI / 68-70）：第 5 字段按 f32
                # 读是百万元成交额（期货分支误按 u32 读成 position 垃圾）。铁律：amount=field5(f32)×1e6（元）。
                # 不加入 _AMOUNT_MARKETS（那只会得到百万元 amount 且 vol 仍错）。
                # 第 6 字段 u32：102 CNI 实测=真成交量（万手，与 mac_ex_bars.vol 逐值 1.0000），
                # 2026-12-03 开 vol；27/62/68/69/70 未验证、维持 None（待各自 oracle）。
                open_price, high, low, close, variant_4, variant_3, price = struct.unpack(
                    "<fffffIf", body_buf[pos : pos + 28]
                )
                position = 0.0
                vol = variant_3 if self.market == 102 else None  # 仅 102 开真量，其余维持 None
                amount = variant_4 * 1e6
            elif self.market in _AMOUNT_MARKETS:
                # 权益类（港股/创业板/港基/新三板/美股）：第 5 字段 = float 成交额
                open_price, high, low, close, amount, vol, price = struct.unpack(
                    "<fffffIf", body_buf[pos : pos + 28]
                )
                position = 0.0  # 权益类无持仓概念，占位保持列结构
            else:
                # 期货/期权类：第 5 字段 = int 持仓量；price 字段实为结算价（settle）
                open_price, high, low, close, position, vol, price = struct.unpack(
                    "<ffffIIf", body_buf[pos : pos + 28]
                )
                amount = 0.0  # 期货类 28B 记录无成交额字段（0 占位，语义与 EX 日线 reader 一致）

            # 28B 记录仅 offset 16-19 语义按市场分两类（权益=float 成交额 / 期货=int 持仓），
            # 其余字节布局两类完全一致（2026-11-04 勘误：此前"EX K 线无成交额"结论
            # 对权益类不成立——原实现把 amount 字节按 I 读成 position 垃圾值）。
            pos += 28

            kline = OrderedDict(
                [
                    ("open", open_price),
                    ("high", high),
                    ("low", low),
                    ("close", close),
                    ("position", position),
                    ("vol", vol),
                    ("price", price),
                    ("year", year),
                    ("month", month),
                    ("day", day),
                    ("hour", hour),
                    ("minute", minute),
                    ("datetime", "%d-%02d-%02d %02d:%02d" % (year, month, day, hour, minute)),
                    ("amount", amount),
                ]
            )

            klines.append(kline)

        return klines
