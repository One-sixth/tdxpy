# -*- coding: utf-8 -*-
"""EX 指数 vol 语义错位改造有牙测试（2026-11-27）：HK_INDEX(27) 按 market 特化。

- 27 逐笔/分时/分钟K线：vol/volume/trade=None + amount 元（×1000 或 field5×1e6）
- 非27（31港股/62 CSI/12 GLOBAL/期货）：vol 真量，禁止误清
- 新增 amount 列（EX std 通道）末尾追加

离线合成帧，改造前红、改造后绿。
"""
import struct
import unittest

from tdxpy.parser.ext.ex_get_history_minute_time_data import (
    GetHistoryMinuteTimeData as ExHistoryMinute,
)
from tdxpy.parser.ext.ex_get_history_transaction_data import (
    GetHistoryTransactionData as ExHistoryTicks,
)
from tdxpy.parser.ext.ex_get_instrument_bars import GetInstrumentBars
from tdxpy.parser.ext.ex_get_minute_time_data import GetMinuteTimeData as ExMinute
from tdxpy.parser.ext.ex_get_transaction_data import GetTransactionData as ExTicks
from tdxpy.parser.mac.ex_bars import ExBarsCmd, ExMinuteCmd, ExTicksCmd


class _FakeClient:
    pass


def _mac_header(market, code, category, count, extra=()):
    h = bytearray(33)
    struct.pack_into("<H", h, 0, market)
    h[2:2 + len(code.encode("gbk"))] = code.encode("gbk")
    struct.pack_into("<H", h, 24, category)
    h[26] = 1
    struct.pack_into("<H", h, 27, count)
    struct.pack_into("<I", h, 29, 0)
    return bytes(h) + bytes(extra)


class TestMacExBarsVolCleared(unittest.TestCase):
    """#1 MAC EX K线：market=27 全周期 vol=None、amount=field5×1e6；非27 保留。"""

    def _parse(self, market, code, category, field5, vol):
        cmd = ExBarsCmd(_FakeClient())
        cmd.setParams(market, code, category, 0, 1)
        body = bytearray(_mac_header(market, code, category, 1))
        body += struct.pack("<II7f", 20261127, 14 * 3600 + 55 * 60,
                            22000.0, 22500.0, 21800.0, 22354.0, field5, vol, 0.0)
        return cmd.parseResponse(bytes(body))[0]

    def test_hk27_day_vol_none_amount_field5_x1e6(self):
        row = self._parse(27, "HSI", 4, 257140.484375, 25714.0)
        self.assertEqual(row["asset_class"], "index")
        self.assertIsNone(row["vol"], "HK27 指数 K线 vol 是金额，必须清空")
        self.assertAlmostEqual(row["amount"], 257140.484375 * 1e6, delta=20000)  # f32 量级 2.5e11 ulp~1.6e4

    def test_hk27_minute_vol_none(self):
        row = self._parse(27, "HSI", 0, 13441.3, 1344.0)
        self.assertIsNone(row["vol"])
        self.assertAlmostEqual(row["amount"], 13441.3 * 1e6, delta=1000)  # f32 精度

    def test_hk31_stock_vol_preserved(self):
        row = self._parse(31, "01398", 4, 2395100672.0, 311036366.0)
        self.assertNotEqual(row["asset_class"], "index")
        self.assertAlmostEqual(row["vol"], 311036366.0, delta=100)  # f32 精度

    def test_csi62_index_vol_preserved(self):
        # CSI62 field5 真实协议值=614337.4375（百万元）→ amount=×1e6 元；vol 真量保留（f32 精度）。
        row = self._parse(62, "000300", 4, 614337.4375, 256763808.0)
        self.assertAlmostEqual(row["vol"], 256763808.0, delta=100)
        self.assertAlmostEqual(row["amount"], 614337.4375 * 1e6, delta=5e7)


class TestMacExMinuteVolCleared(unittest.TestCase):
    """#2 MAC EX 分时：market=27 vol=None + amount=vol×1000。"""

    def _parse(self, market, code, vol):
        cmd = ExMinuteCmd(_FakeClient())
        cmd.setParams(market, code, 0)
        h = bytearray(_mac_header(market, code, 10395, 0, extra=(0, 0)))
        # count@33
        struct.pack_into("<H", h, 33, 1)
        rec = struct.pack("<HffIf", 14 * 60 + 55, 22354.0, 22350.0, int(vol), 0.0)
        return cmd.parseResponse(bytes(h) + rec)[0]

    def test_hk27_vol_none_amount_vol_x1000(self):
        row = self._parse(27, "HSI", 4486694)
        self.assertIsNone(row["vol"])
        self.assertAlmostEqual(row["amount"], 4486694000.0, delta=100)  # u32→f32 精度

    def test_hk31_stock_vol_preserved(self):
        row = self._parse(31, "01398", 35593034)
        self.assertEqual(row["vol"], 35593034.0)
        self.assertIsNone(row["amount"])


class TestMacExTicksVolCleared(unittest.TestCase):
    """#3 MAC EX 逐笔：market=27 vol=None + amount=volume×1000。"""

    def _parse(self, market, code, volume):
        cmd = ExTicksCmd(_FakeClient())
        cmd.setParams(market, code, 0, 0, 1)
        # 0x122F：29B 头 + 2B count + 8B + 18B 记录（同 mac_ticks 测试）
        body = bytearray(31)
        struct.pack_into("<H", body, 29, 1)
        body += bytes(8)
        body += struct.pack("<IfIiH", 15 * 3600, 22354.0, int(volume), 0, 0)
        return cmd.parseResponse(bytes(body))[0]

    def test_hk27_vol_none_amount_vol_x1000(self):
        row = self._parse(27, "HSI", 257140494)
        self.assertIsNone(row["vol"])
        self.assertAlmostEqual(row["amount"], 257140494000.0, delta=1000)  # f32 精度

    def test_hk31_stock_vol_preserved(self):
        row = self._parse(31, "01398", 30319)
        self.assertEqual(row["vol"], 30319.0)
        self.assertIsNone(row["amount"])


class TestExStdBarsVolCleared(unittest.TestCase):
    """#4 EX std 0x23FF：market=27 trade=None + amount=field5_f32×1e6。"""

    def _parse(self, market, field5_raw, trade):
        cmd = GetInstrumentBars(_FakeClient())
        cmd.setParams(4, market, "HSI", 0, 1)
        # 18B 头 + 2B count + 4B datetime(day) + 28B 记录
        body = bytearray(20)
        struct.pack_into("<H", body, 18, 1)
        body += struct.pack("<I", 20261127)
        body += struct.pack("<ffffIIf", 22000.0, 22500.0, 21800.0, 22354.0,
                            field5_raw, trade, 0.0)
        return cmd.parseResponse(bytes(body))[0]

    def test_hk27_trade_none_amount_field5_x1e6(self):
        # field5 按 u32 存的是 f32 位型：257140.484375 → f32 bits
        field5_bits = struct.unpack("<I", struct.pack("<f", 257140.484375))[0]
        row = self._parse(27, field5_bits, 25714)
        self.assertIsNone(row["vol"], "HK27 0x23FF trade 是金额，必须清空")
        self.assertAlmostEqual(row["amount"], 257140.484375 * 1e6, delta=20000)  # f32 精度

    def test_hk31_stock_trade_preserved(self):
        field5_bits = struct.unpack("<I", struct.pack("<f", 2395100672.0))[0]
        row = self._parse(31, field5_bits, 311036366)
        self.assertEqual(row["vol"], 311036366)


# --- #5-#8 EX std 通道：分时/历史分时/当日逐笔/历史逐笔 market=27 特化 ---

class TestExStdMinuteVolCleared(unittest.TestCase):
    """#5/#6 EX std 分时：market=27 volume=None + 末尾 amount=volume×1000。"""

    def _minute_body(self, market, volume, code=b"HSI  \x00"):
        body = bytearray(struct.pack("<B9sH", market, code[:9].ljust(9, b"\x00"), 1))
        body += struct.pack("<HffII", 14 * 60 + 55, 22354.0, 22350.0, volume, 0)
        return bytes(body)

    def _history_body(self, market, volume, code=b"HSI  \x00"):
        body = bytearray(struct.pack("<B9s8sH", market, code[:9].ljust(9, b"\x00"), b"\x00" * 8, 1))
        body += struct.pack("<HffII", 14 * 60 + 55, 22354.0, 22350.0, volume, 0)
        return bytes(body)

    def test_hk27_minute_volume_none_amount_x1000(self):
        row = ExMinute(_FakeClient()).parseResponse(self._minute_body(27, 4486694))[0]
        self.assertIsNone(row["vol"])
        self.assertAlmostEqual(row["amount"], 4486694000.0, delta=1000)

    def test_hk27_history_volume_none_amount_x1000(self):
        p = ExHistoryMinute(_FakeClient())
        p.setParams(27, "HSI", 20261127)
        row = p.parseResponse(self._history_body(27, 253091722))[0]
        self.assertIsNone(row["vol"])
        self.assertAlmostEqual(row["amount"], 253091722000.0, delta=1000)

    def test_hk31_minute_volume_preserved(self):
        row = ExMinute(_FakeClient()).parseResponse(
            self._minute_body(31, 35593034, code=b"01398\x00\x00\x00\x00"))[0]
        self.assertEqual(row["vol"], 35593034)
        self.assertIsNone(row["amount"])


class TestExStdTicksVolCleared(unittest.TestCase):
    """#7/#8 EX std 逐笔：market=27 volume=None + 末尾 amount=volume×1000。"""

    def _tick_body(self, market, volume, code=b"HSI  \x00"):
        body = bytearray(struct.pack("<B9s4sH", market, code[:9].ljust(9, b"\x00"), b"\x00" * 4, 1))
        body += struct.pack("<HIIiH", 900, 22354000, volume, 0, 0)  # raw_time=分钟数(15:00=900)，price=定点整数
        return bytes(body)

    def test_hk27_tick_volume_none_amount_x1000(self):
        row = ExTicks(_FakeClient()).parseResponse(self._tick_body(27, 257140494))[0]
        self.assertIsNone(row["vol"])
        self.assertAlmostEqual(row["amount"], 257140494000.0, delta=1000)

    def test_hk27_history_tick_volume_none_amount_x1000(self):
        p = ExHistoryTicks(_FakeClient())
        p.setParams(27, "HSI", 20261127, 0, 1)
        row = p.parseResponse(self._tick_body(27, 253091722))[0]
        self.assertIsNone(row["vol"])
        self.assertAlmostEqual(row["amount"], 253091722000.0, delta=1000)

    def test_hk31_tick_volume_preserved(self):
        row = ExTicks(_FakeClient()).parseResponse(
            self._tick_body(31, 30319, code=b"01398\x00\x00\x00\x00"))[0]
        self.assertEqual(row["vol"], 30319)
        self.assertIsNone(row["amount"])


if __name__ == "__main__":
    unittest.main()
