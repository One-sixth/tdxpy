# -*- coding: utf-8 -*-
"""字段命名统一「有牙」契约测试（2026-12-03）。

每组改名锁定三件事：**新列名存在 + 旧列名不存在 + 数值不变**。
代码未改时本文件全红（新名不存在 / 旧名仍在）——这正是「有牙」的证明：
如果测试写成了自证或零断言，改与不改都会绿，那就咬不住改名目标。

覆盖：A EX K线 trade→vol（含 102 CNI 开真量）｜B volume→vol（EX 分时/逐笔 + EX_TICK_COLS）
｜C 输出 trade_count→trades（quote_list）｜D 盘口 price/volume→bid_price/ask_price/bid_vol/ask_vol。

全部离线合成帧 / 存档 fixture，无网络依赖。
"""
import struct
import unittest
from pathlib import Path

FIXTURES = Path(__file__).parent / "fixtures"


class _FakeClient:
    pass


# ---------------------------------------------------------------- A 组
class TestAKlineTradeToVol(unittest.TestCase):
    """EX 0x23FF K 线输出列 trade→vol；102 CNI 第 6 字段开真成交量。"""

    def _parse_archive(self, market):
        from tdxpy.parser.ext.ex_get_instrument_bars import GetInstrumentBars

        cmd = GetInstrumentBars(_FakeClient())
        cmd.setParams(4, market, "01398", 0, 2)
        return cmd.parseResponse((FIXTURES / "ex_bars_023ff_hk01398.bin").read_bytes())[0]

    def test_hk31_vol_present_trade_gone_value_kept(self):
        r = self._parse_archive(31)
        self.assertIn("vol", r, "权益类 EX K 线必须有 vol 列")
        self.assertNotIn("trade", r, "旧 trade 列必须消失")
        self.assertEqual(r["vol"], 2478716, "成交量数值不得改变")

    def test_hk27_vol_none_not_trade(self):
        r = self._parse_archive(27)
        self.assertIn("vol", r)
        self.assertNotIn("trade", r)
        self.assertIsNone(r["vol"], "HK27 金额型指数 vol 保持 None（不可写 0）")

    def test_cni102_opens_real_vol(self):
        """102 CNI 第 6 字段=真成交量（万手），此前被当垃圾丢弃。"""
        from tdxpy.parser.ext.ex_get_instrument_bars import GetInstrumentBars

        cmd = GetInstrumentBars(_FakeClient())
        cmd.setParams(4, 102, "980022", 0, 1)
        body = bytearray(20)
        struct.pack_into("<H", body, 18, 1)
        body += struct.pack("<I", 20261127)
        # <fffffIf: open/high/low/close/amount_f32/slot6(u32)/price
        body += struct.pack("<fffffIf", 22000.0, 22500.0, 21800.0, 22354.0, 402302.9375, 773, 0.0)
        r = cmd.parseResponse(bytes(body))[0]
        self.assertIn("vol", r)
        self.assertNotIn("trade", r)
        self.assertEqual(r["vol"], 773, "102 CNI 第 6 字段必须落成真成交量")

    def test_csi62_vol_stays_none(self):
        """仅 102 开 vol；62/27/68/69/70 未验证维持 None。"""
        from tdxpy.parser.ext.ex_get_instrument_bars import GetInstrumentBars

        cmd = GetInstrumentBars(_FakeClient())
        cmd.setParams(4, 62, "000300", 0, 1)
        body = bytearray(20)
        struct.pack_into("<H", body, 18, 1)
        body += struct.pack("<I", 20261127)
        body += struct.pack("<fffffIf", 22000.0, 22500.0, 21800.0, 22354.0, 614337.4375, 25676, 0.0)
        r = cmd.parseResponse(bytes(body))[0]
        self.assertIn("vol", r)
        self.assertNotIn("trade", r)
        self.assertIsNone(r["vol"], "62 CSI 未验证，vol 必须保持 None")


# ---------------------------------------------------------------- B 组
class TestBVolumeToVol(unittest.TestCase):
    """EX 分时/逐笔输出列 volume→vol；EX_TICK_COLS 同步。"""

    def _minute(self, market, code, volume):
        from tdxpy.parser.ext.ex_get_minute_time_data import GetMinuteTimeData

        body = bytearray(struct.pack("<B9sH", market, code[:9].ljust(9, b"\x00"), 1))
        body += struct.pack("<HffII", 14 * 60 + 55, 22354.0, 22350.0, volume, 0)
        return GetMinuteTimeData(_FakeClient()).parseResponse(bytes(body))[0]

    def _tick(self, market, code, volume):
        from tdxpy.parser.ext.ex_get_transaction_data import GetTransactionData

        body = bytearray(struct.pack("<B9s4sH", market, code[:9].ljust(9, b"\x00"), b"\x00" * 4, 1))
        body += struct.pack("<HIIiH", 900, 22354000, volume, 0, 0)
        return GetTransactionData(_FakeClient()).parseResponse(bytes(body))[0]

    def test_minute_vol_present_volume_gone(self):
        r = self._minute(31, b"01398\x00\x00\x00\x00", 35593034)
        self.assertIn("vol", r)
        self.assertNotIn("volume", r)
        self.assertEqual(r["vol"], 35593034)

    def test_tick_vol_present_volume_gone(self):
        r = self._tick(31, b"01398\x00\x00\x00\x00", 30319)
        self.assertIn("vol", r)
        self.assertNotIn("volume", r)
        self.assertEqual(r["vol"], 30319)

    def test_ex_tick_cols_uses_vol(self):
        from tdxpy.client import EX_TICK_COLS

        self.assertIn("vol", EX_TICK_COLS)
        self.assertNotIn("volume", EX_TICK_COLS)


# ---------------------------------------------------------------- C 组
class TestCTradeCountToTrades(unittest.TestCase):
    """EX 行情列表输出列 trade_count→trades（笔数）。"""

    def test_quote_list_trades_present(self):
        from tdxpy.parser.ext.ex_get_instrument_quote_list import GetInstrumentQuoteList

        parser = GetInstrumentQuoteList(_FakeClient())
        parser.setParams(28, 3, 0, 5)
        rows = parser.parseResponse((FIXTURES / "ex_quote_list_28_c5.bin").read_bytes())
        self.assertGreater(len(rows), 0)
        self.assertIn("trades", rows[0], "输出列必须是 trades")
        self.assertNotIn("trade_count", rows[0], "旧 trade_count 列必须消失")
        self.assertIsNotNone(rows[0]["trades"], "笔数数值不得丢失")


# ---------------------------------------------------------------- D 组
def _encode_varint(value):
    if value < 0:
        raise ValueError("fixture 编码仅支持非负数")
    out = bytearray()
    out.append(value & 0x3F)
    rest = value >> 6
    if rest:
        out[0] |= 0x80
    while rest:
        byte = rest & 0x7F
        rest >>= 7
        if rest:
            byte |= 0x80
        out.append(byte)
    return bytes(out)


def _build_record(market, code, price_raw, time_raw, *, n_levels=5):
    body = bytearray()
    body += struct.pack("<B6sH", market, code.encode(), 1)
    body += _encode_varint(price_raw)
    body += b"\x00" * 4
    body += struct.pack("<I", time_raw)
    body.append(0x00)
    body.append(0x05)  # total_hand=5
    body.append(0x03)  # cur_hand=3
    body += struct.pack("<I", 0)
    for _ in range(4):
        body.append(0x00)
    for _ in range(n_levels):
        body += bytes([0x00, 0x02, 0x01, 0x01])  # bd=0 sd=2 bv=1 sv=1
    return bytes(body)


def _xor93(data):
    return bytes(b ^ 0x93 for b in data)


class TestDPanelRename(unittest.TestCase):
    """0x0547 盘口嵌套 price/volume→bid_price/bid_vol/ask_price/ask_vol。"""

    def test_levels_keys_renamed(self):
        from tdxpy.parser.std.refresh_stream import decode_refresh_body

        rec = _build_record(1, "600000", 1016, 141733)
        body = _xor93(struct.pack("<H", 1) + rec)
        rows = decode_refresh_body(body, [(1, "600000", 0)])
        r = rows[0]
        buy, sell = r["buy_levels"][0], r["sell_levels"][0]
        self.assertIn("bid_price", buy)
        self.assertIn("bid_vol", buy)
        self.assertNotIn("price", buy)
        self.assertNotIn("volume", buy)
        self.assertIn("ask_price", sell)
        self.assertIn("ask_vol", sell)
        self.assertNotIn("price", sell)
        self.assertNotIn("volume", sell)
        # 数值不变：bd=0 → 10.16；bv=1；sd=2 → 10.18；sv=1
        self.assertEqual(buy["bid_price"], 10.16)
        self.assertEqual(buy["bid_vol"], 1)
        self.assertEqual(sell["ask_price"], 10.18)
        self.assertEqual(sell["ask_vol"], 1)


# ---------------------------------------------------------------- E 组（variant_1/2 中立化核心）
class TestEVariantNeutralization(unittest.TestCase):
    """协议原始多义槽位改中立名：variant_1(原 trade_count)/variant_2(原 bs_flag)。

    中立化只动参数名，不改解码语义——用基金盘后段（variant_2∈{5,8} 走 trades）这条
    最容易在替换中改错的分支咬住行为，防止"半误报式"错改（把方向判断写成 variant_1）。
    """

    def test_signature_neutralized(self):
        import inspect
        from tdxpy.tick_fields import decode_tick_fields

        params = list(inspect.signature(decode_tick_fields).parameters)
        self.assertEqual(params[0], "variant_2", "方向槽位应中立化为 variant_2")
        self.assertEqual(params[1], "variant_1", "计数字段槽位应中立化为 variant_1")
        self.assertNotIn("bs_flag", params)
        self.assertNotIn("trade_count", params)

    def test_fund_after_hours_uses_variant_2(self):
        """variant_2=5（盘后段）时 variant_1 必须解为成交笔数，不是均价。"""
        from tdxpy.tick_fields import decode_tick_fields

        row = decode_tick_fields(5, 67, "fund", hour=15, minute=5)
        self.assertEqual(row["variant_1_kind"], "trades")
        self.assertEqual(row["trades"], 67)

    def test_fund_auction_uses_variant_2(self):
        from tdxpy.tick_fields import decode_tick_fields

        row = decode_tick_fields(8, 3, "fund", hour=9, minute=25)
        self.assertEqual(row["variant_1_kind"], "trades")
        self.assertEqual(row["trades"], 3)

    def test_index_avg_price_unchanged(self):
        """指数仍解均价×1000，输出列 trades 不变。"""
        from tdxpy.tick_fields import decode_tick_fields

        row = decode_tick_fields(2, 3519518, "index", hour=14, minute=7)
        self.assertEqual(row["variant_1_kind"], "avg_price")
        self.assertAlmostEqual(row["avg_price"], 3519.518, places=3)
        self.assertIsNone(row["trades"])

    def test_quote_list_raw_var_neutralized(self):
        """EX 行情列表原始计数字段也已中立化为 variant_1（C 组连带）。"""
        import inspect
        from tdxpy.parser.ext.ex_get_instrument_quote_list import GetInstrumentQuoteList

        src = inspect.getsource(GetInstrumentQuoteList.extract_futures)
        self.assertIn("variant_1", src)
        self.assertNotIn("trade_count,", src, "解包处原始变量不应再叫 trade_count")


# ---------------------------------------------------------------- E2 组：trade_count_kind→variant_1_kind
class TestKindColumnNeutralized(unittest.TestCase):
    """对外语义分型列 trade_count_kind→variant_1_kind（值不变，旧名消失）。"""

    def test_kind_column_renamed_value_kept(self):
        from tdxpy.tick_fields import decode_tick_fields

        row = decode_tick_fields(1, 7, "stock", hour=9, minute=30)
        self.assertIn("variant_1_kind", row, "新分型列 variant_1_kind 必须存在")
        self.assertNotIn("trade_count_kind", row, "旧 trade_count_kind 必须消失")
        self.assertEqual(row["variant_1_kind"], "trades", "分型值不得改变")
        self.assertEqual(row["trades"], 7, "解码数值不得改变")

    def test_kind_column_all_branches(self):
        from tdxpy.tick_fields import decode_tick_fields

        cases = [(1, 7, "stock", "trades"), (2, 3519518, "index", "avg_price"),
                 (10022, -101, "futures", "position_change")]
        for v2, v1, cls, want in cases:
            with self.subTest(asset=cls):
                row = decode_tick_fields(v2, v1, cls, ex_channel=(cls == "futures"))
                self.assertIn("variant_1_kind", row)
                self.assertNotIn("trade_count_kind", row)
                self.assertEqual(row["variant_1_kind"], want)

    def test_facade_cols_renamed(self):
        from tdxpy.client import _MAC_TICK_COLS, STD_TICK_COLS

        for cols in (STD_TICK_COLS, _MAC_TICK_COLS):
            self.assertIn("variant_1_kind", cols)
            self.assertNotIn("trade_count_kind", cols)
            # 同组语义列仍在
            self.assertIn("trades", cols)
            self.assertIn("avg_price", cols)


# ---------------------------------------------------------------- V3~V7 原始载荷变量中立化
class TestRawPayloadVariants(unittest.TestCase):
    """variant_3~7：协议原始载荷变量名中立化，输出列与数值不变。

    用 inspect.getsource 锁定原始解包/参数变量名（改回旧名必红），
    并用离线 fixture 锁定对外输出列名与数值（防中立化误伤输出契约）。
    """

    def test_v3_decode_param_neutralized(self):
        import inspect
        from tdxpy.tick_fields import decode_tick_fields

        params = list(inspect.signature(decode_tick_fields).parameters)
        self.assertIn("variant_3", params, "逐笔量原始载荷应中立化为 variant_3")
        self.assertNotIn("vol", params, "参数名不应再叫 vol（输出列仍叫 vol）")

    def test_v3_index_amount_unchanged(self):
        """var_3 装在指数逐笔时是额/100，解码后 amount 数值不变、输出列 vol=None。"""
        from tdxpy.tick_fields import decode_tick_fields

        row = decode_tick_fields(2, 3885248, "index", variant_3=220725.0)
        self.assertEqual(row["amount"], 22072500.0)
        self.assertIn("variant_1_kind", row)
        self.assertNotIn("vol", row)  # decode 层不输出 vol（列在 parser 层加）

    def test_v4_v5_mac_bars_raw_vars_neutralized(self):
        import inspect
        from tdxpy.parser.mac.mac_bars import MacBarsCmd

        src = inspect.getsource(MacBarsCmd.parseResponse)
        self.assertIn("variant_4", src, "K线第5字段原始变量应中立化")
        self.assertIn("variant_5", src, "K线第7字段原始变量应中立化")
        self.assertNotIn("field5,", src)
        self.assertNotIn(", field7", src)

    def test_v4_5_mac_bars_output_columns_unchanged(self):
        """field5/field7 中立化后，MAC K线对外 amount/position/float_shares 等不变。"""
        import struct
        from tdxpy.parser.mac.mac_bars import MacBarsCmd

        class _Fake:
            pass

        cmd = MacBarsCmd(_Fake())
        cmd.setParams(1, "600000", 4, 0, 1)
        # 33B 头 + 36B 记录（<II7f）：ymd/time + o/h/l/c + field5 + vol + field7
        h = bytearray(33)
        struct.pack_into("<H", h, 24, 4)
        struct.pack_into("<H", h, 27, 1)
        rec = struct.pack("<II7f", 20261119, 55000, 10.0, 10.5, 9.8, 10.2,
                          12345678000.0, 5000, 3330583.75)
        rows = cmd.parseResponse(bytes(h) + rec)
        self.assertEqual(len(rows), 1)
        r = rows[0]
        self.assertIn("amount", r)
        self.assertIn("vol", r)
        self.assertIn("float_shares", r)
        self.assertAlmostEqual(r["float_shares"], 3330583.75, places=2)  # field7→variant_5 值不变
        self.assertGreater(r["amount"], 0)

    def test_v3_ex_ticks_raw_vars_neutralized(self):
        """EX 当日/历史逐笔的量载荷（HK27 装额/1000）也应中立化为 variant_3。"""
        import inspect
        from tdxpy.parser.ext.ex_get_transaction_data import GetTransactionData
        from tdxpy.parser.ext.ex_get_history_transaction_data import GetHistoryTransactionData

        for cls in (GetTransactionData, GetHistoryTransactionData):
            with self.subTest(cls=cls.__name__):
                src = inspect.getsource(cls.parseResponse)
                self.assertIn("price, variant_3, variant_1", src)
                self.assertNotIn('("variant_3",', src)  # 输出列仍是 "vol"

    def test_v6_quote_raw_vars_neutralized(self):
        import inspect
        from tdxpy.parser.std.get_security_quotes import GetSecurityQuotesCmd

        src = inspect.getsource(GetSecurityQuotesCmd.parseResponse)
        self.assertIn("variant_6_bid", src, "盘口买一量原始解包变量应中立化")
        self.assertIn("variant_6_ask", src, "盘口卖一量原始解包变量应中立化")
        self.assertNotIn("bid_vol1, pos", src)

    def test_v7_unusual_raw_var_neutralized(self):
        import inspect
        from tdxpy.parser.mac.mac_ext import MacUnusualCmd

        src = inspect.getsource(MacUnusualCmd.parseResponse)
        self.assertIn("variant_7", src, "0x1237 触发量原始变量应中立化")
        self.assertNotIn("unmatched_vol, _pad3", src)


if __name__ == "__main__":
    unittest.main()
