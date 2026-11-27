# -*- coding: utf-8 -*-
"""MAC 品种分型解码单测（2026-11-20，TQ 官方对照定案）。

覆盖：
- K 线第 5/7 字段三分型（个股/基金 = 成交额 + 流通股本；指数 = 成交额 + u16 涨跌家数；
  期货 = 持仓量 + 成交量 + 结算价）
- 分时第 5 字段（期货持仓量，其余 None）
- 0x122B/0x122C 位图字段名（0x08-0x2D 官方对照）与 0x0A/0x0B 的 float 修正

fixture 复用真实存档（mac_122e_sh600000 / mac_ex_122e_usAAPL / 分时两份）；
指数与期货用合成帧（字段语义已用 TQ 官方值定案）。
运行：python -m pytest tests/test_mac_field_decode.py -q
"""
import struct
import unittest
from pathlib import Path

from tdxpy.parser.mac.ex_bars import ExBarsCmd
from tdxpy.parser.mac.ex_bars import ExMinuteCmd
from tdxpy.parser.mac.mac_bars import MacBarsCmd
from tdxpy.parser.mac.mac_ext import _MEMBER_FIELD_NAMES
from tdxpy.parser.mac.mac_ext import _field_fmt
from tdxpy.parser.mac.mac_ext import _parse_members_response
from tdxpy.parser.mac.mac_minute import MacMinuteCmd

FIXTURES = Path(__file__).parent / "fixtures"


class _FakeClient:
    """parser 构造只需占位。"""


def _bar_body(count, record):
    """33B 头（count@27）+ 记录。"""
    header = bytearray(33)
    struct.pack_into("<H", header, 27, count)
    return bytes(header) + record


def _minute_body(count, record):
    """35B 头（count@33）+ 记录。"""
    header = bytearray(35)
    struct.pack_into("<H", header, 33, count)
    return bytes(header) + record


class TestBarsFields(unittest.TestCase):
    """0x122E 第 5/7 字段三分型。"""

    def test_stock_float_shares(self):
        cmd = MacBarsCmd(_FakeClient())
        cmd.setParams(1, "600000", 4, 0, 5, 0)
        rows = cmd.parseResponse((FIXTURES / "mac_122e_sh600000.bin").read_bytes())
        r = rows[-1]
        self.assertEqual(r["asset_class"], "stock")
        self.assertAlmostEqual(r["float_shares"], 3330583.75, places=2)  # 官方 ActiveCapital
        self.assertIsNone(r["up_count"])
        self.assertIsNone(r["settlement"])
        self.assertEqual(r["position"], 0.0)
        self.assertAlmostEqual(r["amount"], 528825856.0, places=2)

    def test_hk_us_stock_float_shares(self):
        cmd = ExBarsCmd(_FakeClient())
        cmd.setParams(74, "AAPL", 4, 0, 5, 0)
        r = cmd.parseResponse((FIXTURES / "mac_ex_122e_usAAPL.bin").read_bytes())[-1]
        self.assertEqual(r["asset_class"], "stock")
        self.assertAlmostEqual(r["float_shares"], 1459418.0, places=2)
        self.assertEqual(r["position"], 0.0)

    def test_index_up_down_counts(self):
        """A 股指数第 7 字段 = u16 上涨家数 | u16 下跌家数（上证 360/1963）。"""
        record = struct.pack("<II7f", 20261119, 0, 3583.12, 3584.28, 3547.94, 3577.62,
                             636909060096.0, 412912768.0,
                             struct.unpack("<f", struct.pack("<I", (1963 << 16) | 360))[0])
        cmd = MacBarsCmd(_FakeClient())
        cmd.setParams(1, "000001", 4, 0, 1, 0)
        r = cmd.parseResponse(_bar_body(1, record))[0]
        self.assertEqual(r["asset_class"], "index")
        self.assertEqual((r["up_count"], r["down_count"]), (360, 1963))
        self.assertIsNone(r["float_shares"])
        self.assertAlmostEqual(r["amount"], 636909060096.0, places=2)

    def test_ex_index_does_not_split(self):
        """恒指第 7 字段为 0，EX 指数不按 u16 涨跌家数拆（避免输出伪 0/0）。"""
        record = struct.pack("<II7f", 20261119, 0, 23049.65, 23049.65, 22772.21, 22841.62,
                             229548.6875, 22955.0, 0.0)
        cmd = ExBarsCmd(_FakeClient())
        cmd.setParams(27, "HSI", 4, 0, 1, 0)
        r = cmd.parseResponse(_bar_body(1, record))[0]
        self.assertEqual(r["asset_class"], "index")
        self.assertIsNone(r["up_count"])
        self.assertIsNone(r["down_count"])

    def test_futures_position_and_settlement(self):
        """期货：第 5 = 持仓量、第 7 = 结算价、amount 置 0（CUL8 2026-11-19 实测值）。"""
        record = struct.pack("<II7f", 20261119, 0, 97230.0, 97340.0, 94120.0, 94720.0,
                             214551.0, 258837.0, 95600.0)
        cmd = ExBarsCmd(_FakeClient())
        cmd.setParams(30, "CUL8", 4, 0, 1, 0)
        r = cmd.parseResponse(_bar_body(1, record))[0]
        self.assertEqual(r["asset_class"], "futures")
        self.assertEqual(r["position"], 214551)
        self.assertAlmostEqual(r["settlement"], 95600.0, places=2)
        self.assertEqual(r["amount"], 0.0)
        self.assertIsNone(r["float_shares"])


class TestMinuteFields(unittest.TestCase):
    """0x122D 第 5 字段：期货 = 持仓量，其余 None。"""

    def test_stock_no_position(self):
        cmd = MacMinuteCmd(_FakeClient())
        cmd.setParams(1, "600000", 0)
        p = cmd.parseResponse((FIXTURES / "mac_122d_sh600000.bin").read_bytes())[0]
        self.assertEqual(p["asset_class"], "stock")
        self.assertIsNone(p["position"])

    def test_futures_position(self):
        # 第 5 个 4 字节是 u32 持仓量（位型按 float 读为 denormal）
        field5 = struct.unpack("<f", struct.pack("<I", 194268))[0]
        record = struct.pack("<HffIf", 1260, 96690.0, 96833.74, 4448, field5)
        cmd = ExMinuteCmd(_FakeClient())
        cmd.setParams(30, "CUL8", 20261119)
        p = cmd.parseResponse(_minute_body(1, record))[0]
        self.assertEqual(p["asset_class"], "futures")
        self.assertEqual(p["position"], 194268)

    def test_option_position(self):
        """期权同槽位也是持仓量（2026-11-20 实测：50ETF 购 2800 = 30,608）。

        2026-11-29 起期权逐笔编码与期货同构已并入 futures 分型，故 asset_class=futures。
        """
        field5 = struct.unpack("<f", struct.pack("<I", 30608))[0]
        record = struct.pack("<HffIf", 838, 0.0576, 0.0591, 111, field5)
        cmd = ExMinuteCmd(_FakeClient())
        cmd.setParams(8, "10011425", 20261120)
        p = cmd.parseResponse(_minute_body(1, record))[0]
        self.assertEqual(p["asset_class"], "futures", "期权已并入 futures 分型（编码同构）")
        self.assertEqual(p["position"], 30608)


class TestMemberBitmapFields(unittest.TestCase):
    """0x122B/0x122C 位图：0x0A/0x0B float 修正 + 官方字段名。"""

    def test_field_formats(self):
        self.assertEqual(_field_fmt(0x08), "<I")   # 内盘
        self.assertEqual(_field_fmt(0x0A), "<f")   # 总股本（非 u32）
        self.assertEqual(_field_fmt(0x0B), "<f")   # 流通股本
        self.assertEqual(_field_fmt(0x13), "<I")   # 日期
        self.assertEqual(_field_fmt(0x14), "<I")   # 时间
        self.assertEqual(_field_fmt(0x2E), "<i")

    def test_names(self):
        expected = {
            0x08: "inside_vol", 0x09: "outside_vol", 0x0A: "total_shares",
            0x0B: "float_shares", 0x0D: "bvps", 0x0F: "market_cap",
            0x10: "dynamic_pe", 0x11: "bid1", 0x12: "ask1", 0x17: "zangsu",
            0x18: "bid1_vol", 0x19: "ask1_vol", 0x1A: "now_vol", 0x1B: "turnover_rate",
            0x20: "limit_up", 0x21: "limit_down", 0x26: "avg_price",
            0x29: "net_profit", 0x2A: "revenue", 0x2D: "free_float_shares",
        }
        for bit, name in expected.items():
            self.assertEqual(_MEMBER_FIELD_NAMES[bit], name, hex(bit))

    def test_parse_total_and_float_shares(self):
        bitmap = bytearray(20)
        for bit in (0x0A, 0x0B):
            bitmap[bit // 8] |= 1 << (bit % 8)
        body = (
            bytes(bitmap)
            + struct.pack("<IH", 1, 1)
            + struct.pack("<H22s44s", 0, b"000002", b"\x00" * 44)
            + struct.pack("<ff", 1193071.0, 971511.31)
        )
        row = _parse_members_response(body, "0x122B")[0]
        self.assertAlmostEqual(row["total_shares"], 1193071.0, places=2)
        self.assertAlmostEqual(row["float_shares"], 971511.31, places=2)


if __name__ == "__main__":
    unittest.main()
