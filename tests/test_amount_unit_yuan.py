# -*- coding: utf-8 -*-
"""全库成交额统一为元 · 有牙测试（2026-11-29，改前红/改后绿）。

铁律：所有输出 amount 列语义=成交额、单位元。本轮改动清单 A-E：
- A/B：EX vipdoc 日线 reader f32×1e6（百万元→元）+ writer 对称 ÷1e6（往返无损）；
      68/69/70 加入 f32 分型（同形态 oracle 确证）。
- C：MAC EX 指数 bars 62/102/68/69/70 field5×1e6（百万元→元），仅 27 清 vol。
- D/E：EX 在线/区间 bars market 62/102/68/69/70 按 27 特化：field5×1e6、position=0、trade=None。
"""
import struct
import tempfile
import unittest
from pathlib import Path

from tdxpy.reader.exhq_daily_bar_reader import (
    TdxExHqDailyBarReader,
    _VIPDOC_F32_AMOUNT_MARKETS,
)
from tdxpy.writer.exhq_daily_bar_writer import TdxExHqDailyBarWriter


def _f32_u32(value):
    return struct.unpack("<I", struct.pack("<f", value))[0]


def _write_day(path, b20_raw, volume=1091, settlement=0.0):
    with open(path, "wb") as f:
        f.write(struct.pack("<IffffIIf", 20260612, 3400., 3450., 3380., 3438.,
                            b20_raw, volume, settlement))


def _pd_na(v):
    return v is None or (isinstance(v, float) and v != v)


class TestVipdocAmountYuan(unittest.TestCase):
    """A：EX vipdoc 日线 amount 必须是元（f32 原值百万元 ×1e6）。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _read(self, mkt, code, f32_val):
        p = self.d / f"{mkt}#{code}.day"
        _write_day(p, _f32_u32(f32_val))
        return TdxExHqDailyBarReader().get_df(str(p)).iloc[0]

    def test_amount_markets_include_686970(self):
        """68/69/70 同形态 oracle 确证后必须加入 f32 分型集合。"""
        for m in (27, 62, 68, 69, 70, 102):
            self.assertIn(m, _VIPDOC_F32_AMOUNT_MARKETS, f"market {m} 应在 f32 分型集合")

    def test_csi62_amount_is_yuan(self):
        """62#000300 f32=871477.375（百万元）→ amount 必须是 ~8.71e11 元。"""
        r = self._read(62, "000300", 871477.375)
        self.assertGreater(r["amount"], 1e11, "amount 必须是元（>1e11），不能是百万元原值")
        self.assertAlmostEqual(r["amount"], 871477.375 * 1e6, delta=1e6)
        self.assertTrue(_pd_na(r["vol_in_stock"]))

    def test_hsi27_amount_is_yuan(self):
        r = self._read(27, "HSI", 316438.3125)
        self.assertAlmostEqual(r["amount"], 316438.3125 * 1e6, delta=1e6)

    def test_cni102_amount_is_yuan(self):
        r = self._read(102, "470006", 402302.9375)
        self.assertAlmostEqual(r["amount"], 402302.9375 * 1e6, delta=1e6)

    def test_market686970_amount_is_yuan(self):
        """新纳入的 68/69/70：vol_in_stock 垃圾值清空、amount=元。"""
        for mkt, code, val in ((68, "TX0001", 871477.375),
                                (69, "992006", 177887.1406),
                                (70, "HK0201", 938.8169)):
            r = self._read(mkt, code, val)
            self.assertTrue(_pd_na(r["vol_in_stock"]), f"{mkt}#{code} u32 垃圾值必须清空")
            self.assertAlmostEqual(r["amount"], val * 1e6, delta=max(1e6, val * 1e6 * 1e-6))

    def test_futures_amount_still_none(self):
        """期货持仓量语义不受影响。"""
        p = self.d / "30#CUL7.day"
        _write_day(p, 126498, settlement=104330.0)
        r = TdxExHqDailyBarReader().get_df(str(p)).iloc[0]
        self.assertEqual(r["vol_in_stock"], 126498)
        self.assertTrue(_pd_na(r["amount"]))


class TestVipdocWriterRoundTrip(unittest.TestCase):
    """B：writer 对称 ÷1e6，reader→writer→reader 往返无损。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _roundtrip(self, mkt, code, f32_val):
        src = self.d / f"{mkt}#{code}.day"
        _write_day(src, _f32_u32(f32_val))
        df = TdxExHqDailyBarReader().get_df(str(src))
        dst = self.d / f"{mkt}#OUT{code}.day"
        TdxExHqDailyBarWriter().write_df(df, str(dst))
        # 检查落盘的 b20-23 位型与原文件一致（往返无损的字节级证据）
        raw_src = struct.unpack("<I", (src.read_bytes())[20:24])[0]
        raw_dst = struct.unpack("<I", (dst.read_bytes())[20:24])[0]
        out = TdxExHqDailyBarReader().get_df(str(dst)).iloc[0]
        return out, df.iloc[0], raw_src, raw_dst

    def test_csi62_roundtrip_byte_identical(self):
        out, orig, raw_src, raw_dst = self._roundtrip(62, "000300", 871477.375)
        self.assertEqual(raw_dst, raw_src, "往返后 b20-23 f32 位型必须逐字节一致")
        self.assertAlmostEqual(out["amount"], orig["amount"], delta=1e6)

    def test_market27_roundtrip_byte_identical(self):
        out, orig, raw_src, raw_dst = self._roundtrip(27, "HSI", 316438.3125)
        self.assertEqual(raw_dst, raw_src)
        self.assertTrue(_pd_na(out["settlement"]))

    def test_market68_roundtrip_byte_identical(self):
        out, orig, raw_src, raw_dst = self._roundtrip(68, "TX0001", 871477.375)
        self.assertEqual(raw_dst, raw_src)


# --- C/D/E：在线 EX / MAC EX 指数 bars 的 amount 单位（百万元 → 元）---

import struct as _st


def _mac_header(market, code, category, count):
    h = bytearray(33)
    _st.pack_into("<H", h, 0, market)
    h[2:2 + len(code.encode("gbk"))] = code.encode("gbk")
    _st.pack_into("<H", h, 24, category)
    h[26] = 1
    _st.pack_into("<H", h, 27, count)
    _st.pack_into("<I", h, 29, 0)
    return bytes(h)


class _FakeClient:
    pass


class TestMacExIndexBarsAmountYuan(unittest.TestCase):
    """C：MAC EX 指数 bars（62/102/68/69/70）field5 百万元 → amount 元。

    只 27 清 vol（金额型）；62/102/68/69/70 的 vol 是真量，禁清。
    """

    def _parse(self, market, code, field5, vol):
        from tdxpy.parser.mac.ex_bars import ExBarsCmd
        cmd = ExBarsCmd(_FakeClient())
        cmd.setParams(market, code, 4, 0, 1)
        body = bytearray(_mac_header(market, code, 4, 1))
        body += _st.pack("<II7f", 20261127, 14 * 3600 + 55 * 60,
                         22000.0, 22500.0, 21800.0, 22354.0, field5, vol, 0.0)
        return cmd.parseResponse(bytes(body))[0]

    def test_csi62_field5_million_to_yuan(self):
        """62.000300 field5=614337.4375（百万元）→ amount=6.14e11 元；vol 真量保留。"""
        r = self._parse(62, "000300", 614337.4375, 256763808.0)
        self.assertGreater(r["amount"], 1e11, "amount 必须是元")
        self.assertAlmostEqual(r["amount"], 614337.4375 * 1e6, delta=5e7)
        self.assertAlmostEqual(r["vol"], 256763808.0, delta=100)  # 62 真量 vol 禁清

    def test_cni102_field5_million_to_yuan(self):
        r = self._parse(102, "470006", 402302.9375, 12345678.0)
        self.assertAlmostEqual(r["amount"], 402302.9375 * 1e6, delta=5e7)
        self.assertAlmostEqual(r["vol"], 12345678.0, delta=100)

    def test_market686970_field5_million_to_yuan(self):
        for mkt, code, val in ((68, "TX0001", 871477.375),
                                (69, "992006", 177887.1406),
                                (70, "HK0201", 938.8169)):
            r = self._parse(mkt, code, val, 25676.0)
            self.assertAlmostEqual(r["amount"], val * 1e6, delta=max(5e7, val * 1e6 * 1e-6),
                                   msg=f"market {mkt} amount 必须是元")

    def test_hk27_still_clears_vol(self):
        """27 仍是 vol=None + field5×1e6（不被 C 改动破坏）。"""
        r = self._parse(27, "HSI", 257140.484375, 25714.0)
        self.assertIsNone(r["vol"])
        self.assertAlmostEqual(r["amount"], 257140.484375 * 1e6, delta=2e4)


class TestExOnlineBarsAmountYuan(unittest.TestCase):
    """D/E：EX 在线/区间 bars market 62/102/68/69/70：field5×1e6、position=0、trade=None。"""

    def _parse(self, market, field5_f32):
        from tdxpy.parser.ext.ex_get_instrument_bars import GetInstrumentBars
        cmd = GetInstrumentBars(_FakeClient())
        cmd.setParams(4, market, "000300", 0, 1)
        field5_bits = _st.unpack("<I", _st.pack("<f", field5_f32))[0]
        body = bytearray(20)
        _st.pack_into("<H", body, 18, 1)
        body += _st.pack("<I", 20261127)
        body += _st.pack("<ffffIIf", 22000.0, 22500.0, 21800.0, 22354.0,
                         field5_bits, 25676, 0.0)
        return cmd.parseResponse(bytes(body))[0]

    def test_csi62_amount_yuan_position_trade_cleared(self):
        r = self._parse(62, 614337.4375)
        self.assertAlmostEqual(r["amount"], 614337.4375 * 1e6, delta=614337.4375)  # 相对 1e-6
        self.assertEqual(r["position"], 0.0, "position u32 垃圾值必须清空")
        self.assertIsNone(r["vol"], "trade u32 垃圾值必须清空")

    def test_cni102_amount_yuan(self):
        r = self._parse(102, 402302.9375)
        self.assertAlmostEqual(r["amount"], 402302.9375 * 1e6, delta=402302.9375)

    def test_market686970_amount_yuan(self):
        # 相对容差 2e-6：少乘/多乘 1e6（1e6 倍偏差）必红，小值标的高精度也守住。
        for mkt, val in ((68, 871477.375), (69, 177887.1406), (70, 938.8169)):
            r = self._parse(mkt, val)
            self.assertAlmostEqual(r["amount"], val * 1e6, delta=max(10, val * 1e6 * 2e-6),
                                   msg=f"market {mkt} amount 必须是元")
            self.assertEqual(r["position"], 0.0)
            self.assertIsNone(r["vol"])

    def test_hk27_unchanged(self):
        r = self._parse(27, 257140.484375)
        self.assertAlmostEqual(r["amount"], 257140.484375 * 1e6, delta=257140.484375)
        self.assertIsNone(r["vol"])


class TestExHistoryRangeBarsAmountYuan(unittest.TestCase):
    """E：EX 区间 bars（GetHistoryInstrumentBarsRange）market 62/68 的 amount 元 + 字段清空。

    补 I7 反驳注入盲区：此分支此前零测试守门，回退到期货分支不会使任何测试变红。
    """

    def _parse(self, market, field5_f32):
        from tdxpy.parser.ext.ex_get_history_instrument_bars_range import GetHistoryInstrumentBarsRange
        cmd = GetHistoryInstrumentBarsRange(_FakeClient())
        cmd.setParams(market, "000300", 20261127, 20261127)
        field5_bits = _st.unpack("<I", _st.pack("<f", field5_f32))[0]
        # 12B 头 + count@12（2B）+ 32B 记录（<HHffffIIf）
        body = bytearray(_st.pack("<H", 1))  # count=1 放在 offset 12（前 12B 头用 0 填充）
        body = bytearray(12) + body + _st.pack("<HHffffIIf", 300, 900, 22000.0, 22500.0,
                                               21800.0, 22354.0, field5_bits, 25676, 0.0)
        return cmd.parseResponse(bytes(body))[0]

    def test_csi62_amount_yuan_position_trade_cleared(self):
        r = self._parse(62, 614337.4375)
        self.assertAlmostEqual(r["amount"], 614337.4375 * 1e6, delta=614337.4375)
        self.assertEqual(r["position"], 0.0, "position u32 垃圾值必须清空")
        self.assertIsNone(r["vol"], "trade 非成交量，必须 None（不可写 0 误表零成交）")

    def test_market68_amount_yuan(self):
        r = self._parse(68, 871477.375)
        self.assertAlmostEqual(r["amount"], 871477.375 * 1e6, delta=871477.375)
        self.assertIsNone(r["vol"])

    def test_hk27_unchanged(self):
        r = self._parse(27, 257140.484375)
        self.assertAlmostEqual(r["amount"], 257140.484375 * 1e6, delta=257140.484375)
        self.assertIsNone(r["vol"])


if __name__ == "__main__":
    unittest.main()
