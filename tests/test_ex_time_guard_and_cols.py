# -*- coding: utf-8 -*-
"""EX 逐笔 hour/minute 越界两通道对称 + 当日通道 unknow_bytes 列补齐有牙测试（2026-11-30）。

覆盖：
  1. 历史通道 0x0FC6 越界 hour/minute 默认 raise（修复前静默编造 hour=minute=0）
  2. 当日通道 0x23FC 越界 hour/minute 默认带上下文 raise（修复前 datetime 裸崩 "hour must be in 0..23"）
  3. ignore_invalid_time=True 两通道 hour/minute=None（date 用 0 占位，绝不编造 0）
  4. 合法时间两通道都不 raise
  5. 两通道都有 unknow_bytes 列（修复前当日通道无此列，与 EX_TICK_COLS 不一致）

运行：python -m pytest tests/test_ex_time_guard_and_cols.py -q
"""
import struct
import unittest

from tdxpy.client import EX_TICK_COLS
from tdxpy.parser.ext.ex_get_history_transaction_data import GetHistoryTransactionData
from tdxpy.parser.ext.ex_get_transaction_data import GetTransactionData


class _FakeClient:
    pass


def _body(market, code, records):
    body = struct.pack("<B9s4sH", market, code.ljust(9, b"\x00"), b"\x00" * 4, len(records))
    for raw_time, price, volume, zengcang, nature in records:
        body += struct.pack("<HIIiH", raw_time, price, volume, zengcang, nature)
    return body


def _parse_history(market, code, records, **kwargs):
    cmd = GetHistoryTransactionData(_FakeClient())
    cmd.setParams(market, code, 20261127, 0, len(records), **kwargs)
    return cmd.parseResponse(_body(market, code, records))


def _parse_current(market, code, records, **kwargs):
    cmd = GetTransactionData(_FakeClient())
    cmd.setParams(market, code, 0, len(records), **kwargs)
    return cmd.parseResponse(_body(market, code, records))


class TestHourMinuteGuard(unittest.TestCase):
    """两通道对称：越界默认 raise，ignore 开关置 None，合法值不误伤。"""

    def test_history_out_of_range_hour_raises(self):
        # raw_time=1500 → hour=25（越界）；秒位合法 nature=10005 → 5 秒
        with self.assertRaises(ValueError) as ctx:
            _parse_history(30, b"CUL8", [(1500, 94530, 2, 2, 10005)])
        msg = str(ctx.exception)
        self.assertIn("越界", msg)
        self.assertIn("30", msg, "异常须含 market")
        self.assertIn("CUL8", msg, "异常须含 code")
        self.assertIn("1500", msg, "异常须含原始 raw_time")

    def test_history_out_of_range_minute_raises(self):
        # raw_time=1460 → hour=24, minute=20（越界）
        with self.assertRaises(ValueError):
            _parse_history(30, b"CUL8", [(1460, 94530, 2, 2, 10005)])

    def test_current_out_of_range_hour_raises_with_context(self):
        # 修复前：datetime.time(25, 0, 5) 裸崩 "hour must be in 0..23"，无 market/code
        with self.assertRaises(ValueError) as ctx:
            _parse_current(30, b"CUL8", [(1500, 94530, 2, 2, 10005)])
        msg = str(ctx.exception)
        self.assertIn("越界", msg, "须为带上下文的显式报错，不是 datetime 裸崩")
        self.assertIn("30", msg)
        self.assertIn("CUL8", msg)
        self.assertIn("1500", msg)

    def test_ignore_invalid_time_both_channels(self):
        for parser in (_parse_history, _parse_current):
            row = parser(30, b"CUL8", [(1500, 94530, 2, 2, 10005)],
                         ignore_invalid_time=True)[0]
            self.assertIsNone(row["hour"], f"{parser.__name__} hour 列须 None")
            self.assertIsNone(row["minute"], f"{parser.__name__} minute 列须 None")
            self.assertEqual(row["date"].hour, 0, "date 用 0 占位")
            self.assertEqual(row["date"].minute, 0)
            self.assertEqual(row["second"], 5, "秒位合法时不受影响")

    def test_valid_time_never_raises(self):
        # raw_time=570 → 09:30
        for parser in (_parse_history, _parse_current):
            row = parser(30, b"CUL8", [(570, 94530, 2, 2, 10005)])[0]
            self.assertEqual(row["hour"], 9)
            self.assertEqual(row["minute"], 30)

    def test_hongkong_512_still_neutral_under_time_guard(self):
        # 港股系 512 是合法编码，时分守卫不得误伤
        for parser in (_parse_history, _parse_current):
            row = parser(49, b"00405", [(570, 7730, 1000, 0, 512)])[0]
            self.assertEqual(row["direction"], 0)
            self.assertEqual(row["hour"], 9)


class TestCurrentChannelColumns(unittest.TestCase):
    """当日通道列结构与 EX_TICK_COLS 一致。"""

    def test_current_channel_has_unknow_bytes(self):
        row = _parse_current(30, b"CUL8", [(570, 94530, 2, 2, 10005)])[0]
        self.assertIn("unknow_bytes", row, "当日通道须输出 unknow_bytes（历史通道已有）")

    def test_current_channel_columns_match_declared(self):
        row = _parse_current(30, b"CUL8", [(570, 94530, 2, 2, 10005)])[0]
        self.assertEqual(set(row.keys()), set(EX_TICK_COLS),
                         "当日通道输出列须与 EX_TICK_COLS 完全一致（空结果补列用同一常量）")


if __name__ == "__main__":
    unittest.main()
