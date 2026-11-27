# -*- coding: utf-8 -*-
"""0x1237 异动 amount 改名 + EX 外盘期货 16/17/18/23 并入 futures · 有牙测试。

- 0x1237 的 `amount` 列实为竞价触发时点的量（手，≈0x123D 未匹配量），不是成交额 →
  改名为 `unmatched_vol`，输出不再有 `amount` 列（语义错误的列不允许存在）。
- EX 16 COMEX / 17 NYMEX / 18 CBOT / 23 HK金融期货的逐笔 bs_flag=方向码×10000+秒、
  trade_count=有符号持仓变化（跨通道+日线 OI 恒等式确证）→ 并入 futures 分型。
"""
import struct
import unittest
from pathlib import Path

from tdxpy.parser.mac.mac_ext import MacUnusualCmd
from tdxpy.tick_fields import classify_ex_asset
from tdxpy.tick_fields import decode_tick_fields

FIXTURES = Path(__file__).parent / "fixtures"


class _FakeClient:
    pass


class TestUnusualVolColumn(unittest.TestCase):
    """0x1237 列名：amount → unmatched_vol（量/手），旧名不得存在。"""

    def test_fixture_column_renamed(self):
        cmd = MacUnusualCmd(_FakeClient())
        cmd.setParams(0)
        rows = cmd.parseResponse((FIXTURES / "mac_ext_unusual.bin").read_bytes())
        self.assertEqual(len(rows), 4)
        r = rows[0]
        self.assertIn("unmatched_vol", r, "竞价量列必须改名 unmatched_vol")
        self.assertNotIn("amount", r, "语义错误的 amount 列不允许存在")

    def test_all_fixture_values_exact(self):
        """4 行全部精确锚（封 M5 盲区：后 3 行值损坏不能无人守门）。

        fixture 4 条竞价量(手)：000056=2879 / 000530=1319 / 000573=2350 / 000576=44275。
        改名只动列名不动数值——值与改前旧 amount 完全相同。
        """
        cmd = MacUnusualCmd(_FakeClient())
        cmd.setParams(0)
        rows = cmd.parseResponse((FIXTURES / "mac_ext_unusual.bin").read_bytes())
        self.assertEqual(len(rows), 4)
        expected = {"000056": 2879.0, "000530": 1319.0, "000573": 2350.0, "000576": 44275.0}
        for r in rows:
            self.assertIn("unmatched_vol", r)
            self.assertNotIn("amount", r)
            self.assertAlmostEqual(r["unmatched_vol"], expected[r["code"]], places=1,
                                   msg=f"{r['code']} 竞价量值必须精确（改名不改值）")
            self.assertLess(abs(r["unmatched_vol"]), 1e7, "竞价量应是手数（小值），非成交额")


class TestExForeignFutures(unittest.TestCase):
    """EX 外盘期货 16/17/18/23 并入 futures。"""

    def test_markets_classified_futures(self):
        for m in (16, 17, 18, 23):
            self.assertEqual(classify_ex_asset(m), "futures", f"外盘期货 market {m} 应并入 futures")

    def test_direction_and_position(self):
        """并入后 bs_flag 方向码+秒仍解码，但持仓变化伪值不写（2026-11-30 收紧）。

        旧断言"非0 −3664 照写"已被路2证伪：−3664 是日级 ΔOI 塞进随机逐笔
        （GC00Y 6手成交配−30853 物理不可能、11天中10天 Σpc==当日ΔOI）。
        外盘期货 position_change 一律 None；方向码/秒仍正常解码。
        """
        r = decode_tick_fields(20033, -3664, "futures", ex_channel=True, market=17)
        self.assertEqual(r["bs_label"], "中性")
        self.assertEqual(r["bs_second"], 33)
        self.assertIsNone(r["position_change"])  # 非0 也是伪值，不写
        self.assertIsNone(r["unknow_1"])
        self.assertIsNone(r["unknow_2"])

    def test_foreign_futures_zero_position_not_written(self):
        """外盘期货 16/17/18/23 的 trade_count=0 不写 position_change（防静默错数据）。

        全量分页实测：18.FV26Z 11-26 全天 1294 笔 Σpc=0 但日线 ΔOI=−597510；
        23.HSIL8 11-26 50192 笔 Σpc=0 但 ΔOI=−13365（旧记 −76074 实为 11-27）——
        0/非0 都是服务器日级 ΔOI 错配，非真逐笔持仓变化。
        """
        for m in (16, 17, 18, 23):
            r = decode_tick_fields(10022, 0, "futures", ex_channel=True, market=m)
            self.assertIsNone(r["position_change"], f"外盘期货 market {m} 的 0 不得写成持仓变化")
            self.assertIsNone(r["variant_1_kind"])
            self.assertEqual(r["bs_label"], "卖", "方向码仍须解码")
            self.assertEqual(r["bs_second"], 22)

    def test_domestic_futures_zero_position_is_real(self):
        """国内期货/已并期权的 trade_count=0 是真实 ΔOI=0，照写（不受外盘规则影响）。"""
        for m in (25, 28, 30, 4, 8):
            r = decode_tick_fields(10022, 0, "futures", ex_channel=True, market=m)
            self.assertEqual(r["position_change"], 0, f"可靠期货 market {m} 的 0 应照写")

    def test_existing_futures_unchanged(self):
        for m in (4, 6, 7, 8, 9, 25, 28, 29, 30, 47, 60, 66, 67):
            self.assertEqual(classify_ex_asset(m), "futures")

    def test_nosample_option_still_option(self):
        for m in (5, 24, 26):
            self.assertEqual(classify_ex_asset(m), "option")


if __name__ == "__main__":
    unittest.main()
