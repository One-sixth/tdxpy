# -*- coding: utf-8 -*-
"""有牙测试：0x1237 异动 b1/b2 输出 + qty_kind 分型（P0 反例修复）。

反例背景（2026-11-30 开市取证）：门面把 b1/b2 丢了，unmatched_vol 列名
在 b2=1/5 时装的是委托总量、b2=2/4 才是未匹配量，语义不自洽。
修复：parser 输出原始 b1/b2 + 派生 qty_kind，列名 unmatched_vol 保留
（真实语义看 qty_kind）。
"""
import struct
import unittest
from pathlib import Path

from tdxpy.parser.mac.mac_ext import MacUnusualCmd

FIXTURES = Path(__file__).parent / "fixtures"


class _FakeClient:
    """parser 依赖占位——单测直接调 parseResponse，不碰 socket。"""


class TestUnusualB1B2QtyKind(unittest.TestCase):
    """b1/b2 原始列 + qty_kind 分型。"""

    @classmethod
    def setUpClass(cls):
        cls.body = (FIXTURES / "mac_ext_unusual.bin").read_bytes()
        cmd = MacUnusualCmd(_FakeClient())
        cmd.setParams(0)
        cls.rows = cmd.parseResponse(cls.body)

    def test_columns_present(self):
        """输出必须含 b1/b2/qty_kind 三列。"""
        self.assertTrue(self.rows)
        for key in ("b1", "b2", "qty_kind"):
            self.assertIn(key, self.rows[0], f"缺列 {key}")

    def test_fixture_b1b2_raw_values(self):
        """真实 fixture 的 b1/b2 原值（裁决基线，非近似）。"""
        # 从原始帧独立解出的真值：[(b1,b2)]
        expected = [(1, 2), (1, 2), (1, 1), (0, 2)]
        got = [(r["b1"], r["b2"]) for r in self.rows]
        self.assertEqual(got, expected)

    def test_qty_kind_by_b2(self):
        """type=20：b2∈{2,4}→未匹配量，b2∈{1,5}→委托总量。"""
        # fixture 4 条都是 type=20：b2=[2,2,1,2]
        kinds = [r["qty_kind"] for r in self.rows]
        self.assertEqual(kinds, ["未匹配量", "未匹配量", "委托总量", "未匹配量"])

    def test_qty_kind_synthetic_all_values(self):
        """合成帧覆盖 b2 全值域 + 非 type=20 的兜底。"""
        # 构造一条 32B 记录：head=<H6sBBBHH>, data=<BBffi>, tail=<BH> + 2B pad
        def make_row(market, code, utype, b1, b2, price, uv):
            head = struct.pack("<H6sBBBHH", market, code.encode("gbk"), 0, utype, 0, 0, 0)
            data = struct.pack("<BBffi", b1, b2, price, uv, 0)
            tail = struct.pack("<BH", 10, 1530)  # 10:15:30；head15+data14+tail3=32B
            return head + data + tail

        cases = [
            (20, 1, "委托总量"),
            (20, 5, "委托总量"),
            (20, 2, "未匹配量"),
            (20, 4, "未匹配量"),
            (20, 3, None),   # 值域内其他值不猜语义
            (3, 2, None),    # 非 type=20 不分型
            (13, 1, None),   # 竞价试买 type=0x13 不分型
        ]
        rows = []
        for utype, b2, want in cases:
            rec = make_row(0, "000001", utype, 1, b2, 10.0, 100.0)
            body = struct.pack("<H", 1) + rec  # count=1，名字表空
            out = MacUnusualCmd(_FakeClient()).parseResponse(body)
            self.assertEqual(len(out), 1)
            self.assertEqual(out[0]["type"], utype)
            self.assertEqual(out[0]["b2"], b2)
            self.assertEqual(out[0]["qty_kind"], want,
                             f"type={utype} b2={b2} 期望 {want}")

    def test_unmatched_vol_kept(self):
        """列名保留（零破坏），值不变。"""
        self.assertAlmostEqual(self.rows[0]["unmatched_vol"], 2879.0, places=1)


if __name__ == "__main__":
    unittest.main()
