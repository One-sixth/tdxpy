# -*- coding: utf-8 -*-
"""EX 全市场 vol 定义收口有牙测试（2026-11-28）：4 项改造，改造前红、改造后绿。

① 快照 0x122B HK_INDEX(27) vol=None（amount 元保留）；非27 保留。
② vipdoc EX 日线指数市场 b20-23 位 f32 成交额→amount 元、vol_in_stock=None；期货持仓量保留。
③ vipdoc 27 jiesuan=None（金额型未知口径）；非27 结算价保留。
④ classify_ex_asset(25)=futures（HK_STOCK_FUTURE 归类，消除 mac_bars amount 误标持仓量）。
"""
import struct
import tempfile
import unittest
from pathlib import Path

from tdxpy.parser.mac.mac_ext import _parse_members_response, _build_bitmap
from tdxpy.reader.exhq_daily_bar_reader import TdxExHqDailyBarReader
from tdxpy.tick_fields import classify_ex_asset
from tdxpy.writer.exhq_daily_bar_writer import TdxExHqDailyBarWriter


class _FakeClient:
    pass


def _mac_header(market, code, category, count):
    h = bytearray(33)
    struct.pack_into("<H", h, 0, market)
    h[2:2 + len(code.encode("gbk"))] = code.encode("gbk")
    struct.pack_into("<H", h, 24, category)
    h[26] = 1
    struct.pack_into("<H", h, 27, count)
    struct.pack_into("<I", h, 29, 0)
    return bytes(h)


def _quote_frame(rows, bits=(0x05, 0x07)):
    """构造 0x122B/0x122C 响应：rows=[(market, code, vol, amount)]，位图默认 vol(0x05)+amount(0x07)。"""
    bm = _build_bitmap(list(bits), size=20)
    body = bytearray(bm + struct.pack("<IH", len(rows), len(rows)))
    for market, code, vol, amount in rows:
        body += struct.pack("<H22s44s", market, code.encode("ascii"),
                            ("SYN-" + code).encode("gbk"))
        if 0x05 in bits:
            body += struct.pack("<I", vol)   # 0x05 vol u32
        if 0x07 in bits:
            body += struct.pack("<f", amount)  # 0x07 amount f32
    return bytes(body)


class TestSnapshotVolHK27(unittest.TestCase):
    """① 快照 vol：27 金额型清 None，非27 真量保留。"""

    def test_hk27_vol_cleared_amount_kept(self):
        rows = _parse_members_response(_quote_frame([(27, "HSI", 257140494, 2.571405e11)]), "0x122B")
        self.assertEqual(len(rows), 1)
        self.assertIsNone(rows[0]["vol"], "HK27 快照 vol=千元金额，必须清空")
        self.assertAlmostEqual(rows[0]["amount"], 2.571405e11, delta=1e7)

    def test_hk31_stock_vol_preserved(self):
        rows = _parse_members_response(_quote_frame([(31, "00700", 35593034, 1.24e10)]), "0x122B")
        self.assertEqual(rows[0]["vol"], 35593034, "港股个股 vol 真量，禁止清空")

    def test_csi62_index_vol_preserved(self):
        rows = _parse_members_response(_quote_frame([(62, "000300", 256763815, 6.14e11)]), "0x122B")
        self.assertEqual(rows[0]["vol"], 256763815, "CSI62 指数 vol 真量，禁止清空")

    def test_std_market_0_vol_preserved(self):
        rows = _parse_members_response(_quote_frame([(0, "000001", 12345, 9.2e8)]), "0x122C")
        self.assertEqual(rows[0]["vol"], 12345, "std 市场不受影响")

    def test_hk27_vol_only_no_amount_keeps_value(self):
        """自定义 bits 只请求 vol（无 amount）时不凭空丢数（MEDIUM 复审）。"""
        rows = _parse_members_response(
            _quote_frame([(27, "HSI", 257140494, 0)], bits=(0x05,)), "0x122B")
        self.assertEqual(rows[0]["vol"], 257140494, "无 amount 位时 vol 原值保留，不凭空清 None")
        self.assertNotIn("amount", rows[0])


def _write_day(path, rows):
    """写合成 .day：rows=[(ymd, o,h,l,c, b20_raw_u32, volume, jiesuan)]。"""
    with open(path, "wb") as f:
        for ymd, o, h, l, c, b20, vol, js in rows:
            f.write(struct.pack("<IffffIIf", ymd, o, h, l, c, b20, vol, js))


class TestVipdocExDailyFieldTypes(unittest.TestCase):
    """②③ vipdoc EX 日线字段分型。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _df(self, mkt, code, b20_raw, jiesuan=0.0):
        p = self.d / f"{mkt}#{code}.day"
        _write_day(p, [(20261127, 3400., 3450., 3380., 3438., b20_raw, 1091, jiesuan)])
        return TdxExHqDailyBarReader().get_df(str(p))

    def test_csi62_vol_in_stock_is_f32_amount(self):
        b20 = struct.unpack("<I", struct.pack("<f", 871477.4))[0]
        df = self._df(62, "000300", b20)
        self.assertIn("amount", df.columns)
        self.assertAlmostEqual(df["amount"].iloc[0], 871477.4 * 1e6, delta=1e6,
                               msg="铁律：amount 单位元（f32 百万元 ×1e6）")
        self.assertTrue(pd_isna(df["vol_in_stock"].iloc[0]), "指数 vol_in_stock 位垃圾值必须清空")
        self.assertEqual(df["vol"].iloc[0], 1091, "真成交量 volume 保留")

    def test_cni102_vol_in_stock_is_f32_amount(self):
        b20 = struct.unpack("<I", struct.pack("<f", 402302.9))[0]
        df = self._df(102, "470006", b20)
        self.assertAlmostEqual(df["amount"].iloc[0], 402302.9 * 1e6, delta=1e6)
        self.assertTrue(pd_isna(df["vol_in_stock"].iloc[0]))

    def test_hk27_jiesuan_cleared(self):
        b20 = struct.unpack("<I", struct.pack("<f", 316438.3))[0]
        df = self._df(27, "HSI", b20, jiesuan=2.3145e9)
        self.assertTrue(pd_isna(df["settlement"].iloc[0]), "27 jiesuan 金额型未知口径，必须清空")
        self.assertAlmostEqual(df["amount"].iloc[0], 316438.3 * 1e6, delta=1e6)

    def test_futures_position_and_settlement_preserved(self):
        df = self._df(30, "CUL7", 126498, jiesuan=104330.0)
        self.assertEqual(df["vol_in_stock"].iloc[0], 126498, "期货持仓量保留")
        self.assertAlmostEqual(df["settlement"].iloc[0], 104330.0, places=1)
        self.assertTrue(pd_isna(df["amount"].iloc[0]), "期货无成交额，amount=None")

    def test_nonstandard_filename_fail_closed(self):
        p = self.d / "000300.day"  # 无 {market}# 前缀
        _write_day(p, [(20261127, 1., 1., 1., 1., 0, 100, 0.)])
        with self.assertRaises(ValueError):
            TdxExHqDailyBarReader().get_df(str(p))

    def test_csi62_jiesuan_zero_retained(self):
        df = self._df(62, "000300", 1230291798, jiesuan=0.0)
        self.assertEqual(df["settlement"].iloc[0], 0.0, "62 非27，jiesuan=0 原样保留")

    def test_index_686970_now_f32_amount(self):
        """68/69/70 oracle 确证同形态后已纳入 f32 分型：u32 垃圾清空、amount=元。"""
        b20 = struct.unpack("<I", struct.pack("<f", 871477.4))[0]
        df = self._df(68, "TX0001", b20, jiesuan=0.0)
        self.assertTrue(pd_isna(df["vol_in_stock"].iloc[0]), "68 b20 u32 垃圾位必须清空")
        self.assertAlmostEqual(df["amount"].iloc[0], 871477.4 * 1e6, delta=1e6)

    def test_parse_data_by_file_still_raw_tuple(self):
        """parse_data_by_file 契约：仍返回原始 8 元组（列结构变化只在 get_df）。"""
        p = self.d / "30#CUL7.day"
        _write_day(p, [(20261127, 1., 1., 1., 1., 126498, 63667, 104330.)])
        raw = next(TdxExHqDailyBarReader().parse_data_by_file(str(p)))
        self.assertEqual(len(raw), 8)
        self.assertEqual(raw[5], 126498)  # b20 原始 u32，未被重解


def pd_isna(v):
    """避免依赖 pandas API 差异：None 或 NaN 都判为缺失。"""
    return v is None or (isinstance(v, float) and v != v)


class TestReaderWriterRoundTrip(unittest.TestCase):
    """②③ 回归：reader 输出（含 None 分型列）必须能直接喂 writer（QUICK_REFERENCE 契约）。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _roundtrip(self, mkt, code, b20_raw, jiesuan):
        src = self.d / f"{mkt}#{code}.day"
        _write_day(src, [(20261127, 3400., 3450., 3380., 3438., b20_raw, 1091, jiesuan)])
        reader = TdxExHqDailyBarReader()
        df = reader.get_df(str(src))
        dst = self.d / f"{mkt}#OUT{code}.day"  # 保持 {market}# 前缀（reader 分型需要）
        TdxExHqDailyBarWriter().write_df(df, str(dst))
        return TdxExHqDailyBarReader().get_df(str(dst)).iloc[0], df.iloc[0]

    def test_csi62_roundtrip_amount_restored_to_f32(self):
        b20 = struct.unpack("<I", struct.pack("<f", 871477.4))[0]
        out, orig = self._roundtrip(62, "000300", b20, 0.0)
        self.assertAlmostEqual(out["amount"], orig["amount"], delta=1)  # f32 往返无损
        self.assertEqual(out["vol"], 1091)
        self.assertTrue(pd_isna(out["vol_in_stock"]))

    def test_hk27_roundtrip_jiesuan_zero_filled(self):
        b20 = struct.unpack("<I", struct.pack("<f", 316438.3))[0]
        out, orig = self._roundtrip(27, "HSI", b20, 2.3145e9)
        self.assertAlmostEqual(out["amount"], orig["amount"], delta=1)
        self.assertIsNone(out["settlement"])  # 27 读回仍是 None（写回时 f32 位填 0）

    def test_futures_roundtrip_unchanged(self):
        out, orig = self._roundtrip(30, "CUL7", 126498, 104330.0)
        self.assertEqual(out["vol_in_stock"], 126498)
        self.assertAlmostEqual(out["settlement"], 104330.0, places=1)


class TestHKStockFutureClassified(unittest.TestCase):
    """④ 25 HK_STOCK_FUTURE 归类为期货。"""

    def test_market25_is_futures(self):
        self.assertEqual(classify_ex_asset(25), "futures", "25 是香港股票期货，须归类 futures")

    def test_market25_mac_bars_row_amount_zero_position_field5(self):
        """25 归类后 mac_ex_bars 走期货分支：amount=0.0、position=field5、settlement=field7
        （不再把 field5 持仓量误标为 amount——MEDIUM 复审要求钳住行为而不只分类）。"""
        from tdxpy.parser.mac.ex_bars import ExBarsCmd

        cmd = ExBarsCmd(_FakeClient())
        cmd.setParams(25, "A50L8", 4, 0, 1)
        h = bytearray(_mac_header(25, "A50L8", 4, 1))
        h += struct.pack("<II7f", 20261127, 14 * 3600 + 55 * 60,
                         22000.0, 22500.0, 21800.0, 22354.0,
                         28.0, 6.0, 16.67)  # field5=持仓量, vol=量, field7=结算价
        row = cmd.parseResponse(bytes(h))[0]
        self.assertEqual(row["asset_class"], "futures")
        self.assertEqual(row["amount"], 0.0, "期货无成交额，禁止把持仓量当 amount")
        self.assertEqual(row["position"], 28, "field5 持仓量归位 position")
        self.assertAlmostEqual(row["settlement"], 16.67, places=2)

    def test_other_markets_unchanged(self):
        self.assertEqual(classify_ex_asset(31), "stock")
        self.assertEqual(classify_ex_asset(27), "index")
        self.assertEqual(classify_ex_asset(30), "futures")
        self.assertIsNone(classify_ex_asset(999))  # 未登记仍 fail-open（既有行为）


if __name__ == "__main__":
    unittest.main()
