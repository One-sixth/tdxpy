# -*- coding: utf-8 -*-
"""vipdoc 文件编解码契约测试（2026-12-01，层 A：纯离线 codec/parser 覆盖）。

背景：reader/writer 覆盖率低（writer 是面向用户的写盘 API，出错=静默写坏文件；
parser 是纯字节解析，偏移算错=静默错数据）。本文件用 **roundtrip（写→读→值）**
+ **黄金字节布局** + **边界/非法分支** 把对称性与解析正确性锁死，不逐行 mock。

覆盖：
  1. TdxDailyBarWriter ↔ TdxDailyBarReader：写→读→OHLC/amount/volume 往返；append 乱序拒绝。
  2. TdxLCMinBarWriter ↔ TdxLCMinBarReader：stock + futures 双模式往返；非法 market 拒绝。
  3. TdxDailyBarReader.get_security_type：号段→类型 + 未登记段 raise。
  4. GetSecurityList.parseResponse：29B 记录字节布局 golden（code/name GBK/decimal_point/pre_close）。
  5. BlockReader.get_data：384B 头 + FLAT/GROUP 两模式。
  6. GetBlockInfoMeta / GetBlockInfo.parseResponse。

运行：python -m pytest tests/test_vipdoc_codec.py -q
"""
import struct
import tempfile
import unittest
from pathlib import Path

import pandas as pd

from tdxpy.parser.std.get_block_info import GetBlockInfo, GetBlockInfoMeta
from tdxpy.parser.std.get_security_list import GetSecurityList
from tdxpy.parser.std.get_block_info import get_and_parse_block_info
from tdxpy.reader.block_reader import BlockReader, BlockReader_TYPE_FLAT, BlockReader_TYPE_GROUP, CustomerBlockReader
from tdxpy.reader.daily_bar_reader import TdxDailyBarReader
from tdxpy.reader.lc_min_bar_reader import TdxLCMinBarReader
from tdxpy.writer.daily_bar_writer import TdxDailyBarWriter
from tdxpy.writer.exhq_daily_bar_writer import TdxExHqDailyBarWriter
from tdxpy.writer.lc_min_bar_writer import TdxLCMinBarWriter


def _daily_df():
    idx = pd.to_datetime(["2026-01-05", "2026-01-06"])
    return pd.DataFrame(
        {
            "open": [10.11, 10.25],
            "high": [10.55, 10.80],
            "low": [10.00, 10.20],
            "close": [10.37, 10.60],
            "amount": [1234500.0, 2345600.0],  # f32 可精确表示（整数 < 2^24）
            "vol": [12345, 23456],          # 手
        },
        index=idx,
    )


class TestDailyRoundTrip(unittest.TestCase):
    """TdxDailyBarWriter ↔ TdxDailyBarReader 往返 + append 边界。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_raw_roundtrip(self):
        path = self.dir / "sh600000.day"
        n = TdxDailyBarWriter().write_df(_daily_df(), str(path))
        self.assertEqual(n, 2)
        # 32 字节/条
        self.assertEqual(path.stat().st_size, 64)

        rows = list(TdxDailyBarReader().parse_data_by_file(str(path)))
        self.assertEqual(len(rows), 2)
        # <IIIIIfII>：date, o*100, h*100, l*100, c*100, amount(f32), vol*100, rsv
        r = rows[0]
        self.assertEqual(r[0], 20260105)
        self.assertEqual((r[1], r[2], r[3], r[4]), (1011, 1055, 1000, 1037))
        self.assertAlmostEqual(r[5], 1234500.0, places=1)
        self.assertEqual(r[6], 1234500)  # 12345 手 ×100 = 股
        self.assertEqual(r[7], 0)        # rsv 写 0

    def test_get_df_roundtrip_with_coefficient(self):
        path = self.dir / "sh600000.day"
        TdxDailyBarWriter().write_df(_daily_df(), str(path))
        df = TdxDailyBarReader().get_df_by_file(str(path))
        self.assertEqual(len(df), 2)
        self.assertAlmostEqual(df.iloc[0]["open"], 10.11, places=2)
        self.assertAlmostEqual(df.iloc[0]["close"], 10.37, places=2)
        self.assertAlmostEqual(df.iloc[0]["amount"], 1234500.0, delta=1.0)
        self.assertAlmostEqual(df.iloc[0]["vol"], 12345.0, places=3)  # 股 ×0.01 还原手

    def test_append_ok_and_out_of_order_rejected(self):
        path = self.dir / "sh600000.day"
        df1 = _daily_df().iloc[:1]
        TdxDailyBarWriter().write_df(df1, str(path))
        # 追加更晚日期 → OK
        df2 = _daily_df().iloc[1:]
        TdxDailyBarWriter().write_df(df2, str(path), append=True)
        self.assertEqual(path.stat().st_size, 64)
        # 追加 <= 最后日期 → raise（拒绝乱序）
        with self.assertRaises(ValueError):
            TdxDailyBarWriter().write_df(_daily_df().iloc[:1], str(path), append=True)


def _lc_stock_df():
    idx = pd.to_datetime(["2026-01-05 09:35", "2026-01-05 09:40"])
    return pd.DataFrame(
        {
            "open": [10.5, 10.75],
            "high": [11.0, 10.9],
            "low": [10.25, 10.6],
            "close": [10.75, 10.8],
            "amount": [1234560.0, 2345670.0],  # f32 精确（< 2^24 整数）
            "vol": [1234, 2345],
        },
        index=idx,
    )


class TestLCMinRoundTrip(unittest.TestCase):
    """TdxLCMinBarWriter ↔ TdxLCMinBarReader 双模式往返 + 参数校验。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_stock_roundtrip(self):
        path = self.dir / "sh600000.lc1"
        n = TdxLCMinBarWriter(market="stock").write_df(_lc_stock_df(), str(path))
        self.assertEqual(n, 2)
        self.assertEqual(path.stat().st_size, 64)
        # 独立字节锚（手算常量，防 writer/reader epoch 一起错）：首记录前 4 字节 = date_u16+time_u16
        d16, t16 = struct.unpack("<HH", path.read_bytes()[:4])
        self.assertEqual((d16, t16), ((2026 - 2004) * 2048 + 100 + 5, 9 * 60 + 35))  # (45161, 575)
        rows = list(TdxLCMinBarReader(market="stock").parse_data_by_file(str(path)))
        r = rows[0]
        # 日期编码 (y-2004)*2048+m*100+d；时间 h*60+m —— reader 已解成语义字段
        self.assertEqual((r["year"], r["month"], r["day"], r["hour"], r["minute"]), (2026, 1, 5, 9, 35))
        self.assertEqual((r["open"], r["high"], r["low"], r["close"]), (10.5, 11.0, 10.25, 10.75))
        self.assertAlmostEqual(r["amount"], 1234560.0, delta=1.0)  # amount f32
        self.assertEqual(r["vol"], 1234)                        # volume
        # sh600000 非指数段 → volume 保留（不被方案 A 清 None）
        self.assertIsNotNone(r["vol"])

    def test_futures_roundtrip(self):
        df = _lc_stock_df().copy()
        df = df.drop(columns=["amount"]).assign(vol_in_stock=[5678, 6789])
        path = self.dir / "ds/CUL8.lc1"
        TdxLCMinBarWriter(market="futures").write_df(df, str(path))
        rows = list(TdxLCMinBarReader(market="futures").parse_data_by_file(str(path)))
        r = rows[0]
        self.assertEqual(r["vol_in_stock"], 5678)  # 20~23 = 持仓量 u32
        self.assertEqual(r["vol"], 1234)

    def test_invalid_market_rejected(self):
        with self.assertRaises(ValueError):
            TdxLCMinBarWriter(market="bogus")

    def test_append_out_of_order_rejected(self):
        path = self.dir / "sh600000.lc1"
        df = _lc_stock_df()
        TdxLCMinBarWriter().write_df(df.iloc[:1], str(path))
        with self.assertRaises(ValueError):
            TdxLCMinBarWriter().write_df(df.iloc[:1], str(path), append=True)


class TestSecurityType(unittest.TestCase):
    """get_security_type 号段映射 + 未登记段 fail-closed。"""

    def test_known_segments(self):
        r = TdxDailyBarReader()
        self.assertEqual(r.get_security_type("sh600000.day"), "SH_A_STOCK")
        self.assertEqual(r.get_security_type("sh000001.day"), "SH_INDEX")
        self.assertEqual(r.get_security_type("sh510300.day"), "SH_FUND")
        self.assertEqual(r.get_security_type("sz000001.day"), "SZ_A_STOCK")
        self.assertEqual(r.get_security_type("sz399001.day"), "SZ_INDEX")
        self.assertEqual(r.get_security_type("bj920992.day"), "BJ_STOCK")

    def test_unknown_raises(self):
        with self.assertRaises(NotImplementedError):
            TdxDailyBarReader().get_security_type("zz123456.day")

    def test_all_segments_table(self):
        """全号段 → 类型表（数据正确性护栏；缺一段即价格/成交量错量级）。"""
        r = TdxDailyBarReader()
        table = {
            "sh600000": "SH_A_STOCK", "sh900901": "SH_B_STOCK", "sh000001": "SH_INDEX",
            "sh510300": "SH_FUND", "sh360001": "SH_PREFERRED",
            "sh019547": "SH_BOND", "sh009001": "SH_BOND", "sh754163": "SH_BOND",
            "sz000001": "SZ_A_STOCK", "sz200001": "SZ_B_STOCK", "sz399001": "SZ_INDEX",
            "sz150001": "SZ_FUND", "sz160001": "SZ_FUND", "sz180101": "SZ_FUND",
            "sz140001": "SZ_PREFERRED", "sz143001": "SZ_BOND", "sz148001": "SZ_BOND", "sz110090": "SZ_BOND",
            "bj920992": "BJ_STOCK", "bj830001": "BJ_STOCK", "bj810001": "BJ_BOND",
            "bj820001": "BJ_PREFERRED", "bj899050": "BJ_INDEX",
        }
        for code, expect in table.items():
            self.assertEqual(r.get_security_type(f"{code}.day"), expect, f"{code} 号段映射")

    def test_bond_coefficient_not_x10_regression(self):
        """回归锁：债券系数必须是 0.0001（曾残留 0.001 致离线读债券价格 ×10）。"""
        coef = TdxDailyBarReader.SECURITY_COEFFICIENT
        for seg in ("SH_BOND", "SZ_BOND", "BJ_BOND"):
            self.assertEqual(coef[seg][0], 0.0001, f"{seg} 价格系数须为 0.0001")


class TestSecurityListParser(unittest.TestCase):
    """GetSecurityList.parseResponse 29B 记录布局 golden。"""

    def _record(self, code, volunit, name_gbk, dp, pre_close_raw):
        return struct.pack("<6sH8s4sBI4s", code, volunit, name_gbk, b"\x00" * 4, dp, pre_close_raw, b"\x00" * 4)

    def test_parse_golden(self):
        name = "创业板".encode("gbk").ljust(8, b"\x00")  # 定长 8 字节 GBK，尾 \x00 填充
        body = struct.pack("<H", 2) + self._record(b"600000", 100, name, 2, 0) + self._record(
            b"000001", 100, "平安银行".encode("gbk").ljust(8, b"\x00"), 2, 0
        )
        rows = GetSecurityList(client=None).parseResponse(body)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["code"], "600000")
        self.assertEqual(rows[0]["name"], "创业板")
        self.assertEqual(rows[0]["decimal_point"], 2)
        self.assertEqual(rows[0]["volunit"], 100)
        self.assertEqual(rows[0]["pre_close"], 0.0)  # get_volume(0)=0.0 特判
        self.assertEqual(rows[1]["name"], "平安银行")


class TestBlockReader(unittest.TestCase):
    """BlockReader.get_data：384B 头 + FLAT/GROUP。"""

    @staticmethod
    def _build(blocks):
        """blocks: [(name_gbk_bytes<=9, block_type, [code...]), ...]"""
        data = bytearray(384)  # 头
        data += struct.pack("<H", len(blocks))
        for name_raw, btype, codes in blocks:
            data += name_raw.ljust(9, b"\x00")
            data += struct.pack("<HH", len(codes), btype)
            begin = len(data)
            for c in codes:
                data += c.encode("utf-8").ljust(7, b"\x00")
            # 每条板块记录按 2800 字节对齐（begin + 2800）
            data += b"\x00" * (begin + 2800 - len(data))
        return data  # 返回 bytearray（BlockReader.get_data 用 type(name) is bytearray 判定）

    def test_flat_mode(self):
        raw = self._build([("板块A".encode("gbk"), 1, ["600000", "000001"]), ("板块B".encode("gbk"), 2, ["300750"])])
        rows = BlockReader.get_data(raw, BlockReader_TYPE_FLAT)
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0]["blockname"], "板块A")
        self.assertEqual(rows[0]["block_type"], 1)
        self.assertEqual(rows[0]["code_index"], 0)
        self.assertEqual(rows[0]["code"], "600000")
        self.assertEqual(rows[2]["blockname"], "板块B")
        self.assertEqual(rows[2]["code"], "300750")

    def test_group_mode(self):
        raw = self._build([("板块A".encode("gbk"), 1, ["600000", "000001"])])
        rows = BlockReader.get_data(raw, BlockReader_TYPE_GROUP)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["stock_count"], 2)
        self.assertEqual(rows[0]["code_list"], "600000,000001")


class TestExhqDailyWriter(unittest.TestCase):
    """TdxExHqDailyBarWriter._encode_row 分型 + append 边界（期货/指数两种写回）。"""

    def test_futures_row(self):
        import datetime as _dt
        w = TdxExHqDailyBarWriter()
        row = w._encode_row(_dt.datetime(2026, 1, 5), 10.5, 11.0, 10.0, 10.75,
                            vol_in_stock=214551, vol=1000, settlement=10.6)
        # <IffffIIf>：date, o,h,l,c, vol_in_stock(u32), volume(u32), settlement(f32)
        self.assertEqual(row[0], 20260105)
        self.assertEqual((row[1], row[2], row[3], row[4]), (10.5, 11.0, 10.0, 10.75))
        self.assertEqual(row[5], 214551)   # 期货 b20-23 = 持仓量
        self.assertEqual(row[6], 1000)
        self.assertAlmostEqual(row[7], 10.6, places=4)

    def test_index_row_amount_reverse(self):
        import datetime as _dt
        w = TdxExHqDailyBarWriter()
        amount = 98008800000.0
        row = w._encode_row(_dt.datetime(2026, 1, 5), 1.0, 1.0, 1.0, 1.0,
                            vol_in_stock=None, vol=0, settlement=None, amount=amount)
        # 独立位型锚：amount/1e6=9.80088e7 的 f32 位恒为 0x47BF6C66（外部工具可得，
        # 不从被测表达式反推——把 /1e6 改成 /1e8 会使本断言失败）。
        self.assertEqual(row[5], 0x47BF6C66)
        # 往返契约：b20 → f32 → ×1e6 应还原 amount（f32 相对精度内），这才是真往返验证。
        decoded_yuan = struct.unpack("<f", struct.pack("<I", row[5]))[0] * 1e6
        self.assertLess(abs(decoded_yuan - amount) / amount, 1e-5)
        self.assertEqual(row[7], 0.0)          # settlement=None 写 0.0

    def test_index_row_missing_amount_raises(self):
        import datetime as _dt
        with self.assertRaises(ValueError):
            TdxExHqDailyBarWriter()._encode_row(
                _dt.datetime(2026, 1, 5), 1.0, 1.0, 1.0, 1.0,
                vol_in_stock=None, vol=0, settlement=None, amount=None)

    def test_append_out_of_order_rejected(self):
        df = pd.DataFrame(
            {"open": [1.0], "high": [1.0], "low": [1.0], "close": [1.0],
             "vol_in_stock": [100], "vol": [200], "settlement": [1.0]},
            index=pd.to_datetime(["2026-01-05"]),
        )
        with tempfile.TemporaryDirectory() as d:
            path = str(Path(d) / "27#HSI.day")
            TdxExHqDailyBarWriter().write_df(df, path)
            with self.assertRaises(ValueError):
                TdxExHqDailyBarWriter().write_df(df, path, append=True)  # 同日 <= 最后 → raise


class TestBlockInfoParser(unittest.TestCase):
    """GetBlockInfoMeta / GetBlockInfo.parseResponse（简单切片/解包）。"""

    def test_meta_parse(self):
        body = struct.pack("<I1s32s1s", 4096, b"\x00", b"h" * 32, b"\x00")
        out = GetBlockInfoMeta(client=None).parseResponse(body)
        self.assertEqual(out["size"], 4096)
        self.assertEqual(out["hash_value"], b"h" * 32)

    def test_info_parse_strips_4_prefix(self):
        body = b"\x00\x00\x00\x00" + b"PAYLOAD"
        out = GetBlockInfo(client=None).parseResponse(body)
        self.assertEqual(out, b"PAYLOAD")


class TestCustomerBlockReader(unittest.TestCase):
    """CustomerBlockReader：自定义板块文件夹（blocknew.cfg + .blk）。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        # blocknew.cfg：每条 120B = n1(50) + n2(70)，GBK 尾 \x00 填充
        cfg = "板块A".encode("gbk").ljust(50, b"\x00") + b"BK1".ljust(70, b"\x00")
        (self.dir / "blocknew.cfg").write_bytes(cfg)
        # .blk：每行 code 首字符为市场位（code[1:] 剥掉）
        (self.dir / "BK1.blk").write_text("0600000\n1000001\n", encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def test_flat_mode(self):
        rows = CustomerBlockReader.get_data(str(self.dir), BlockReader_TYPE_FLAT)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["blockname"], "板块A")
        self.assertEqual(rows[0]["block_type"], "BK1")
        self.assertEqual(rows[0]["code_index"], 0)
        self.assertEqual(rows[0]["code"], "600000")
        self.assertEqual(rows[1]["code"], "000001")

    def test_group_mode(self):
        rows = CustomerBlockReader.get_data(str(self.dir), BlockReader_TYPE_GROUP)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["stock_count"], 2)
        self.assertEqual(rows[0]["code_list"], "600000,000001")

    def test_not_a_directory_raises(self):
        with self.assertRaises(Exception) as ctx:
            CustomerBlockReader.get_data(str(self.dir / "nope"), BlockReader_TYPE_FLAT)
        self.assertIn("directory", str(ctx.exception))  # 收窄：必须是"非目录"而非任意异常

    def test_missing_cfg_raises(self):
        empty = self.dir / "empty"
        empty.mkdir()
        with self.assertRaises(Exception) as ctx:
            CustomerBlockReader.get_data(str(empty), BlockReader_TYPE_FLAT)
        self.assertIn("not exists", str(ctx.exception))  # 收窄：缺 blocknew.cfg

    def test_missing_blk_raises(self):
        d = self.dir / "d2"
        d.mkdir()
        (d / "blocknew.cfg").write_bytes("板块B".encode("gbk").ljust(50, b"\x00") + b"MISSING".ljust(70, b"\x00"))
        with self.assertRaises(Exception) as ctx:
            CustomerBlockReader.get_data(str(d), BlockReader_TYPE_FLAT)
        self.assertIn("not exists", str(ctx.exception))  # 收窄：缺 .blk


class TestGetAndParseBlockInfo(unittest.TestCase):
    """get_and_parse_block_info：分块拉取 + BlockReader 解析 + 异常降级。"""

    @staticmethod
    def _valid_block_bytes():
        data = bytearray(384)
        data += struct.pack("<H", 1)
        data += "板块A".encode("gbk").ljust(9, b"\x00")
        data += struct.pack("<HH", 1, 1)
        begin = len(data)
        data += b"600000".ljust(7, b"\x00")
        data += b"\x00" * (begin + 2800 - len(data))
        return bytes(data)

    def test_chunked_fetch_and_parse(self):
        payload = self._valid_block_bytes()
        one_chunk = 0x7530

        class FakeClient:
            def get_block_info_meta(self, block_file):
                return {"size": len(payload)}

            def get_block_info(self, block_file, start, size):
                return payload[start:start + one_chunk]

        rows = get_and_parse_block_info(FakeClient(), "test")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["blockname"], "板块A")
        self.assertEqual(rows[0]["code"], "600000")

    def test_meta_failure_returns_none(self):
        class BadClient:
            def get_block_info_meta(self, block_file):
                raise RuntimeError("boom")

        self.assertIsNone(get_and_parse_block_info(BadClient(), "test"))


if __name__ == "__main__":
    unittest.main()
