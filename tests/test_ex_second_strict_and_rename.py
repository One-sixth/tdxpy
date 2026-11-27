# -*- coding: utf-8 -*-
"""EX 逐笔秒位修复 + 拼音字段英文改名有牙测试（2026-11-29 新增）。

覆盖：
  1. market 49 纳入港股系：512 解为中性（修复前误读成买盘"多换"）
  2. strict 默认 raise：非港股系 second>59 抛 ValueError（修复前静默置 0）
  3. ignore_invalid_second=True：second=None（不编造 0）
  4. 港股系 512 走 ×256 解码、豁免秒检查
  5. 拼音字段全改后的新列名（EX 日线 settlement / 逐笔 position_change /
     position_label / 报价 vol/cur_vol/today_open/... / xdxr / finance）

运行：python -m pytest tests/test_ex_second_strict_and_rename.py -q
"""
import struct
import unittest

from tdxpy.parser.ext.ex_get_history_transaction_data import GetHistoryTransactionData
from tdxpy.parser.ext.ex_get_instrument_quote import GetInstrumentQuote
from tdxpy.parser.ext.ex_get_transaction_data import GetTransactionData
from tdxpy.parser.std.get_finance_info import GetFinanceInfo
from tdxpy.parser.std.get_xdxr_info import GetXdXrInfo
from tdxpy.reader.exhq_daily_bar_reader import TdxExHqDailyBarReader
from tdxpy.writer.exhq_daily_bar_writer import TdxExHqDailyBarWriter


class _FakeClient:
    pass


def _history_body(market, code, records):
    body = struct.pack("<B9s4sH", market, code.ljust(9, b"\x00"), b"\x00" * 4, len(records))
    for raw_time, price, volume, zengcang, nature in records:
        body += struct.pack("<HIIiH", raw_time, price, volume, zengcang, nature)
    return body


def _parse_history(market, code, records, **kwargs):
    cmd = GetHistoryTransactionData(_FakeClient())
    cmd.date = 20261127
    cmd.setParams(market, code, 20261127, 0, len(records), **kwargs)
    return cmd.parseResponse(_history_body(market, code, records))


class TestMarket49HongKongStyle(unittest.TestCase):
    """49 纳入港股系：512 必须解为中性，不能误读成买盘多换。"""

    def test_49_512_is_neutral_not_buy(self):
        rows = _parse_history(49, b"00405", [(570, 7730, 1000, 0, 512)])
        r = rows[0]
        self.assertEqual(r["direction"], 0, "49 的 512=港股中性，不是买盘")
        self.assertNotIn(r["position_label"], ("多换", "换手"), "49 不得输出期货式开平标签")
        self.assertIsNone(r["nature_mark"], "港股系不拆方向码")
        self.assertIsNone(r["nature_value"], "港股系不拆秒")

    def test_31_48_49_all_neutral(self):
        for mkt, code in ((31, b"00001"), (48, b"08003"), (49, b"00405")):
            r = _parse_history(mkt, code, [(570, 7730, 1000, 0, 512)])[0]
            self.assertEqual(r["direction"], 0, f"{mkt} 512 应为中性")


class TestStrictSecond(unittest.TestCase):
    """strict 默认 raise；ignore_invalid_second=True 时 second=None。"""

    def test_default_raises_on_out_of_range_second(self):
        # 期货市场 30，秒位=99（复合码 10099）
        with self.assertRaises(ValueError) as ctx:
            _parse_history(30, b"CUL8", [(570, 94530, 2, 2, 10099)])
        msg = str(ctx.exception)
        self.assertIn("30", msg, "异常信息须含 market")
        self.assertIn("CUL8", msg, "异常信息须含 code")
        self.assertIn("10099", msg, "异常信息须含原始 direction")

    def test_ignore_invalid_second_gives_none(self):
        rows = _parse_history(30, b"CUL8", [(570, 94530, 2, 2, 10099)],
                              ignore_invalid_second=True)
        self.assertIsNone(rows[0]["second"], "开关打开时 second 列必须为 None，不能编造 0")
        self.assertEqual(rows[0]["date"].second, 0, "date 用 0 秒占位，真实秒在 second 列表达")

    def test_valid_second_never_raises(self):
        rows = _parse_history(30, b"CUL8", [(570, 94530, 2, 2, 10005)])
        self.assertEqual(rows[0]["date"].second, 5)

    def test_hk_512_never_raises_even_strict(self):
        # 512 在港股系是合法编码，默认 strict 下也不能 raise
        rows = _parse_history(49, b"00405", [(570, 7730, 1000, 0, 512)])
        self.assertEqual(len(rows), 1)

    def test_hk_out_of_range_second_raises(self):
        """H1 回归防线：港股系 %256 后越界（如 direction=200→秒200）也必须带上下文 raise，
        不得让 datetime 裸崩。"""
        with self.assertRaises(ValueError) as ctx:
            _parse_history(49, b"00405", [(570, 7730, 1000, 0, 200)])
        msg = str(ctx.exception)
        self.assertIn("200", msg)
        self.assertIn("00405", msg)

    def test_current_day_channel_hk_and_strict(self):
        """M2：当日通道 0x23FC 与历史通道解码一致（49/512 中性 + 越界 raise + ignore None）。"""
        def parse_current(market, code, recs, **kwargs):
            cmd = GetTransactionData(_FakeClient())
            cmd.setParams(market, code, 0, len(recs), **kwargs)
            body = struct.pack("<B9s4sH", market, code.ljust(9, b"\x00"), b"\x00" * 4, len(recs))
            for rt, price, vol, zc, nature in recs:
                body += struct.pack("<HIIiH", rt, price, vol, zc, nature)
            return cmd.parseResponse(body)

        r = parse_current(49, b"00405", [(570, 7730, 1000, 0, 512)])[0]
        self.assertEqual(r["direction"], 0, "当日通道 49/512 也应为中性")
        self.assertEqual(r["second"], 0)
        with self.assertRaises(ValueError):
            parse_current(30, b"CUL8", [(570, 94530, 2, 2, 10099)])
        ignored = parse_current(30, b"CUL8", [(570, 94530, 2, 2, 10099)],
                                ignore_invalid_second=True)[0]
        self.assertIsNone(ignored["second"])


class TestRenamedColumns(unittest.TestCase):
    """拼音字段全改后，各 parser/reader/writer 输出新列名。"""

    def test_ex_daily_reader_settlement(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "30#CUL8.day"
            raw = struct.pack("<IffffIIf", 20261127, 1., 2., 0.5, 1.5,
                              126498, 1091, 104330.0)
            p.write_bytes(raw)
            reader = TdxExHqDailyBarReader()
            df = reader.get_df(str(p))
            self.assertIn("settlement", df.columns)
            self.assertNotIn("jiesuan", df.columns)
            self.assertAlmostEqual(df["settlement"].iloc[0], 104330.0, places=1)

    def test_ex_daily_writer_settlement_roundtrip(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "30#CUL8.day"
            p.write_bytes(struct.pack("<IffffIIf", 20261127, 1., 2., 0.5, 1.5,
                                      126498, 1091, 104330.0))
            reader = TdxExHqDailyBarReader()
            df = reader.get_df(str(p))
            writer = TdxExHqDailyBarWriter()
            writer.write_df(df, str(p))
            out = reader.get_df(str(p))
            self.assertAlmostEqual(out["settlement"].iloc[0], 104330.0, places=1)

    def test_ex_quote_new_names(self):
        # 构造 136B quote 帧（前 10B 头 + 4B 跳过 + 136B 数据）
        body = bytearray(b"\x00" * 10 + b"\x00" * 4 + b"\x00" * 136)
        struct.pack_into("<B9s", body, 0, 30, b"CUL8".ljust(9, b"\x00"))
        # <5f 9I 5f 5I 5f 5I> = 34 值
        vals = (10., 11., 12., 9., 10.5, 100, 0, 200, 20,
                0, 80, 120, 0, 300) + (1.,) * 5 + (10,) * 5 + (1.,) * 5 + (10,) * 5
        struct.pack_into("<fffffIIIIIIIIIfffffIIIIIfffffIIIII", body, 14, *vals)
        rows = GetInstrumentQuote(_FakeClient()).parseResponse(bytes(body))
        r = rows[0]
        for new in ("vol", "cur_vol", "today_open", "open_interest", "inner_vol", "outer_vol"):
            self.assertIn(new, r, f"报价新列 {new} 缺失")
        for old in ("zongliang", "xianliang", "kaicang", "chicang", "neipan", "waipan"):
            self.assertNotIn(old, r, f"拼音列 {old} 未删除")

    def test_history_tick_new_names(self):
        rows = _parse_history(30, b"CUL8", [(570, 94530, 2, 2, 10005)])
        r = rows[0]
        self.assertIn("position_change", r)
        self.assertIn("position_label", r)
        self.assertNotIn("zengcang", r)
        self.assertNotIn("natrue_name", r)
        self.assertNotIn("nature_name", r)

    def test_xdxr_finance_output_keys_all_english(self):
        """xdxr/finance 全量改名防回退：输出 OrderedDict 键不得含拼音。
        数值正确性已由在线数据复审覆盖，此处守住列名不回退。"""
        import inspect
        old_pinyin = ("fenhong", "peigujia", "songzhuangu", "peigu", "suogu",
                      "panqianliutong", "panhouliutong", "qianzongguben", "houzongguben",
                      "fenshu", "xingquanjia", "liutongguben", "zongguben", "zongzichan",
                      "liudongfuzhai", "changqifuzhai", "zhuyinglirun", "jinglirun")
        for cls in (GetXdXrInfo, GetFinanceInfo):
            src = inspect.getsource(cls.parseResponse)
            # 只检查作为输出键的形如 ("xxx", ...) 的片段
            for old in old_pinyin:
                self.assertNotIn(f'("{old}"', src,
                                 f"{cls.__name__} 输出键仍含拼音 {old}")
        self.assertIn('("dividend"', inspect.getsource(GetXdXrInfo.parseResponse))
        self.assertIn('("float_shares"', inspect.getsource(GetFinanceInfo.parseResponse))


if __name__ == "__main__":
    unittest.main()
