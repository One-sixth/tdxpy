# -*- coding: utf-8 -*-
"""有牙测试：外盘期货 16/17/18/23 报价 today_open / quote_list KaiCang 伪值清 None。

根因（2026-11-30 路4盘中取证 + 主会话抽验）：外盘期货报价的 kaicang（今开仓量）
是伪值——u32 回绕天文数（GC26Z=4294958785 即 −8511），即便按有符号解释也
|a|=8511 > vol=425（单笔 ΔOI 不可能超过成交量），23.HSIL8 恒等式也不成立。
与逐笔 position_change 同源；open_interest（持仓量）可保留（11/11=bars.position）。
"""
import pathlib
import struct
import unittest

from tdxpy.parser.ext.ex_get_instrument_quote import GetInstrumentQuote
from tdxpy.parser.ext.ex_get_instrument_quote_list import GetInstrumentQuoteList

FIXTURES = pathlib.Path(__file__).parent / "fixtures"


class _FakeClient:
    pass


def _quote_frame(market, kaicang, vol):
    """单只报价帧：10B 头(market+code) + 4B pad + 136B 数据。kaicang 在数据段 offset20。"""
    fmt = "<fffffIIIIIIIIIfffffIIIIIfffffIIIII"
    fields = [0.0] * 5 + [kaicang, 0, vol, 0, 0, 0, 0, 0, 0] + [0.0] * 5 + [0] * 5 + [0.0] * 5 + [0] * 5
    data = struct.pack(fmt, *fields)
    return struct.pack("<B9s", market, b"TEST") + b"\x00" * 4 + data


def _quote_list_frame(market, kaicang):
    """用真实 30 市场 fixture 块改 market 字节 + KaiCang 值，构造外盘期货块。

    frame: 2B num + 300B 块（块内 10B market+code + 290B 数据）；KaiCang 在块内 offset=10+24=34。
    """
    fixture = (FIXTURES / "ex_quote_list_30_c5.bin").read_bytes()
    block = bytearray(fixture[2:302])  # 第一块 300B
    block[0] = market                  # market 字节
    struct.pack_into("<I", block, 34, kaicang)  # KaiCang（数据段 offset24 + 块头10）
    return struct.pack("<H", 1) + bytes(block)


class TestTodayOpenUnreliable(unittest.TestCase):
    """单只报价 today_open：外盘期货四市场清 None。"""

    def test_unreliable_today_open_none(self):
        for market in (16, 17, 18, 23):
            rows = GetInstrumentQuote(_FakeClient()).parseResponse(_quote_frame(market, 4294958785, 425))
            self.assertEqual(len(rows), 1)
            self.assertIsNone(rows[0]["today_open"],
                              f"market={market} 回绕伪值应清 None")
            self.assertEqual(rows[0]["vol"], 425, "vol 不受影响")

    def test_reliable_today_open_kept(self):
        for market in (30, 28, 47, 25):
            rows = GetInstrumentQuote(_FakeClient()).parseResponse(_quote_frame(market, 1000, 1200))
            self.assertEqual(rows[0]["today_open"], 1000,
                             f"market={market} 可靠期货 today_open 应保留")

    def test_open_interest_kept(self):
        """open_interest（持仓量）不随 today_open 一起清。"""
        rows = GetInstrumentQuote(_FakeClient()).parseResponse(_quote_frame(16, 4294958785, 425))
        self.assertEqual(rows[0]["open_interest"], 0)  # 构造值 0，但非 None


class TestTodayOpenQuoteListUnreliable(unittest.TestCase):
    """quote_list today_open（原 KaiCang）：外盘期货四市场同样清 None。"""

    def test_unreliable_kaicang_none(self):
        for market in (16, 17, 18, 23):
            cmd = GetInstrumentQuoteList(_FakeClient())
            cmd.setParams(market, 3, 0, 1)
            rows = cmd.parseResponse(_quote_list_frame(market, 4294958785))
            self.assertEqual(len(rows), 1)
            self.assertIsNone(rows[0]["today_open"],
                              f"quote_list market={market} today_open 回绕伪值应清 None")

    def test_reliable_kaicang_kept(self):
        cmd = GetInstrumentQuoteList(_FakeClient())
        cmd.setParams(30, 3, 0, 1)
        rows = cmd.parseResponse(_quote_list_frame(30, 1000))
        self.assertEqual(rows[0]["today_open"], 1000, "国内期货 today_open 应保留")


if __name__ == "__main__":
    unittest.main()
