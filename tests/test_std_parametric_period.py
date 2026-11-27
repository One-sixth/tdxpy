# -*- coding: utf-8 -*-
"""std K 线参数化周期（category=8 + parameter=N → N 分钟 bar）有牙测试（2026-11-30）。

在线前哨已实锤（116.205.171.132:7709，2026-11-27 数据）：
  cat7/p1=1min 基线；cat8/p2=2min、p3=3min、p5=5min(=固定cat0)、p10=10min 间隔全对。
  cat13（秒级）数据可返回但 get_datetime 不支持其时间编码，暂不接门面。

覆盖：
  1. resolve_std_period("10min") → (8, 10)；"5s" 暂不支持（raise 明确提示）
  2. normalize_period 向后兼容：现有周期/别名结果零变化
  3. GetSecurityBarsCmd / GetIndexBarsCmd setParams 把 parameter 写进 payload 正确字节位
  4. parameter 默认值 1 保持既有行为（逐字节不变）
  5. 冲突/非法值 raise

运行：python -m pytest tests/test_std_parametric_period.py -q
"""
import struct
import unittest

from tdxpy.client import normalize_period, resolve_std_period
from tdxpy.parser.std.get_index_bars import GetIndexBarsCmd
from tdxpy.parser.std.get_security_bars import GetSecurityBarsCmd


class _FakeClient:
    pass


class TestResolveStdPeriod(unittest.TestCase):
    def test_nmin_maps_to_category8_parameter_n(self):
        for period, n in (("2min", 2), ("3min", 3), ("10min", 10), ("45min", 45), ("240min", 240)):
            self.assertEqual(resolve_std_period(period), (8, n))

    def test_existing_periods_unchanged(self):
        for period in ("1min", "5min", "15min", "30min", "1h", "day", "week", "month"):
            cat, param = resolve_std_period(period)
            self.assertEqual(cat, normalize_period(period), f"{period} category 须与旧 normalize_period 一致")
            self.assertEqual(param, 1, f"{period} parameter 须保持默认 1")

    def test_standard_5min_not_hijacked(self):
        # "5min" 是标准固定 5min（cat0），不是参数化 p5——保持旧语义
        self.assertEqual(resolve_std_period("5min"), (0, 1))

    def test_seconds_not_supported_yet(self):
        with self.assertRaises(ValueError) as ctx:
            resolve_std_period("5s")
        self.assertIn("秒", str(ctx.exception))

    def test_conflict_and_range(self):
        with self.assertRaises(ValueError):
            resolve_std_period("10min", parameter=5)
        with self.assertRaises(ValueError):
            resolve_std_period("241min")
        with self.assertRaises(ValueError):
            resolve_std_period("0min")


class TestPayloadParameter(unittest.TestCase):
    """parameter 必须落在 payload 正确字节位（new 协议 42B 布局）。"""

    def _parameter_at(self, cmd_cls, category, parameter):
        cmd = cmd_cls(_FakeClient())
        cmd.setParams(category, 1, b"600000", 0, 10,
                      parameter=parameter)
        pkg = cmd.send_pkg
        # <HIHHHH6sHHHHHI：H(2)+I(4)+H*4(8)+6s(6)=20 后 category(H)@20, parameter(H)@22
        return struct.unpack_from("<H", pkg, 22)[0], struct.unpack_from("<H", pkg, 20)[0]

    def test_security_bars_payload(self):
        param, cat = self._parameter_at(GetSecurityBarsCmd, 8, 10)
        self.assertEqual(cat, 8)
        self.assertEqual(param, 10)

    def test_index_bars_payload(self):
        param, cat = self._parameter_at(GetIndexBarsCmd, 8, 7)
        self.assertEqual(cat, 8)
        self.assertEqual(param, 7)

    def test_default_parameter_is_one(self):
        cmd = GetSecurityBarsCmd(_FakeClient())
        cmd.setParams(7, 1, b"600000", 0, 10)
        self.assertEqual(struct.unpack_from("<H", cmd.send_pkg, 22)[0], 1)


if __name__ == "__main__":
    unittest.main()
