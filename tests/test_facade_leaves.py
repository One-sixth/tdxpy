# -*- coding: utf-8 -*-
"""门面叶子函数契约测试（2026-12-01，重构"剥叶子"前置护栏）。

背景：client.py 顶部约 838 行常量/工具函数计划分批搬到 servers / facade_params /
symbols / pagination 等子模块（拆分记录见 `untrack/改进历史.md`）。搬迁前补齐
这些**将被移动的纯函数**的 raise/边界分支覆盖，锁死行为，防止重构静默改变语义。

本文件只测叶子函数（不建连接、不联网），与已有 test_facade_smoke / test_medium_batch
/ test_low_batch / test_mac_period / test_reachability 互补，不重复主路径。

运行：python -m pytest tests/test_facade_leaves.py -q
"""
import datetime
import unittest

from unittest import mock

import pandas as pd

from tdxpy import probe as probe_mod
from tdxpy.client import (
    _business_ping,
    _normalize_delisted_symbol,
    _validate_batch_quotes,
    normalize_adjust,
    normalize_date,
    resolve_mac_period,
    resolve_std_period,
)


class TestDelistedSymbolBranches(unittest.TestCase):
    """_normalize_delisted_symbol 前缀式解析后仍非 6 位数字 → raise（重构搬迁护栏）。"""

    def test_prefix_form_non_digit_code_raises(self):
        # "sz" + 6 字符但含字母 → 走到 len==8 前缀分支，code 非纯数字 → raise
        for bad in ("sz00ABC1", "sh12x456", "bj99a999"):
            with self.assertRaises(ValueError):
                _normalize_delisted_symbol(bad)

    def test_prefix_form_non_six_digit_raises(self):
        # "sz" 前缀但代码段非 6 位 → raise
        with self.assertRaises(ValueError):
            _normalize_delisted_symbol("sz1234567")  # 9 字符，不满足 len==8 前缀式

    def test_dot_form_non_std_raises(self):
        # 点分式但非标准市场（us）→ 仅支持 sh/sz/bj，raise
        with self.assertRaises(ValueError):
            _normalize_delisted_symbol("us.AAPL")


class TestResolveStdPeriodBranches(unittest.TestCase):
    """resolve_std_period 非参数化周期带 parameter!=1 → raise。"""

    def test_parameter_on_fixed_period_raises(self):
        for p in ("day", "5min", "1h", "week"):
            with self.assertRaises(ValueError):
                resolve_std_period(p, parameter=5)

    def test_parameter_one_allowed(self):
        self.assertEqual(resolve_std_period("day", parameter=1), (4, 1))

    def test_nmin_conflicting_parameter_raises(self):
        with self.assertRaises(ValueError):
            resolve_std_period("10min", parameter=8)

    def test_nmin_matching_parameter_ok(self):
        self.assertEqual(resolve_std_period("10min", parameter=10), (8, 10))


class TestResolveMacPeriodBranches(unittest.TestCase):
    """resolve_mac_period int 输入分支（重构搬迁护栏）。"""

    def test_int_non_1min_with_times_raises(self):
        # int category!=7 且 times>1 → raise（times 仅 1 分钟系生效）
        with self.assertRaises(ValueError):
            resolve_mac_period(4, times=5)  # 4=day

    def test_int_non_1min_without_times(self):
        # int category!=7、无 times → 直传 (category, 1)（覆盖 556 分支）
        for cat in (0, 4, 5, 6):
            self.assertEqual(resolve_mac_period(cat), (cat, 1))

    def test_int_1min_maps_to_param(self):
        self.assertEqual(resolve_mac_period(7, times=10), (8, 10))
        self.assertEqual(resolve_mac_period(7), (8, 1))


class TestNormalizeAdjustBranches(unittest.TestCase):
    """normalize_adjust int 直传 + 非法 raise（重构搬迁护栏）。"""

    def test_int_passthrough(self):
        for v, expect in ((0, 0), (1, 1), (2, 2)):
            self.assertEqual(normalize_adjust(v), expect)

    def test_none_and_strings(self):
        self.assertEqual(normalize_adjust(None), 0)
        self.assertEqual(normalize_adjust("qfq"), 1)
        self.assertEqual(normalize_adjust("hfq"), 2)
        self.assertEqual(normalize_adjust("none"), 0)

    def test_invalid_raises(self):
        for bad in ("bogus", 3, -1, 9.5, "前复权"):
            with self.assertRaises(ValueError):
                normalize_adjust(bad)


class TestNormalizeDateBranches(unittest.TestCase):
    """normalize_date datetime 对象 + 非法字符串 raise（重构搬迁护栏）。"""

    def test_datetime_object(self):
        self.assertEqual(normalize_date(datetime.date(2020, 1, 2)), 20200102)
        self.assertEqual(normalize_date(datetime.datetime(2020, 1, 2, 9, 30)), 20200102)

    def test_string_forms(self):
        for s in ("2020-01-02", "20200102", "2020/01/02"):
            self.assertEqual(normalize_date(s), 20200102)

    def test_invalid_raises(self):
        for bad in ("2020-1-2", "abc", "12345", "202001023"):
            with self.assertRaises(ValueError):
                normalize_date(bad)


class TestValidateBatchQuotesBranches(unittest.TestCase):
    """_validate_batch_quotes 缺列 / warn 分支（重构搬迁护栏）。"""

    REQ = [(0, "000001"), (1, "600000"), (0, "300750")]

    def test_missing_column_skipped(self):
        # page 缺 "amount" 列 → 全零掩码循环跳过该列（628 分支），不误报告警
        page = pd.DataFrame([
            {"market": 0, "code": "000001", "close": 10.0, "pre_close": 10.0, "vol": 1},
            {"market": 1, "code": "600000", "close": 10.0, "pre_close": 10.0, "vol": 1},
            {"market": 0, "code": "300750", "close": 10.0, "pre_close": 10.0, "vol": 1},
        ])
        with mock.patch("tdxpy.pagination.logger") as lg:
            _validate_batch_quotes(self.REQ, page, on_missing="warn")
            lg.warning.assert_not_called()  # 缺列不改判定、无缺失/占位 → 不应告警

    def test_warn_zero_placeholder(self):
        # warn 态：全零占位行触发告警而非 raise（覆盖 645 分支）
        page = pd.DataFrame([
            {"market": 0, "code": "000001", "close": 10.0, "pre_close": 10.0, "vol": 1, "amount": 1},
            {"market": 1, "code": "600000", "close": 0.0, "pre_close": 0.0, "vol": 0, "amount": 0},
            {"market": 0, "code": "300750", "close": 10.0, "pre_close": 10.0, "vol": 1, "amount": 1},
        ])
        with mock.patch("tdxpy.pagination.logger") as lg:
            _validate_batch_quotes(self.REQ, page, on_missing="warn")
            self.assertGreaterEqual(lg.warning.call_count, 1)
            joined = " ".join(str(a) for c in lg.warning.call_args_list for a in c.args)
            self.assertIn("全零占位", joined)   # 告警内容确实指出全零占位

    def test_warn_missing_and_zero(self):
        # 既有缺失又有全零占位，warn 态两者都告警（覆盖 639→640 + 644→645）
        page = pd.DataFrame([
            {"market": 0, "code": "000001", "close": 10.0, "pre_close": 10.0, "vol": 1, "amount": 1},
            {"market": 1, "code": "600000", "close": 0.0, "pre_close": 0.0, "vol": 0, "amount": 0},
        ])  # 少 300750，且 600000 全零
        with mock.patch("tdxpy.pagination.logger") as lg:
            _validate_batch_quotes(self.REQ, page, on_missing="warn")
            self.assertEqual(lg.warning.call_count, 2)  # 缺失 1 条 + 全零占位 1 条
            joined = " ".join(str(a) for c in lg.warning.call_args_list for a in c.args)
            self.assertIn("缺失", joined)
            self.assertIn("全零占位", joined)


class TestBusinessPingMacFlow(unittest.TestCase):
    """_business_ping mac 分支（method=None，跳过业务命令直接判可达，覆盖 820→824）。"""

    def setUp(self):
        self.orig = dict(probe_mod._PROBE_FLOWS)

    def tearDown(self):
        probe_mod._PROBE_FLOWS = self.orig

    def test_mac_flow_no_method(self):
        class FakeAPI:
            def __init__(self, *a, **kw):
                pass

            def connect(self, host, port, time_out=None):
                return True

            def disconnect(self):
                pass

        # .get(kind, _PROBE_FLOWS["std"]) 的 default 会被立即求值，须保留 std 键
        probe_mod._PROBE_FLOWS = {"mac": (FakeAPI, None, ()), "std": (FakeAPI, "get_security_count", (0,))}
        latency = _business_ping("h", 7727, 1.0, kind="mac")
        self.assertIsNotNone(latency)
        self.assertGreaterEqual(latency, 0.0)
        self.assertEqual(_business_ping("h", 7727, 1.0, kind="mac", detail=True)[1], "ok")

    def test_disconnect_failure_swallowed(self):
        # disconnect 抛异常被吞（128 分支 finally），不影响已判定的成功
        class FakeAPI:
            def __init__(self, *a, **kw):
                pass

            def connect(self, host, port, time_out=None):
                return True

            def get_security_count(self, market):
                return 2673

            def disconnect(self):
                raise RuntimeError("boom")

        probe_mod._PROBE_FLOWS = {"std": (FakeAPI, "get_security_count", (0,))}
        self.assertIsNotNone(_business_ping("h", 7709, 1.0))


if __name__ == "__main__":
    unittest.main()
