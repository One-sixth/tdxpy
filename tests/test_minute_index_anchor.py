# -*- coding: utf-8 -*-
"""0x051D 当日分时指数记录起点回归（真实帧存档）。

2026-11-28 修复：头部锚点存在但与累积末值差 1~9 raw（跨通道舍入噪声），
严格相等自检必失败；放宽分支旧平滑度把「首笔绝对价位」当跳变，错选切进
首 varint 的起点（末价 3606→159）。本测试钳住正确起点与末价。

fixture = 真实服务器响应（tests/fixtures/minute_index_*.bin，2026-11-28 抓取）。
运行：pytest tests/test_minute_index_anchor.py -q
"""
import struct
import unittest
from pathlib import Path

from tdxpy.parser.std.get_minute_time_data import GetMinuteTimeData

FIX = Path(__file__).parent / "fixtures"


class _FakeClient:
    """parser 构造占位（离线，不走 socket）。"""


def _parser(market, code):
    p = GetMinuteTimeData(_FakeClient())
    p.setParams(market, code)
    return p


class TestIndexAnchorRealFrames(unittest.TestCase):
    """(文件名, market, code, 正确起点 off, 末价真值)；真值取历史分时/日线。"""

    CASES = (
        ("minute_index_sh000001.bin", 1, "000001", 90, 3606.45),
        ("minute_index_bj899050.bin", 2, "899050", 71, 851.80),
        ("minute_index_sz399001.bin", 0, "399001", 86, 10814.08),
    )

    def test_strict_anchor_misses_by_small_delta(self):
        for fn, market, code, _, _ in self.CASES:
            body = (FIX / fn).read_bytes()
            num = struct.unpack("<H", body[:2])[0]
            self.assertIsNone(
                _parser(market, code)._locate_records(body, num, strict=True), fn
            )

    def test_relaxed_picks_correct_start(self):
        for fn, market, code, expect_off, _ in self.CASES:
            body = (FIX / fn).read_bytes()
            num = struct.unpack("<H", body[:2])[0]
            located = _parser(market, code)._locate_records(body, num, strict=False)
            self.assertIsNotNone(located, fn)
            self.assertEqual(located[0], expect_off, fn)

    def test_end_to_end_last_price(self):
        for fn, market, code, _, expect_last in self.CASES:
            rows = _parser(market, code).parseResponse((FIX / fn).read_bytes())
            self.assertEqual(len(rows), 240, fn)
            self.assertAlmostEqual(rows[-1]["price"], expect_last, delta=0.1, msg=fn)


if __name__ == "__main__":
    unittest.main()
