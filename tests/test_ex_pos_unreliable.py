# -*- coding: utf-8 -*-
"""有牙测试：外盘期货 16/17/18/23 逐笔 position_change 恒 None（两路径一致）。

根因（2026-11-30 路2取证 + 主会话核实）：
- std EX 路径（ex_get_history_transaction_data.py:157）此前直接输出 zengcang 原值，
  无防护 —— GC00Y 那笔 volume=6 手配 pc=−30853 是日级 ΔOI 塞进随机逐笔。
- MAC EX 路径（tick_fields.py:_EX_FUTURES_POS_UNRELIABLE）此前只"0 不写、非0 写"，
  但非0 同样是日级聚合伪值（11天中10天 Σpc==当日 ΔOI）。
修复：两路径对 16/17/18/23 的逐笔持仓变化一律 None；日 ΔOI 走 bars.position。
其他期货（国内 28/29/30/47、25 港股票期货、期权 4/6/7/8/9/67）真逐笔持仓变化保留。
"""
import struct
import unittest

from tdxpy.parser.ext.ex_get_history_transaction_data import GetHistoryTransactionData
from tdxpy.parser.ext.ex_get_transaction_data import GetTransactionData as GetCurrentTransactionData
from tdxpy.tick_fields import decode_tick_fields


class _FakeClient:
    pass


def _ex_frame(market, records):
    """构造 EX 逐笔帧：16B 头 + N×16B 记录（<HIIiH: time/price/vol/zengcang/direction）。"""
    head = struct.pack("<B9s4sH", market, b"TESTCODE", b"\x00" * 4, len(records))
    body = head
    for t, price, vol, zc, direction in records:
        body += struct.pack("<HIIiH", t, price, vol, zc, direction)
    return body


class TestStdExPositionUnreliable(unittest.TestCase):
    """std EX 通道（0x0FC6）：外盘期货四市场 position_change 恒 None。"""

    def _parse(self, market, zengcang):
        p = GetHistoryTransactionData(_FakeClient())
        p.setParams(market, "TESTCODE", 20261126, 0, 10)
        # direction=方向码×10000+秒：买(0)×10000+5 秒=5
        return p.parseResponse(_ex_frame(market, [(600, 100000, 6, zengcang, 5)]))[0]

    def test_unreliable_markets_force_none(self):
        for market in (16, 17, 18, 23):
            row = self._parse(market, -30853)  # 路2的决定性伪值
            self.assertIsNone(row["position_change"],
                              f"market={market} 外盘期货伪值应清 None，实得 {row['position_change']}")

    def test_zero_also_none(self):
        for market in (16, 17, 18, 23):
            row = self._parse(market, 0)
            self.assertIsNone(row["position_change"])

    def test_reliable_futures_keep_value(self):
        """国内期货/港股票期货的真逐笔持仓变化保留（不误伤）。"""
        for market, zc in ((30, -5), (28, 12), (47, 3), (25, 8)):
            row = self._parse(market, zc)
            self.assertEqual(row["position_change"], zc,
                             f"market={market} 可靠期货持仓变化应保留 {zc}")

    def test_other_columns_intact(self):
        """清 position_change 不影响价格/量/方向等列。"""
        row = self._parse(16, -30853)
        self.assertEqual(row["price"], 100000)  # EX 0x0FC6 raw price（定点×1000，parser 原样透传）
        self.assertEqual(row["vol"], 6)
        self.assertEqual(row["direction"], 1)

    def test_position_label_also_none(self):
        """开平标签 nature_name 由伪 zengcang 推导，同样不可靠 → 一并清 None。"""
        for market in (16, 17, 18, 23):
            row = self._parse(market, -30853)
            self.assertIsNone(row["position_label"],
                              f"market={market} 伪持仓变化推出的开平标签应清 None")

    def test_reliable_futures_keep_label(self):
        """可靠期货的开平标签保留（不误伤）。"""
        row = self._parse(30, -5)
        self.assertIsNotNone(row["position_label"], "国内期货开平标签应保留")


class TestCurrentExPositionUnreliable(unittest.TestCase):
    """EX 当日逐笔（0x23FC，ex_get_transaction_data）：外盘期货同样清 None。

    复审 HIGH：此前只修了历史通道 + MAC 路径，漏了这条 sibling 路径。
    """

    def _parse(self, market, zengcang):
        p = GetCurrentTransactionData(_FakeClient())
        p.setParams(market, "TESTCODE", 0, 10)
        return p.parseResponse(_ex_frame(market, [(600, 100000, 6, zengcang, 5)]))[0]

    def test_unreliable_markets_force_none(self):
        for market in (16, 17, 18, 23):
            for zc in (-30853, 0):
                row = self._parse(market, zc)
                self.assertIsNone(row["position_change"],
                                  f"当日通道 market={market} zc={zc} 应清 None")
                self.assertIsNone(row["position_label"],
                                  f"当日通道 market={market} zc={zc} label 应清 None")

    def test_reliable_futures_keep(self):
        for market, zc in ((30, -5), (25, 8)):
            row = self._parse(market, zc)
            self.assertEqual(row["position_change"], zc)
            self.assertIsNotNone(row["position_label"])


class TestMacExPositionUnreliable(unittest.TestCase):
    """MAC EX 通道（decode_tick_fields）：非0伪值同样不写（此前只清0）。"""

    def test_unreliable_nonzero_not_written(self):
        for market in (16, 17, 18, 23):
            row = decode_tick_fields(5, -30853, "futures", ex_channel=True, market=market)
            self.assertIsNone(row["position_change"],
                              f"MAC EX market={market} 非0伪值应不写")

    def test_reliable_futures_nonzero_written(self):
        for market in (28, 29, 30, 47, 25):
            row = decode_tick_fields(5, -30853, "futures", ex_channel=True, market=market)
            self.assertEqual(row["position_change"], -30853,
                             f"MAC EX market={market} 可靠期货应写持仓变化")


if __name__ == "__main__":
    unittest.main()
