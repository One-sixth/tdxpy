# -*- coding: utf-8 -*-
"""有牙测试：分笔专用价格系数 get_tick_coefficient（债券价格 10× 修复）。

根因（2026-11-30 三方取证）：std 分笔帧债券价格 ×1000 存、quote/分时帧 ×10000 存，
共用 0.0001 系数 → 分笔低 10×。修复：分笔 parser 改调 get_tick_coefficient
（0.0001 档 ×10），全局 SECURITY_COEFFICIENT 表不动（动了会打错分时/refresh 价格）。
"""
import unittest

from tdxpy.constants import SECURITY_COEFFICIENT
from tdxpy.helper import get_security_coefficient


class TestTickCoefficient(unittest.TestCase):
    """分笔系数：0.0001 档 ×10，其余不变。"""

    def test_import(self):
        """get_tick_coefficient 必须存在（修复前 ImportError = 红）。"""
        from tdxpy.helper import get_tick_coefficient  # noqa: F401
        self.assertTrue(callable(get_tick_coefficient))

    def test_decimal4_types_timed10(self):
        """系数 0.0001 的四类：分笔系数 = 通用系数 ×10。"""
        from tdxpy.helper import get_tick_coefficient
        cases = [
            (1, "019547"),  # SH_BOND 国债
            (1, "113692"),  # SH_BOND 转债
            (1, "122000"),  # SH_BOND 企业债段
            (0, "123107"),  # SZ_BOND 转债
            (2, "821001"),  # BJ_PREFERRED（易漏！）
            (2, "810011"),  # BJ_BOND 定转
        ]
        for market, code in cases:
            common = get_security_coefficient(market, code)
            tick = get_tick_coefficient(market, code)
            self.assertEqual(common, 0.0001, f"{code} 通用系数应 0.0001")
            self.assertAlmostEqual(tick, 0.001, places=10,
                                   msg=f"{code} 分笔系数应 0.001，实得 {tick}")

    def test_other_types_unchanged(self):
        """个股/ETF/指数：分笔系数 = 通用系数（不受影响）。"""
        from tdxpy.helper import get_tick_coefficient
        for market, code in [(1, "600000"), (0, "000001"), (1, "510300"),
                             (1, "000001"), (0, "399001")]:
            common = get_security_coefficient(market, code)
            tick = get_tick_coefficient(market, code)
            self.assertEqual(tick, common, f"{code} 分笔系数应等于通用系数")

    def test_global_table_unchanged(self):
        """全局系数表不被改（防误伤 quote/分时/refresh）。"""
        self.assertEqual(SECURITY_COEFFICIENT["SH_BOND"][0], 0.0001)
        self.assertEqual(SECURITY_COEFFICIENT["BJ_PREFERRED"][0], 0.0001)
        self.assertEqual(SECURITY_COEFFICIENT["SH_A_STOCK"][0], 0.01)
        self.assertEqual(SECURITY_COEFFICIENT["SH_FUND"][0], 0.001)

    def test_decimal4_set_fail_closed(self):
        """0.0001 档集合恰好 4 类；表增删档位时断言红（fail-closed）。"""
        from tdxpy.helper import _TICK_DECIMAL4_TYPES
        expected = frozenset(k for k, v in SECURITY_COEFFICIENT.items() if v[0] == 0.0001)
        self.assertEqual(_TICK_DECIMAL4_TYPES, expected)
        self.assertEqual(expected, frozenset(
            {"SH_BOND", "SZ_BOND", "BJ_BOND", "BJ_PREFERRED"}))

    def test_unknown_code_fail_closed(self):
        """未知代码段：get_tick_coefficient 与 get_security_coefficient 同样 raise。"""
        from tdxpy.helper import get_tick_coefficient
        with self.assertRaises(NotImplementedError):
            get_tick_coefficient(1, "777777")  # SH 77 段未登记（999999 是 SH_INDEX 合法段）


class _FakeClient:
    """parser 占位——setParams 只解析参数、不发 socket。"""


class TestTickParserUsesTickCoefficient(unittest.TestCase):
    """parser 级有牙测试（堵"忘改某个 parser 回 get_security_coefficient"）。

    复审 MEDIUM：仅测 helper 函数不够——若把任一 parser 改回 quote 系数，
    helper 测试仍全绿。这里直接断言两个分笔 parser setParams 后的 coefficient。
    """

    def test_realtime_parser_bond_coefficient(self):
        from tdxpy.parser.std.get_transaction_data import GetTransactionData
        for market, code in [(1, "019547"), (1, "113692"), (2, "821001"), (2, "810011")]:
            p = GetTransactionData(_FakeClient())
            p.setParams(market, code, 0, 10)
            self.assertAlmostEqual(p.coefficient, 0.001, places=10,
                                   msg=f"实时分笔 {code} coefficient 应 0.001（tick尺度）")

    def test_history_parser_bond_coefficient(self):
        from tdxpy.parser.std.get_history_transaction_data import GetHistoryTransactionData
        for market, code in [(1, "019547"), (1, "113692"), (2, "821001"), (2, "810011")]:
            p = GetHistoryTransactionData(_FakeClient())
            p.setParams(market, code, 0, 10, "20261127")
            self.assertAlmostEqual(p.coefficient, 0.001, places=10,
                                   msg=f"历史分笔 {code} coefficient 应 0.001（tick尺度）")

    def test_parsers_stock_etf_unchanged(self):
        """个股/ETF：parser 系数仍 quote 尺度（未被 ×10 误伤）。"""
        from tdxpy.parser.std.get_transaction_data import GetTransactionData
        from tdxpy.parser.std.get_history_transaction_data import GetHistoryTransactionData
        for market, code, want in [(1, "600000", 0.01), (1, "510300", 0.001)]:
            p1 = GetTransactionData(_FakeClient())
            p1.setParams(market, code, 0, 10)
            self.assertAlmostEqual(p1.coefficient, want, places=10)
            p2 = GetHistoryTransactionData(_FakeClient())
            p2.setParams(market, code, 0, 10, "20261127")
            self.assertAlmostEqual(p2.coefficient, want, places=10)


if __name__ == "__main__":
    unittest.main()
