# -*- coding: utf-8 -*-
"""0x122A 快照尾部 68B 已定型字段具名 · 有牙测试（2026-11-29，改前红/改后绿）。

段内偏移（tail 起点=帧内 148）：34:4 量比、38:4 换手率、42:4 均价（f32，个股+指数）；
54:2/58:2 上涨/下跌家数（u16，**仅指数模板**，个股是大整数片段禁套用）。
f3/f4（46/50 内外盘均价候选）与段内 0-33/60-67 未定型，继续 unknow_bytes 透传。
"""
import struct
import unittest

from tdxpy.parser.mac.mac_ext import MacSymbolInfoCmd


class _FakeClient:
    pass


def _frame(market, code, tail_fields=None, tail_len=68):
    """构造最小合法 0x122A 帧：8 + head(68) + gap(20) + body(52) + tail(tail_len)。"""
    head = struct.pack("<H22s44s", market, code.encode("ascii").ljust(22, b"\x00"),
                       "名称".encode("gbk").ljust(44, b"\x00"))
    body = struct.pack("<III6fIfII", 20261127, 153000, 100,
                       10.0, 10.1, 10.2, 9.9, 10.0, 0.3191,
                       100000, 1000000.0, 50000, 50000)
    tail = bytearray(tail_len)
    if tail_fields:
        for off, fmt, val in tail_fields:
            struct.pack_into(fmt, tail, off, val)
    return b"\x00" * 8 + head + b"\x00" * 20 + body + bytes(tail)


class TestSnapshotTailFields(unittest.TestCase):
    """具名 5 字段：f32 量比/换手率/均价 + 指数涨跌家数。"""

    def _parse(self, market, code, tail_fields):
        cmd = MacSymbolInfoCmd(_FakeClient())
        rows = cmd.parseResponse(_frame(market, code, tail_fields))
        return rows[0], cmd

    def test_index_volume_ratio_turnover_avgprice(self):
        """指数模板：tail f32 量比/换手率/均价具名（sh.000001 抽验 1.3047/1.3042/3709.33）。"""
        r, _ = self._parse(1, "000001", [
            (34, "<f", 1.30471), (38, "<f", 1.30422), (42, "<f", 3709.3284)])
        self.assertAlmostEqual(r["volume_ratio"], 1.30471, places=4)
        self.assertAlmostEqual(r["turnover_rate"], 1.30422, places=4)
        self.assertAlmostEqual(r["avg_price"], 3709.3284, places=3)

    def test_index_up_down_count(self):
        """指数模板：tail@54/58 u16 = 涨跌家数（sh.000001 抽验 2227/118）。"""
        r, _ = self._parse(1, "000001", [(54, "<H", 2227), (58, "<H", 118)])
        self.assertEqual(r["up_count"], 2227)
        self.assertEqual(r["down_count"], 118)

    def test_stock_up_down_count_not_named(self):
        """个股模板：tail@54/58 是大整数片段，禁当涨跌家数（应落 None 或不为家数）。"""
        r, _ = self._parse(1, "600000", [(54, "<H", 18642), (58, "<H", 15848)])
        self.assertTrue(r.get("up_count") in (None, 0),
                        "个股 tail@54 是大整数片段，不能具名为 up_count")
        self.assertTrue(r.get("down_count") in (None, 0))

    def test_stock_f32_fields_named(self):
        """个股模板：量比/换手率/均价照样具名（sh.600000 抽验 1.0616/0.2398/10.5721）。"""
        r, _ = self._parse(1, "600000", [
            (34, "<f", 1.06156), (38, "<f", 0.239817), (42, "<f", 10.57205)])
        self.assertAlmostEqual(r["volume_ratio"], 1.06156, places=4)
        self.assertAlmostEqual(r["turnover_rate"], 0.239817, places=5)
        self.assertAlmostEqual(r["avg_price"], 10.57205, places=4)

    def test_unknown_segments_still_in_residue(self):
        """未定型段（tail 0-33 / 46-53 / 60-67）继续 unknow_bytes 透传。"""
        r, cmd = self._parse(1, "000001", [(34, "<f", 1.5), (54, "<H", 100)])
        ub = r["unknow_bytes"]
        self.assertIn("148:", ub, "tail 起点 148 的未解析段应在 residue")
        # 具名段 182-194（34-46）与 202-206（54-58）不再整段落在 residue
        self.assertNotIn("182:12=", ub)
        self.assertNotIn("202:4=", ub)

    def test_short_frame_no_tail_no_crash(self):
        """短帧（无 68B tail）：具名字段为 None，不崩（fail-safe）。"""
        head = struct.pack("<H22s44s", 1, b"600000".ljust(22, b"\x00"), "名称".encode("gbk").ljust(44, b"\x00"))
        body = struct.pack("<III6fIfII", 20261127, 153000, 100,
                           10.0, 10.1, 10.2, 9.9, 10.0, 0.3191,
                           100000, 1000000.0, 50000, 50000)
        frame = b"\x00" * 8 + head + b"\x00" * 20 + body  # 无 tail
        rows = MacSymbolInfoCmd(_FakeClient()).parseResponse(frame)
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0].get("volume_ratio") is None)
        self.assertTrue(rows[0].get("up_count") is None)


class TestSnapshotTailEdgeCases(unittest.TestCase):
    """复审补测：fail-closed 未登记代码段 + 半截 tail + 204-206 residue 透传。"""

    def _parse(self, market, code, tail_fields):
        cmd = MacSymbolInfoCmd(_FakeClient())
        rows = cmd.parseResponse(_frame(market, code, tail_fields))
        return rows[0], cmd

    def test_unregistered_code_no_updown_count(self):
        """未登记代码段（is_index_code raise NotImplementedError）→ 不具名家数、保留 residue。"""
        head = struct.pack("<H22s44s", 9, b"999999".ljust(22, b"\x00"),
                           "未登记".encode("gbk").ljust(44, b"\x00"))
        body = struct.pack("<III6fIfII", 20261127, 153000, 100,
                           10.0, 10.1, 10.2, 9.9, 10.0, 0.3191,
                           100000, 1000000.0, 50000, 50000)
        tail = bytearray(68)
        struct.pack_into("<f", tail, 34, 1.5)
        struct.pack_into("<H", tail, 54, 2227)
        struct.pack_into("<H", tail, 58, 118)
        frame = b"\x00" * 8 + head + b"\x00" * 20 + body + bytes(tail)
        r = MacSymbolInfoCmd(_FakeClient()).parseResponse(frame)[0]
        self.assertEqual(r["volume_ratio"], 1.5, "f32 三字段与品种无关，仍具名")
        self.assertIsNone(r["up_count"], "未登记代码段禁止外推涨跌家数")
        self.assertIsNone(r["down_count"])

    def test_half_tail_no_crash(self):
        """半截 tail（长度落在 148+46 与 148+60 之间）：f32 已具名、家数字段缺失为 None、不崩。"""
        head = struct.pack("<H22s44s", 1, b"000001".ljust(22, b"\x00"), "名称".encode("gbk").ljust(44, b"\x00"))
        body = struct.pack("<III6fIfII", 20261127, 153000, 100,
                           10.0, 10.1, 10.2, 9.9, 10.0, 0.3191,
                           100000, 1000000.0, 50000, 50000)
        # tail 长 46B（段内 0..45）：f32 三字段（34..45）完整，家数字段（54/58）越界
        partial_tail = bytearray(46)
        struct.pack_into("<f", partial_tail, 34, 1.30471)
        frame = b"\x00" * 8 + head + b"\x00" * 20 + body + bytes(partial_tail)
        r = MacSymbolInfoCmd(_FakeClient()).parseResponse(frame)[0]
        self.assertAlmostEqual(r["volume_ratio"], 1.30471, places=4)
        self.assertIsNone(r["up_count"])
        self.assertIsNone(r["down_count"])

    def test_bytes_204_206_in_residue(self):
        """L1 修复：段内 56-57（绝对 204-206）无字段认领，必须留在 unknow_bytes。"""
        r, _ = self._parse(1, "000001", [(54, "<H", 2227), (58, "<H", 118),
                                         (34, "<f", 1.3), (38, "<f", 1.2), (42, "<f", 3709.3)])
        ub = r["unknow_bytes"]
        self.assertIn("204:2=", ub, "204-206 未定型字节必须透传（不得被涨跌家数 consumed 吞掉）")
        self.assertEqual(r["up_count"], 2227)
        self.assertEqual(r["down_count"], 118)


if __name__ == "__main__":
    unittest.main()
