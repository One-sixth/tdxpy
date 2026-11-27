# -*- coding: utf-8 -*-
"""vol 语义改造的守门测试（2026-11-27）：防止「错误语义不传递」改造推广时误伤安全接口。

守门对象（均确认安全、vol 是真成交量，禁止被方案 A 清空）：
- 快照/报价：0x122A（MAC 快照）、指数 vol=真量 + 独立正确 amount
- 周/月 K线（category 5/6）：指数 vol=真量
- 指数段判定权威口径：SH 00/88/99、SZ 39、BJ 89 全段（含 881/39x/89x，修复漏判）
"""
import struct
import unittest
from pathlib import Path

from tdxpy.parser.mac.mac_ext import MacSymbolInfoCmd
from tdxpy.parser.std.get_history_minute_time_data import GetHistoryMinuteTimeData
from tdxpy.parser.std.get_index_bars import GetIndexBarsCmd
from tdxpy.parser.std.get_minute_time_data import GetMinuteTimeData

FIXTURES = Path(__file__).parent / "fixtures"


class _FakeClient:
    pass


class TestSnapshotVolNotCleared(unittest.TestCase):
    """0x122A MAC 快照：vol/amount 两字段各自正确，禁止被方案 A 清空。"""

    def test_snapshot_vol_and_amount_present(self):
        body = (FIXTURES / "mac_ext_snapshot.bin").read_bytes()
        cmd = MacSymbolInfoCmd(_FakeClient())
        cmd.setParams(1, "000001")
        rows = cmd.parseResponse(body)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        # 快照 vol 是真量（fixture 实测 vol=1,245,096、amount=1,429,559,808）
        self.assertIsNotNone(row["vol"])
        self.assertIsNotNone(row["amount"])
        self.assertGreater(row["vol"], 0)


class TestWeekMonthVolNotCleared(unittest.TestCase):
    """指数周/月 K线（category 5/6）vol 真量，禁止被分钟方案 A 误清。"""

    def _parse(self, category):
        cmd = GetIndexBarsCmd(_FakeClient())
        cmd.setParams(category, 1, "000001", 0, 1)
        # 合成帧：日线布局 4B yyyymmdd + 4×varint + u32 vol + u32 amount + HH
        body = bytearray(struct.pack("<H", 1))
        body += struct.pack("<I", 20261127)
        for pv in (100, 100, 100, 100):
            body += bytes([pv])
        body += struct.pack("<II", 634626944, 2000000000)
        body += struct.pack("<HH", 0, 0)
        return cmd.parseResponse(bytes(body))[0]

    def test_week_vol_preserved(self):
        row = self._parse(5)
        self.assertIsNotNone(row["vol"], "周线指数 vol 是真量，禁止清空")

    def test_month_vol_preserved(self):
        row = self._parse(6)
        self.assertIsNotNone(row["vol"], "月线指数 vol 是真量，禁止清空")


class TestIndexCodeAuthority(unittest.TestCase):
    """指数段判定与 helper.get_security_type 权威口径一致（含 881/39x/89x 全段）。"""

    def test_sh_881_is_index(self):
        """SH 881（板块指数）——前三位判定会漏，前两位口径必须命中。"""
        p = GetMinuteTimeData(_FakeClient())
        p.setParams(1, "881001")
        self.assertTrue(p.index_like, "SH 88 全段（含 881）是指数")

    def test_sh_882_is_index(self):
        p = GetMinuteTimeData(_FakeClient())
        p.setParams(1, "882001")
        self.assertTrue(p.index_like)

    def test_sz_390_is_index(self):
        p = GetMinuteTimeData(_FakeClient())
        p.setParams(0, "390001")
        self.assertTrue(p.index_like, "SZ 39 全段是指数")

    def test_bj_890_is_index(self):
        p = GetMinuteTimeData(_FakeClient())
        p.setParams(2, "890001")
        self.assertTrue(p.index_like, "BJ 89 全段是指数")

    def test_history_sh_881_is_index(self):
        p = GetHistoryMinuteTimeData(_FakeClient())
        p.setParams(1, "881001", 20261127)
        self.assertTrue(p.index_like)

    def test_sh_600000_stock_not_index(self):
        p = GetMinuteTimeData(_FakeClient())
        p.setParams(1, "600000")
        self.assertFalse(p.index_like, "600000 是个股")

    def test_sz_000001_stock_not_index(self):
        p = GetMinuteTimeData(_FakeClient())
        p.setParams(0, "000001")
        self.assertFalse(p.index_like, "深市 000001 是平安银行，不是指数")


if __name__ == "__main__":
    unittest.main()
