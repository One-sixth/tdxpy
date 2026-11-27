# -*- coding: utf-8 -*-
"""未实测期权逐笔并入 futures 分型 · 有牙测试（2026-11-29，改前红/改后绿）。

审计实证：期权 4/6/7/8/9/67 的 bs_flag=方向码×10000+秒、trade_count=逐笔持仓变化，
与 futures 完全同构（6 市场全量双通道交叉 + 日线 Σvol 恒等式）。并入 futures 分支解码，
无需新分支。无样本市场（5/24/26）保持 option fail-closed，不臆测。
"""
import unittest

from tdxpy.tick_fields import classify_ex_asset
from tdxpy.tick_fields import decode_tick_fields


class TestOptionTickAsFutures(unittest.TestCase):
    """实测期权市场并入 futures 分型 + 方向码/秒位/持仓变化解码。"""

    def test_option_markets_classified_futures(self):
        for market in (4, 6, 7, 8, 9, 67):
            self.assertEqual(classify_ex_asset(market), "futures",
                             f"期权 market {market} 应并入 futures（编码同构）")

    def test_nosample_option_markets_stay_option(self):
        """无样本市场（5/24/26）保持 option——fail-closed，不臆测。"""
        for market in (5, 24, 26):
            self.assertEqual(classify_ex_asset(market), "option",
                             f"无样本 market {market} 保持 option")

    def test_bs_flag_direction_and_second(self):
        """bs_flag=方向码×10000+秒：22→买/22秒；10022→卖/22秒；20053→中性/53秒。"""
        r = decode_tick_fields(22, -1, "futures", ex_channel=True, hour=13, minute=19)
        self.assertEqual(r["bs_label"], "买")
        self.assertEqual(r["direction"], 1)
        self.assertEqual(r["bs_second"], 22)
        self.assertEqual(r["time_bs"], "13:19:22")

        r_sell = decode_tick_fields(10022, -1, "futures", ex_channel=True)
        self.assertEqual(r_sell["bs_label"], "卖")
        self.assertEqual(r_sell["direction"], -1)

        r2 = decode_tick_fields(20053, 0, "futures", ex_channel=True)
        self.assertEqual(r2["bs_label"], "中性")
        self.assertEqual(r2["bs_second"], 53)

    def test_trade_count_as_position_change(self):
        """EX futures 的 trade_count=持仓变化（有符号，可正负）。"""
        r = decode_tick_fields(10022, -101, "futures", ex_channel=True)
        self.assertEqual(r["variant_1_kind"], "position_change")
        self.assertEqual(r["position_change"], -101)
        self.assertIsNone(r["unknow_1"])
        self.assertIsNone(r["unknow_2"])

    def test_futures_markets_unchanged(self):
        """既有期货市场不受影响。"""
        for market in (25, 28, 29, 30, 47, 66, 60):
            self.assertEqual(classify_ex_asset(market), "futures")


if __name__ == "__main__":
    unittest.main()
