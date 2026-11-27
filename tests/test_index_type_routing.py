# -*- coding: utf-8 -*-
"""指数代码段判定口径统一（v0.2.8）有牙测试。

先红后绿：改造前本文件必红（009 未登记、881/395 被判个股、bars 走旧前缀表、
板块码旧签名）；改造后全绿。全部离线，不联网。
"""
import unittest
from unittest import mock

from tdxpy.client import TdxClient, _index_board_code, _is_index_code
from tdxpy.constants import INDEX_TYPES, NON_INDEX_TYPES, SECURITY_COEFFICIENT
from tdxpy.helper import get_security_coefficient, get_security_type, is_index_code
from tdxpy.reader.daily_bar_reader import TdxDailyBarReader


class TestTypeSets(unittest.TestCase):
    """派生集合必须与唯一权威表完全分割（新增类型必须显式确认路由归属）。"""

    def test_partition(self):
        self.assertEqual(len(SECURITY_COEFFICIENT), 16)
        self.assertEqual(len(INDEX_TYPES), 3)
        self.assertEqual(len(NON_INDEX_TYPES), 13)
        self.assertTrue(INDEX_TYPES.isdisjoint(NON_INDEX_TYPES))
        self.assertEqual(INDEX_TYPES | NON_INDEX_TYPES, frozenset(SECURITY_COEFFICIENT))


class TestHelperAuthority(unittest.TestCase):
    """009 国债登记 + 权威 is_index_code 判定（fail-closed、不吞异常）。"""

    def test_009_is_bond(self):
        self.assertEqual(get_security_type(1, "009001"), "SH_BOND")
        self.assertEqual(get_security_coefficient(1, "009001"), 0.0001)

    def test_090_still_raises(self):
        with self.assertRaises(NotImplementedError):
            get_security_type(1, "090001")

    def test_881_395_and_888880_are_index(self):
        for market, code in ((1, "881121"), (1, "882001"), (0, "395001"),
                             (0, "390001"), (1, "888880"), (1, "000001")):
            self.assertIs(_is_index_code(market, code), True, (market, code))

    def test_unknown_market_raises(self):
        with self.assertRaises(NotImplementedError):
            _is_index_code(9, "000001")

    def test_is_index_code_bool_points(self):
        self.assertIs(is_index_code("sh", "881001"), True)
        self.assertIs(is_index_code("深圳", "395001"), True)
        self.assertIs(is_index_code(1, b"881001"), True)
        self.assertIs(is_index_code(1, "009001"), False)
        self.assertIs(is_index_code(2, "880001"), False)
        self.assertIs(is_index_code(1, "600000"), False)
        self.assertIs(is_index_code(0, "000001"), False)


class TestDailyBarReaderAuthority(unittest.TestCase):
    """vipdoc 离线副本必须与 helper 权威口径同步（009 双副本同批改）。"""

    def test_sh009001_is_bond_and_in_sync(self):
        r = TdxDailyBarReader()
        self.assertEqual(r.get_security_type("sh009001.day"), "SH_BOND")
        self.assertEqual(r.get_security_type("sh009001.day"), get_security_type(1, "009001"))


class _StubClient:
    """绕过 _ensure_hq 的离线 client：只记录命令，不联网。"""

    calls = None

    @classmethod
    def build(cls):
        c = TdxClient.__new__(TdxClient)
        calls = []

        def fake_hq_call(command, *a, **k):
            calls.append(("hq", command, a, k))
            return []

        def fake_ex_call(command, *a, **k):
            calls.append(("ex", command, a, k))
            return []

        c._hq_call = fake_hq_call
        c._ex_call = fake_ex_call
        return c, calls


class TestBarsRouting(unittest.TestCase):
    """唯一守住 client.py bars() 品种类型分支的离线行为测试。"""

    def test_index_commands(self):
        for symbol in ("sh.881121", "sz.395001", "sh.888880", "sh.000001"):
            c, calls = _StubClient.build()
            c.bars(symbol, all_pages=False)
            self.assertEqual(calls[0][1], "get_index_bars", symbol)
            self.assertEqual(calls[0][0], "hq")

    def test_security_commands(self):
        for symbol in ("sh.600000", "sz.000001", "sh.009001", "sz.143022", "sz.148001"):
            c, calls = _StubClient.build()
            c.bars(symbol, all_pages=False)
            self.assertEqual(calls[0][1], "get_security_bars", symbol)

    def test_unknown_segment_raises_without_command(self):
        c, calls = _StubClient.build()
        with self.assertRaises(NotImplementedError):
            c.bars("sh.799970", all_pages=False)
        self.assertEqual(calls, [])

    def test_ex_branch_precedes_std(self):
        for symbol in ("hk.HSI", "temp.A"):
            c, calls = _StubClient.build()
            c.bars(symbol, all_pages=False)
            self.assertEqual(calls[0][0], "ex", symbol)
            self.assertEqual(calls[0][1], "get_instrument_bars", symbol)

    def test_unroutable_type_raises_value_error(self):
        c, calls = _StubClient.build()
        with mock.patch("tdxpy.client.get_security_type", return_value="UNKNOWN"):
            with self.assertRaises(ValueError):
                c.bars("sh.600000", all_pages=False)


class TestIndexBoardCode(unittest.TestCase):
    """板块码必须带 market 判定（防同码跨市场误判），881 补白名单，888880 排除。"""

    def test_881_mapping(self):
        self.assertEqual(_index_board_code(1, "881248"), 21248)

    def test_existing_mappings(self):
        self.assertEqual(_index_board_code(1, "000300"), 31300)
        self.assertEqual(_index_board_code(0, "399001"), 30001)
        self.assertEqual(_index_board_code(2, "899050"), 32050)
        self.assertEqual(_index_board_code(1, "880300"), 20300)

    def test_888880_excluded(self):
        with self.assertRaises(ValueError):
            _index_board_code(1, "888880")

    def test_395_has_no_board_mapping(self):
        with self.assertRaises(ValueError):
            _index_board_code(0, "395001")

    def test_wrong_market_raises(self):
        with self.assertRaises(ValueError):
            _index_board_code(0, "000300")  # 沪指数在深市无板块码


    def test_unknown_market_converts_not_implemented_to_value_error(self):
        """异常契约：is_index_code 的 NotImplementedError 必须显式转 ValueError。"""
        with self.assertRaises(ValueError):
            _index_board_code(9, "000001")

    def test_unregistered_segment_converts_not_implemented_to_value_error(self):
        with self.assertRaises(ValueError):
            _index_board_code(1, "799970")



class TestSH75Segment(unittest.TestCase):
    """SH 75 段（号段表 7|5x 债券发行/配号）登记 SH_BOND：fail-closed 回归修复。"""

    def test_75_is_bond_not_index(self):
        for code in ("754163", "756163"):
            self.assertEqual(get_security_type(1, code), "SH_BOND", code)
            self.assertEqual(get_security_coefficient(1, code), 0.0001, code)
            self.assertIs(_is_index_code(1, code), False)

    def test_reader_copy_in_sync(self):
        r = TdxDailyBarReader()
        for code in ("754163", "756163"):
            self.assertEqual(r.get_security_type(f"sh{code}.day"), "SH_BOND", code)
            self.assertEqual(r.get_security_type(f"sh{code}.day"), get_security_type(1, code))

    def test_bars_routes_to_security_command(self):
        for code in ("754163", "756163"):
            c, calls = _StubClient.build()
            c.bars(f"sh.{code}", all_pages=False)
            self.assertEqual(calls[0][1], "get_security_bars", code)




class TestSZ14Segments(unittest.TestCase):
    """14 段按号段表分型：140=优先股(dp=2)，143/144/146=ABS、148/149=公司债(dp=4)。"""

    def test_140_is_preferred(self):
        for code in ("140001", "140008"):
            self.assertEqual(get_security_type(0, code), "SZ_PREFERRED", code)
            self.assertEqual(get_security_coefficient(0, code), 0.01, code)

    def test_abs_and_corporate_bonds_are_bond(self):
        for code in ("143022", "144008", "146001", "148001", "149001"):
            self.assertEqual(get_security_type(0, code), "SZ_BOND", code)
            self.assertEqual(get_security_coefficient(0, code), 0.0001, code)

    def test_reader_copy_in_sync(self):
        r = TdxDailyBarReader()
        for code in ("140001", "143022", "148001"):
            self.assertEqual(r.get_security_type(f"sz{code}.day"), get_security_type(0, code), code)

    def test_unlisted_subsegments_stay_defensive(self):
        # 141/142/145 官方号为资管份额转让/信用保护凭证，在线无标的 → raise 防御
        for code in ("141001", "142001", "145001"):
            with self.assertRaises(NotImplementedError):
                get_security_type(0, code)

if __name__ == "__main__":
    unittest.main()
