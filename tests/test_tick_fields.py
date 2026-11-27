# -*- coding: utf-8 -*-
"""逐笔多义字段解码单测（2026-11-20 新增）。

覆盖 ``tdxpy.tick_fields`` 的品种分型 / bs_flag 三套编码空间 / trade_count 三种语义，
以及 MAC 0x122F（A 股 + MAC EX）与 EX 0x0FC6 历史分笔的列落地。

fixture 复用真实服务器响应存档（sh600000 逐笔 50 笔、恒指 HSI 逐笔 50 笔）；
期货逐笔用合成帧（字段语义已在 2026-11-11 在线定案，帧布局与 fixture 同构）。
运行：python -m pytest tests/test_tick_fields.py -q
"""
import struct
import unittest
from pathlib import Path

from tdxpy.parser.ext.ex_get_history_transaction_data import GetHistoryTransactionData
from tdxpy.parser.mac.ex_bars import ExTicksCmd
from tdxpy.parser.mac.mac_ticks import MacTicksCmd
from tdxpy.tick_fields import classify_ex_asset
from tdxpy.tick_fields import classify_std_asset
from tdxpy.tick_fields import decode_tick_fields

FIXTURES = Path(__file__).parent / "fixtures"


class _FakeClient:
    """parser 构造只需占位（单测直接调 parseResponse，不走 socket）。"""


class TestAssetClassify(unittest.TestCase):
    """品种分型：标准通道按代码段，EX 通道按 ExMarket id。"""

    def test_std_stock(self):
        self.assertEqual(classify_std_asset(1, "600000"), "stock")
        self.assertEqual(classify_std_asset(0, "000001"), "stock")   # 深市 000001=平安
        self.assertEqual(classify_std_asset(2, "920002"), "stock")

    def test_std_index(self):
        self.assertEqual(classify_std_asset(1, "000001"), "index")   # 沪市 000001=上证指数
        self.assertEqual(classify_std_asset(0, "399001"), "index")
        self.assertEqual(classify_std_asset(2, "899050"), "index")

    def test_std_fund_bond_preferred(self):
        self.assertEqual(classify_std_asset(1, "510300"), "fund")
        self.assertEqual(classify_std_asset(0, "159915"), "fund")
        self.assertEqual(classify_std_asset(1, "110059"), "bond")
        self.assertEqual(classify_std_asset(1, "360001"), "preferred")

    def test_std_unknown_segment_raises(self):
        # 79 段为交易所内部占用段（未登记）——权威判定 fail-closed，不吞异常
        with self.assertRaises(NotImplementedError):
            classify_std_asset(1, "790001")
        with self.assertRaises(NotImplementedError):
            classify_std_asset(9, "600000")

    def test_ex_markets(self):
        for market in (28, 29, 30, 47, 66, 60):
            self.assertEqual(classify_ex_asset(market), "futures", market)
        # 期权 4/6/7/8/9/67 逐笔编码与期货同构（2026-11-29 oracle），已并入 futures
        for market in (4, 6, 7, 8, 9, 67):
            self.assertEqual(classify_ex_asset(market), "futures", market)
        # 无样本市场保持 option（fail-closed）
        for market in (5, 24, 26):
            self.assertEqual(classify_ex_asset(market), "option", market)
        for market in (12, 27, 42, 62, 68, 69, 70, 102, 105):
            self.assertEqual(classify_ex_asset(market), "index", market)
        for market in (1, 22, 31, 43, 44, 48, 49, 73, 74, 75, 78, 98):
            self.assertEqual(classify_ex_asset(market), "stock", market)
        self.assertIsNone(classify_ex_asset(46))   # 上海黄金：编码未实测，不猜测
        self.assertIsNone(classify_ex_asset("us"))  # 别名不是 id，分型一律走 int


class TestDecodeSmallSpace(unittest.TestCase):
    """小值空间 {0,1,2,5,8}：个股 / ETF / 北交所 / 美股共用。"""

    def _decode(self, bs_flag, trade_count=7):
        return decode_tick_fields(bs_flag, trade_count, "stock", hour=9, minute=30)

    def test_directions(self):
        self.assertEqual((self._decode(0)["bs_label"], self._decode(0)["direction"]), ("买", 1))
        self.assertEqual((self._decode(1)["bs_label"], self._decode(1)["direction"]), ("卖", -1))
        self.assertEqual((self._decode(2)["bs_label"], self._decode(2)["direction"]), ("中性", 0))

    def test_non_direction_flags(self):
        for flag in (5, 8):
            row = self._decode(flag)
            self.assertIsNone(row["direction"])
            self.assertIn(row["bs_label"], ("盘后", "竞价委托"))
        self.assertEqual(self._decode(5)["bs_label"], "盘后")
        self.assertEqual(self._decode(8)["bs_label"], "竞价委托")

    def test_unknown_value(self):
        row = self._decode(99)
        self.assertIsNone(row["bs_label"])
        self.assertIsNone(row["direction"])
        self.assertEqual(row["unknow_1"], 99)

    def test_stock_trade_count_is_trades(self):
        row = self._decode(0, 285)
        self.assertEqual(row["variant_1_kind"], "trades")
        self.assertEqual(row["trades"], 285)
        self.assertIsNone(row["avg_price"])
        self.assertIsNone(row["unknow_2"])

    def test_bond_decoded(self):
        """债券走小值空间 + 成交笔数（2026-11-20 实测：019547/113692/123107）。"""
        row = decode_tick_fields(1, 4, "bond", hour=10, minute=30)
        self.assertEqual((row["bs_label"], row["direction"]), ("卖", -1))
        self.assertEqual(row["variant_1_kind"], "trades")
        self.assertEqual(row["trades"], 4)
        self.assertIsNone(row["unknow_1"])
        self.assertIsNone(row["unknow_2"])

    def test_preferred_not_decoded(self):
        """优先股仍无样本：保持 unknow 兜底，不猜编码空间。"""
        row = decode_tick_fields(0, 100, "preferred")
        self.assertIsNone(row["bs_label"])
        self.assertIsNone(row["variant_1_kind"])
        self.assertEqual(row["unknow_1"], 0)
        self.assertEqual(row["unknow_2"], 100)


class TestDecodeFundIndex(unittest.TestCase):
    """基金/指数：trade_count = 均价×1000；指数 bs_flag {2,3} 独立空间。"""

    def test_fund_avg_price(self):
        row = decode_tick_fields(0, 4032, "fund", hour=14, minute=11)
        self.assertEqual(row["variant_1_kind"], "avg_price")
        self.assertAlmostEqual(row["avg_price"], 4.032, places=6)
        self.assertIsNone(row["trades"])
        self.assertEqual(row["bs_label"], "买")

    def test_fund_after_hours_is_trades(self):
        """盘后固定价格段（bs_flag=5）trade_count 转为成交笔数，不得当均价（2026-11-20 实测）。"""
        row = decode_tick_fields(5, 67, "fund", hour=15, minute=5)
        self.assertEqual(row["variant_1_kind"], "trades")
        self.assertEqual(row["trades"], 67)
        self.assertIsNone(row["avg_price"])
        self.assertEqual(row["bs_label"], "盘后")

    def test_fund_auction_order_is_trades(self):
        row = decode_tick_fields(8, 3, "fund", hour=9, minute=25)
        self.assertEqual(row["variant_1_kind"], "trades")
        self.assertEqual(row["trades"], 3)

    def test_index_aggregate(self):
        row = decode_tick_fields(2, 3519518, "index", hour=14, minute=7)
        self.assertEqual(row["asset_class"], "index")
        self.assertEqual(row["bs_label"], "聚合笔")
        self.assertIsNone(row["direction"])
        self.assertEqual(row["variant_1_kind"], "avg_price")
        self.assertAlmostEqual(row["avg_price"], 3519.518, places=6)

    def test_index_opening_auction(self):
        self.assertEqual(decode_tick_fields(3, 1000, "index")["bs_label"], "开盘竞价")


class TestDecodeFutures(unittest.TestCase):
    """期货复合编码：方向码×10000+秒。"""

    def test_sell_with_second(self):
        row = decode_tick_fields(10027, -3, "futures", ex_channel=True, hour=14, minute=49)
        self.assertEqual(row["bs_label"], "卖")
        self.assertEqual(row["direction"], -1)
        self.assertEqual(row["bs_second"], 27)
        self.assertEqual(row["time_bs"], "14:49:27")
        self.assertEqual(row["variant_1_kind"], "position_change")
        self.assertEqual(row["position_change"], -3)
        self.assertIsNone(row["trades"])

    def test_buy_second_zero(self):
        row = decode_tick_fields(0, 2, "futures", ex_channel=True, hour=9, minute=30)
        self.assertEqual(row["bs_label"], "买")
        self.assertEqual(row["bs_second"], 0)
        self.assertEqual(row["time_bs"], "09:30:00")

    def test_neutral(self):
        row = decode_tick_fields(20058, 0, "futures", ex_channel=True)
        self.assertEqual((row["bs_label"], row["direction"]), ("中性", 0))
        self.assertEqual(row["bs_second"], 58)

    def test_out_of_range_second_is_none(self):
        row = decode_tick_fields(10099, 1, "futures", ex_channel=True, hour=14, minute=49)
        self.assertIsNone(row["bs_second"])
        self.assertIsNone(row["time_bs"])
        self.assertEqual(row["bs_label"], "卖")  # 方向码仍可解

    def test_ex_equity_trade_count_unused(self):
        row = decode_tick_fields(1, 0, "stock", ex_channel=True)
        self.assertEqual((row["bs_label"], row["direction"]), ("卖", -1))
        self.assertIsNone(row["variant_1_kind"])
        self.assertIsNone(row["trades"])  # 美股/港股 trade_count 恒 0 空转，不当笔数


class TestMacTicksColumns(unittest.TestCase):
    """MAC 0x122F 落地：fixture + 合成期货帧。"""

    @classmethod
    def setUpClass(cls):
        cls.cmd = MacTicksCmd(_FakeClient())
        cls.cmd.setParams(1, "600000", 0, 0, 50)
        cls.rows = cls.cmd.parseResponse((FIXTURES / "mac_122f_sh600000.bin").read_bytes())

    def test_columns_present(self):
        expected = {"asset_class", "bs_label", "direction", "bs_second", "time_bs",
                    "variant_1_kind", "trades", "avg_price", "position_change",
                    "unknow_1", "unknow_2", "unknow_bytes"}
        self.assertTrue(expected.issubset(self.rows[0].keys()))
        # 原始多义列不再输出（2026-11-20）
        self.assertNotIn("bs_flag", self.rows[0])
        self.assertNotIn("trade_count", self.rows[0])

    def test_residue_bytes(self):
        """帧内未解析字节按 offset:length=hex 片段输出（帧头 0-28 / 31-38）。"""
        residue = self.rows[0]["unknow_bytes"]
        self.assertIn("0:29=", residue)
        self.assertIn("31:8=", residue)
        self.assertTrue(all(r["unknow_bytes"] == residue for r in self.rows))

    def test_stock_row_decoded(self):
        r = self.rows[0]  # fixture 首笔 bs_flag=1 / trade_count=9
        self.assertEqual(r["asset_class"], "stock")
        self.assertEqual((r["bs_label"], r["direction"]), ("卖", -1))
        self.assertEqual(r["variant_1_kind"], "trades")
        self.assertEqual(r["trades"], 9)
        self.assertIsNone(r["avg_price"])
        self.assertIsNone(r["bs_second"])
        self.assertIsNone(r["unknow_1"])
        self.assertIsNone(r["unknow_2"])

    def test_after_hours_row(self):
        rows = [r for r in self.rows if r["bs_label"] == "盘后"]
        self.assertTrue(rows)
        self.assertIsNone(rows[0]["direction"])

    def test_futures_synthetic_frame(self):
        rec = struct.pack("<IfIiH", 14 * 3600 + 49 * 60, 94530.0, 2, 1, 20049)
        body = bytes(29) + struct.pack("<H", 1) + bytes(8) + rec
        cmd = ExTicksCmd(_FakeClient())
        cmd.setParams(30, "CUL8", 0)
        row = cmd.parseResponse(body)[0]
        self.assertEqual(row["asset_class"], "futures")
        self.assertEqual(row["bs_label"], "中性")
        self.assertEqual(row["bs_second"], 49)
        self.assertEqual(row["time_bs"], "14:49:49")
        self.assertEqual(row["position_change"], 1)


class TestMacExIndexTick(unittest.TestCase):
    """MAC EX 恒指逐笔：指数空间 {2}=聚合笔，trade_count 恒 0 不出数值列。"""

    @classmethod
    def setUpClass(cls):
        cls.cmd = ExTicksCmd(_FakeClient())
        cls.cmd.setParams(27, "HSI", 0, 0, 50)
        cls.rows = cls.cmd.parseResponse((FIXTURES / "mac_ex_122f_hkHSI.bin").read_bytes())

    def test_index_space(self):
        r = self.rows[0]
        self.assertEqual(r["asset_class"], "index")
        self.assertEqual(r["bs_label"], "聚合笔")
        self.assertIsNone(r["direction"])
        self.assertIsNone(r["variant_1_kind"])
        self.assertIsNone(r["avg_price"])
        self.assertIsNone(r["trades"])


class TestExHistoryTickNature(unittest.TestCase):
    """EX 历史分笔 0x0FC6：nature 拆成方向码 + 秒；港股 31/48 独立编码不拆。"""

    @staticmethod
    def _build_body(market, code, records):
        body = struct.pack("<B9s4sH", market, code.ljust(9, b"\x00"), b"\x00" * 4, len(records))
        for raw_time, price, volume, zengcang, nature in records:
            body += struct.pack("<HIIiH", raw_time, price, volume, zengcang, nature)
        return body

    def _parse(self, market, code, records):
        cmd = GetHistoryTransactionData(_FakeClient())
        cmd.date = 20261119
        return cmd.parseResponse(self._build_body(market, code, records))

    def test_futures_nature_split(self):
        rows = self._parse(30, b"CUL8", [(570, 94530, 2, 2, 10005), (571, 94540, 3, -3, 20058)])
        self.assertEqual((rows[0]["nature_mark"], rows[0]["nature_value"]), (1, 5))
        self.assertEqual(rows[0]["direction"], -1)          # 1=卖
        self.assertEqual(rows[0]["position_label"], "双开")
        self.assertEqual((rows[1]["nature_mark"], rows[1]["nature_value"]), (2, 58))
        self.assertEqual(rows[1]["direction"], 0)           # 2=中性
        self.assertEqual(rows[1]["position_label"], "双平")

    def test_hk_style_not_split(self):
        rows = self._parse(31, b"01398", [(570, 7730, 1000, 0, 256)])
        self.assertIsNone(rows[0]["nature_mark"])
        self.assertIsNone(rows[0]["nature_value"])
        self.assertEqual(rows[0]["direction"], -1)
        self.assertEqual(rows[0]["position_label"], "S")


class TestIndexAmountDecode(unittest.TestCase):
    """指数逐笔 vol=成交额/100（百元）→ amount=vol×100 元（2026-11-27 实证）。

    铁证：20 组跨日期 Σtick.vol×100/日线amount(元)=0.9999984~0.9999999（整数舍入级）；
    std 与 MAC 同源同口径。个股/基金 vol 是手数，×100 是股数非金额 → 不写 amount。
    """

    def test_index_amount_is_vol_times_100(self):
        row = decode_tick_fields(2, 3885248, "index", variant_3=220725.0)
        self.assertEqual(row["amount"], 22072500.0)  # 220725 百元 ×100 = 22,072,500 元
        self.assertIsNone(row["trades"])
        self.assertEqual(row["variant_1_kind"], "avg_price")

    def test_index_amount_zero_and_fraction(self):
        self.assertEqual(decode_tick_fields(2, 1, "index", variant_3=500)["amount"], 50000.0)
        self.assertEqual(decode_tick_fields(2, 1, "index", variant_3=0)["amount"], 0.0)

    def test_stock_fund_bond_no_amount(self):
        # vol 是手数，×100 得股数不是金额——不写 amount（避免误当成交额）
        for cls in ("stock", "fund", "bond"):
            row = decode_tick_fields(0, 13, cls, variant_3=327.0)
            self.assertIsNone(row["amount"], cls)

    def test_ex_index_no_amount(self):
        # EX 指数（恒指等）逐笔口径未实测，不套用 A 股结论
        row = decode_tick_fields(2, 0, "index", ex_channel=True, variant_3=220725.0)
        self.assertIsNone(row["amount"])

    def test_vol_omitted_compatible(self):
        # 不传 vol 时 amount=None（旧调用兼容）
        self.assertIsNone(decode_tick_fields(2, 3885248, "index")["amount"])

    def test_std_build_row_index_amount(self):
        """std 历史/实时逐笔经 build_std_tick_row 也写 amount（与 MAC 同口径）。

        指数 vol 置 None（无成交量语义）、amount=vol_raw×100；个股 vol 保留手数、
        amount=None（2026-11-27 方案 A 特化）。
        """
        from tdxpy.tick_fields import build_std_tick_row
        row = build_std_tick_row(9, 30, 3836.2, 220725.0, "index", 2)
        self.assertIsNone(row["vol"])
        self.assertEqual(row["amount"], 22072500.0)
        stock = build_std_tick_row(9, 30, 11.57, 327.0, "stock", 0)
        self.assertEqual(stock["vol"], 327.0)
        self.assertIsNone(stock["amount"])

    def test_mac_parser_index_vol_is_none(self):
        """MAC 0x122F parser：指数行 vol=None、amount=原始量×100；个股 vol=手数。"""
        rec = struct.pack("<IfIiH", 9 * 3600 + 30 * 60, 3836.2, 220725, 3885248, 2)
        body = bytes(29) + struct.pack("<H", 1) + bytes(8) + rec
        cmd = MacTicksCmd(_FakeClient())
        cmd.setParams(1, "000001", 0, 0, 1)  # sh.000001 = 上证指数
        idx = cmd.parseResponse(body)[0]
        self.assertIsNone(idx["vol"])
        self.assertEqual(idx["amount"], 22072500.0)

        cmd2 = MacTicksCmd(_FakeClient())
        cmd2.setParams(1, "600000", 0, 0, 1)  # sh.600000 = 浦发银行
        rec2 = struct.pack("<IfIiH", 9 * 3600 + 30 * 60, 11.57, 327, 13, 0)
        body2 = bytes(29) + struct.pack("<H", 1) + bytes(8) + rec2
        stk = cmd2.parseResponse(body2)[0]
        self.assertEqual(stk["vol"], 327.0)
        self.assertIsNone(stk["amount"])


class TestEmptyFrameColumns(unittest.TestCase):
    """无数据日返回同列结构空表（含解码列），下游按列访问不 KeyError。"""

    _COLS = [
        "time", "price", "vol", "hour", "minute", "second",
        "asset_class", "bs_label", "direction", "bs_second", "time_bs",
        "variant_1_kind", "trades", "avg_price", "position_change", "amount",
        "unknow_1", "unknow_2", "unknow_bytes",
    ]

    def _client(self):
        from unittest import mock

        from tdxpy.client import TdxClient

        c = object.__new__(TdxClient)
        c._mac_call = mock.MagicMock(return_value=[])
        c._mac_ex_call = mock.MagicMock(return_value=[])
        return c

    def test_mac_ticks_empty(self):
        df = self._client().mac_ticks("sh.600000", date="1990-01-01")
        self.assertEqual(list(df.columns), self._COLS)

    def test_mac_ex_ticks_empty(self):
        df = self._client().mac_ex_ticks("us.AAPL", date="1990-01-01")
        self.assertEqual(list(df.columns), self._COLS)






class TestBuildStdTickRow(unittest.TestCase):
    """std 两个分笔 parser 共用的行组装：笔数只在实时通道、按品种分派。"""

    def test_realtime_stock(self):
        from tdxpy.tick_fields import build_std_tick_row

        row = build_std_tick_row(9, 30, 10.87, 200, "stock", 0, num=5)
        self.assertEqual(row["time"], "09:30")
        self.assertEqual(row["price"], 10.87)
        self.assertEqual(row["bs_label"], "买")
        self.assertEqual((row["variant_1_kind"], row["trades"]), ("trades", 5))

    def test_realtime_bond(self):
        from tdxpy.tick_fields import build_std_tick_row

        row = build_std_tick_row(10, 0, 121.5, 30, "bond", 1, num=2)
        self.assertEqual((row["variant_1_kind"], row["trades"]), ("trades", 2))
        self.assertEqual(row["direction"], -1)

    def test_realtime_preferred_keeps_unknow(self):
        from tdxpy.tick_fields import build_std_tick_row

        row = build_std_tick_row(10, 0, 1.02, 10, "preferred", 0, num=3)
        self.assertIsNone(row["variant_1_kind"])
        self.assertEqual(row["unknow_1"], 0)
        # 优先股未解码：num 语义未知 → 落 unknow_2，不静默丢弃
        self.assertIsNone(row["trades"])
        self.assertEqual(row["unknow_2"], 3)

    def test_realtime_index_avg_price(self):
        """指数实时 num = 均价×1000（不是笔数）。"""
        from tdxpy.tick_fields import build_std_tick_row

        row = build_std_tick_row(10, 30, 3531.99, 519188, "index", 2, num=3421471)
        self.assertEqual(row["variant_1_kind"], "avg_price")
        self.assertAlmostEqual(row["avg_price"], 3421.471, places=3)
        self.assertIsNone(row["trades"])

    def test_realtime_fund_avg_price(self):
        """ETF 实时 num = 均价×1000（盘后段同样是均价，不套 MAC 的 5/8 转笔数规则）。"""
        from tdxpy.tick_fields import build_std_tick_row

        row = build_std_tick_row(10, 30, 4.018, 551, "fund", 0, num=4031)
        self.assertEqual(row["variant_1_kind"], "avg_price")
        self.assertAlmostEqual(row["avg_price"], 4.031, places=3)

    def test_realtime_fund_after_hours_still_avg(self):
        from tdxpy.tick_fields import build_std_tick_row

        row = build_std_tick_row(15, 29, 4.018, 100, "fund", 5, num=4031)
        self.assertEqual(row["variant_1_kind"], "avg_price")

    def test_history_without_num(self):
        from tdxpy.tick_fields import build_std_tick_row

        row = build_std_tick_row(14, 59, 10.5, 100, "stock", 2)
        self.assertIsNone(row["variant_1_kind"])
        self.assertIsNone(row["trades"])
        self.assertEqual(row["bs_label"], "中性")
