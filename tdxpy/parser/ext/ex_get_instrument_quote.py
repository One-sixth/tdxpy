# cython: language_level=3
import struct
from collections import OrderedDict

from tdxpy.parser.base import BaseParser


class GetInstrumentQuote(BaseParser):
    """EX 单只报价（0x23FA；期货/港股/美股/指数共用布局）。

    字段语义（2026-11-20 TQ 官方快照对照定案；2026-11-29 拼音字段全改英文）：
      - 期货：``vol`` = 总成交量（=官方 Volume，原 zongliang）、
        ``open_interest`` = 持仓量（=官方 VolInStock，原 chicang）、
        ``today_open`` = **今开仓量**（原 kaicang）——实测恒等式
        ``today_open - vol = 当日持仓变化``（CUL8：106,956-109,180=-2,224=ΔOI；
        CU2612：36,286-38,281=-1,995=ΔOI；IF2612：88,500-84,087=+4,413=ΔOI）
      - 港股/美股：``today_open`` 恒 0（无开仓概念）；``open_interest`` 非持仓语义
        （港股为股本量级、美股 0），勿当期货持仓使用
      - ``inner_vol``/``outer_vol`` = 内盘/外盘（原 neipan/waipai；期货为主动买/卖手数，
        标准市场同义）

    ⚠️ 外盘期货 16/17/18/23 的 ``today_open``（原 kaicang）是伪值（2026-11-30 路4
    取证 + 主会话抽验）：u32 回绕天文数（GC26Z=4294958785 即 −8511），按有符号
    解释也 |a|=8511 > vol=425（单笔 ΔOI 不可能超过成交量），23.HSIL8 恒等式亦
    不成立 → 一律清 None；``open_interest``（持仓量）保留。与逐笔 position_change
    同源（同一批市场）。
    """
    #: 外盘期货 today_open 伪值市场（16 COMEX/17 NYMEX/18 CBOT/23 香港金融期货）
    TODAY_OPEN_UNRELIABLE = frozenset({16, 17, 18, 23})

    def setParams(self, market, code):
        """

        :param market:
        :param code:
        """
        pkg = bytearray.fromhex("01 01 08 02 02 01 0c 00 0c 00 fa 23")
        pkg.extend(struct.pack("<B9s", market, code.encode("utf-8")))

        self.send_pkg = pkg

    def parseResponse(self, body_buf):
        """

        :param body_buf:
        :return:
        """
        if len(body_buf) < 20:
            return []

        pos = 0

        market, code = struct.unpack("<B9s", body_buf[pos : pos + 10])

        pos += 10
        pos += 4

        # 持仓 ((13340,), 66),
        (
            pre_close,
            open_price,
            high,
            low,
            price,
            today_open,
            _,
            total_vol,
            cur_vol,
            _,
            inner_vol,
            outer_vol,
            _,
            open_interest,
            b1,
            b2,
            b3,
            b4,
            b5,
            bv1,
            bv2,
            bv3,
            bv4,
            bv5,
            a1,
            a2,
            a3,
            a4,
            a5,
            av1,
            av2,
            av3,
            av4,
            av5,
        ) = struct.unpack("<fffffIIIIIIIIIfffffIIIIIfffffIIIII", body_buf[pos : pos + 136])

        return [
            OrderedDict(
                [
                    ("market", market),
                    ("code", code.decode("utf-8").rstrip("\x00")),
                    ("pre_close", pre_close),
                    ("open", open_price),
                    ("high", high),
                    ("low", low),
                    ("price", price),
                    # 外盘期货 16/17/18/23 的 kaicang 是 u32 回绕伪值 → 清 None；
                    # open_interest（持仓量）仍保留（真值，11/11=bars.position）。
                    ("today_open", None if market in self.TODAY_OPEN_UNRELIABLE else today_open),
                    ("vol", total_vol),  # 总成交量（原 zongliang，对齐标准快照）
                    ("cur_vol", cur_vol),  # 现量（原 xianliang，对齐标准快照）
                    ("inner_vol", inner_vol),  # 内盘（原 neipan）
                    ("outer_vol", outer_vol),  # 外盘（原 waipai）
                    ("open_interest", open_interest),  # 持仓量（原 chicang）
                    ("bid1", b1),
                    ("bid2", b2),
                    ("bid3", b3),
                    ("bid4", b4),
                    ("bid5", b5),
                    ("bid_vol1", bv1),
                    ("bid_vol2", bv2),
                    ("bid_vol3", bv3),
                    ("bid_vol4", bv4),
                    ("bid_vol5", bv5),
                    ("ask1", a1),
                    ("ask2", a2),
                    ("ask3", a3),
                    ("ask4", a4),
                    ("ask5", a5),
                    ("ask_vol1", av1),
                    ("ask_vol2", av2),
                    ("ask_vol3", av3),
                    ("ask_vol4", av4),
                    ("ask_vol5", av5),
                ]
            )
        ]
