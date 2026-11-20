# cython: language_level=3
"""帧内未解析字节（frame_residue）与短帧/未解码品种的回归用例（2026-11-20 复审后补）。"""
import struct
import unittest

from tdxpy.frame_residue import residue_hex, residue_segments
from tdxpy.parser.mac.mac_ticks import MacTicksCmd
from tdxpy.parser.std.get_transaction_data import GetTransactionData


class _FakeClient:
    def __init__(self, *args, **kwargs):
        pass

    def send_pkg(self, *args, **kwargs):
        pass


class TestResidueSegments(unittest.TestCase):
    def test_basic(self):
        self.assertEqual(residue_segments(10, [(2, 4), (6, 8)]), [(0, 2), (4, 6), (8, 10)])

    def test_overlapping_spans_merged(self):
        self.assertEqual(residue_segments(10, [(2, 6), (4, 8)]), [(0, 2), (8, 10)])

    def test_out_of_range_clamped(self):
        self.assertEqual(residue_segments(10, [(-5, 3), (8, 99)]), [(3, 8)])

    def test_reversed_span_ignored(self):
        """start > end 的区间必须被忽略，不能产出重叠段（2026-11-20 复审 MED）。"""
        self.assertEqual(residue_segments(10, [(8, 3)]), [(0, 10)])
        self.assertEqual(residue_segments(10, [(8, 3), (0, 4)]), [(4, 10)])

    def test_empty_frame(self):
        self.assertEqual(residue_segments(0, [(0, 5)]), [])

    def test_hex_format_and_lengths_match(self):
        body = bytes(range(20))
        out = residue_hex(body, [(5, 10)])
        parts = out.split(";")
        self.assertEqual(len(parts), 2)
        for part in parts:
            offset_len, hexstr = part.split("=")
            offset, length = (int(x) for x in offset_len.split(":"))
            self.assertEqual(len(hexstr), length * 2, f"片段 {part} 长度与 hex 不符")
            self.assertEqual(bytes.fromhex(hexstr), body[offset:offset + length])


class TestMacTicksShortFrame(unittest.TestCase):
    """短帧/截断帧：不得抛异常，residue 不得重叠（2026-11-20 复审 HIGH+MED）。"""

    def _cmd(self):
        cmd = MacTicksCmd(_FakeClient())
        cmd.setParams(1, "600000", 0, 0, 5)
        return cmd

    def test_too_short_returns_empty(self):
        self.assertEqual(self._cmd().parseResponse(b"\x00" * 29), [])

    def test_truncated_between_header_and_records(self):
        for length in (31, 33, 38):
            body = bytes(length)
            body = body[:29] + struct.pack("<H", 5) + body[31:]
            cmd = self._cmd()
            rows = cmd.parseResponse(body)
            self.assertEqual(rows, [], f"len={length} 应无记录")
            residue = cmd.unknow_bytes
            self.assertNotIn(";31:8=", residue, f"len={length} 出现重叠段：{residue}")
            for part in filter(None, residue.split(";")):
                offset_len, hexstr = part.split("=")
                self.assertEqual(len(hexstr), int(offset_len.split(":")[1]) * 2, part)


class TestStdRealtimeDecode(unittest.TestCase):
    """std 实时分笔必须能分型（2026-11-20 复审 HIGH：self.code 曾存成 bytes）。"""

    def test_asset_class_and_trades(self):
        cmd = GetTransactionData(_FakeClient())
        cmd.setParams(1, "600000", 0, 10)
        self.assertEqual(cmd.code, "600000")
        # 2B 笔数 + 4B 间隔 + 一条 7B 记录（time/price/vol/num/buyorsell 各 varint）
        body = struct.pack("<H", 1) + b"\x00" * 4 + bytes([9, 30, 0, 100, 0, 3, 0])
        rows = cmd.parseResponse(body)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["asset_class"], "stock")
        # 实时分笔的 num 字段填入 trades（具体值取决于 varint 编码，这里只锁语义列已接通）
        self.assertEqual(rows[0]["trade_count_kind"], "trades")
        self.assertIsNotNone(rows[0]["trades"])


class TestExHistoryResidue(unittest.TestCase):
    """EX 历史分笔 0x0FC6 也输出 unknow_bytes（16B 头 + 16B/条）。"""

    @staticmethod
    def _body(records, tail=b""):
        body = struct.pack("<B9s4sH", 30, b"CUL8", b"\x00" * 4, len(records))
        for raw_time, price, volume, zengcang, nature in records:
            body += struct.pack("<HIIiH", raw_time, price, volume, zengcang, nature)
        return body + tail

    def _parse(self, body):
        from tdxpy.parser.ext.ex_get_history_transaction_data import (
            GetHistoryTransactionData,
        )

        cmd = GetHistoryTransactionData(_FakeClient())
        cmd.date = 20261119
        return cmd.parseResponse(body)

    def test_header_gap_residue(self):
        rows = self._parse(self._body([(570, 94530, 2, 2, 10005)]))
        # 16B 头里 10-14 的 4B 间隔未解析
        self.assertEqual(rows[0]["unknow_bytes"], "10:4=00000000")

    def test_tail_residue(self):
        rows = self._parse(self._body([(570, 94530, 2, 2, 10005)], tail=b"\xaa\xbb"))
        self.assertEqual(rows[0]["unknow_bytes"], "10:4=00000000;32:2=aabb")


if __name__ == "__main__":
    unittest.main()
