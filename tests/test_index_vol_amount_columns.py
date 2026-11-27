# -*- coding: utf-8 -*-
"""指数分钟级 vol 语义错位改造的有牙测试（2026-11-27，方案 A 推广 #2-#7）。

铁律：指数在分钟级及以下数据面不给成交量，量字段位塞的是成交额。
- 已有正确 amount 列（K线/vipdoc）：指数分钟 vol=None，amount 保持。
- 无 amount 列（分时三处）：指数 vol=None + 新增 amount=原始量×倍率。
- 个股/ETF/日线/周月/快照：vol 是真量，一律不动。

本文件全部离线合成帧/临时文件，不依赖服务器。改造前应为红，改造后全绿。
运行：python -m pytest tests/test_index_vol_amount_columns.py -q
"""
import struct
import tempfile
import unittest
from pathlib import Path

from tdxpy.helper import get_volume
from tdxpy.parser.mac.mac_bars import MacBarsCmd
from tdxpy.parser.mac.mac_minute import MacMinuteCmd
from tdxpy.parser.std.get_history_minute_time_data import GetHistoryMinuteTimeData
from tdxpy.parser.std.get_index_bars import GetIndexBarsCmd
from tdxpy.parser.std.get_minute_time_data import GetMinuteTimeData
from tdxpy.reader.lc_min_bar_reader import TdxLCMinBarReader


class _FakeClient:
    pass


def _encode_varint(v):
    """get_price 逆运算（合成 varint 用）。"""
    sign = 0x40 if v < 0 else 0
    m = abs(v)
    out = bytearray([(m & 0x3F) | sign])
    m >>= 6
    while m:
        out[-1] |= 0x80
        out.append(m & 0x7F)
        m >>= 7
    return bytes(out)


def _std_kline_body(category, rows):
    """合成 std 0x052D 响应帧：2B count + 每根(4B datetime + 4×varint + u32 vol + u32 amount + HH)。"""
    body = bytearray(struct.pack("<H", len(rows)))
    for ymd_hhmm, o, c, h, l, vol_raw, amount_raw, up, down in rows:
        year, month, day, hour, minute = ymd_hhmm
        if category < 4 or category in (7, 8):
            # get_datetime 解码：month=(zip_day%2048)/100, day=(zip_day%2048)%100
            zip_day = ((year - 2004) << 11) | (month * 100 + day)
            body += struct.pack("<HH", zip_day, hour * 60 + minute)
        else:
            body += struct.pack("<I", year * 10000 + month * 100 + day)
        for pv in (o, c, h, l):
            body += _encode_varint(pv)
        body += struct.pack("<II", vol_raw, amount_raw)
        body += struct.pack("<HH", up, down)
    return bytes(body)


def _mac_response_header(market, code, category, count, start=0):
    """MAC 0x122E 响应帧 33B 头（fixture 实测）。"""
    h = bytearray(33)
    struct.pack_into("<H", h, 0, market)
    h[2:2 + len(code.encode("gbk"))] = code.encode("gbk")
    struct.pack_into("<H", h, 24, category)
    h[26] = 1
    struct.pack_into("<H", h, 27, count)
    struct.pack_into("<I", h, 29, start)
    return bytes(h)


def _mac_kline_body(market, code, category, rows):
    """合成 MAC 0x122E 响应帧：33B 头 + N×36B（II7f）。"""
    body = bytearray(_mac_response_header(market, code, category, len(rows)))
    for ymd, time_num, o, h, l, c, field5, vol, field7 in rows:
        body += struct.pack("<II7f", ymd, time_num, o, h, l, c, field5, vol, field7)
    return bytes(body)


def _mac_minute_body(market, code, vol_int):
    """合成 MAC 0x122D 响应帧：33B 头 + 2B 填充(count@33) + 18B 记录(HffIf)。

    实测 mac_122d_sh600000.bin：count 在 offset 33（不是 27），记录 18B。
    """
    h = bytearray(_mac_response_header(market, code, 10395, 0))
    h += struct.pack("<H", 1)  # count @33
    rec = struct.pack("<HffIf", 14 * 60 + 55, 3500.0, 3499.0, int(vol_int), 0.0)
    return bytes(h) + rec


# std K线合成帧的 vol_raw：get_volume 解码结果已知（非重言，单独断言解码值）
_VOL_RAW = 0x4B000000          # → 8388608.0
_AMOUNT_RAW = 0x4B000000       # db_vol 同用 get_volume 解码 → 8388608.0（避免 u32 越界）


class TestStdIndexBarsVolCleared(unittest.TestCase):
    """#2 std K线：指数分钟 vol=None、amount 保持；日线/个股防线。"""

    def _parse(self, category, vol_raw, amount_raw):
        cmd = GetIndexBarsCmd(_FakeClient())
        cmd.setParams(category, 1, "000001", 0, 1)
        body = _std_kline_body(category, [((2026, 11, 27, 14, 55), 100, 100, 100, 100,
                                           vol_raw, amount_raw, 0, 0)])
        return cmd.parseResponse(body)[0]

    def test_index_minute_vol_is_none_amount_kept(self):
        row = self._parse(0, _VOL_RAW, _AMOUNT_RAW)
        # 日期编码守门（复审 L1）：zip_day 若写错（如 month<<7），datetime 会解出 2026-14-35
        self.assertEqual(row["datetime"], "2026-11-27 14:55")
        self.assertIsNone(row["vol"], "指数分钟 vol 是成交额/100，必须清空")
        # amount 是 get_volume(db_vol_raw) 解码结果，改造只清 vol 不动 amount
        self.assertEqual(row["amount"], get_volume(_AMOUNT_RAW))

    def test_index_day_vol_preserved(self):
        row = self._parse(4, _VOL_RAW, _AMOUNT_RAW)
        self.assertEqual(row["vol"], get_volume(_VOL_RAW), "指数日线 vol 是真量，禁止清空")


class TestMacIndexBarsVolCleared(unittest.TestCase):
    """#3 MAC K线：指数分钟 vol=None、amount 保持；个股/日线不动。"""

    def _parse(self, market, code, category, field5, vol):
        cmd = MacBarsCmd(_FakeClient())
        cmd.setParams(market, code, category, 0, 1)
        body = _mac_kline_body(market, code, category,
                               [(20261127, 14 * 3600 + 55 * 60, 3500, 3510, 3490, 3505,
                                 field5, vol, 0)])
        return cmd.parseResponse(body)[0]

    def test_index_minute_vol_is_none_amount_kept(self):
        row = self._parse(1, "000001", 0, 17455933440.0, 174559312.0)
        self.assertEqual(row["asset_class"], "index")
        self.assertIsNone(row["vol"])
        self.assertEqual(row["amount"], 17455933440.0)

    def test_stock_minute_vol_preserved(self):
        row = self._parse(1, "600000", 0, 25894436.0, 2452600.0)
        self.assertEqual(row["asset_class"], "stock")
        self.assertEqual(row["vol"], 2452600.0)
        self.assertEqual(row["amount"], 25894436.0)

    def test_index_day_vol_preserved(self):
        row = self._parse(1, "000001", 4, 929777254400.0, 634626944.0)
        self.assertEqual(row["vol"], 634626944.0)

    def test_index_399_minute_vol_is_none(self):
        """边界：深市 399 前缀指数（asset_class=index）分钟也须清空。"""
        row = self._parse(0, "399001", 0, 22891331584.0, 228913296.0)
        self.assertEqual(row["asset_class"], "index")
        self.assertIsNone(row["vol"])


class TestMacMinuteAmountAdded(unittest.TestCase):
    """#4 MAC 分时：指数 vol=None + 新增 amount=vol×100；个股 vol 保留、amount=None。"""

    def _parse(self, market, code, vol):
        cmd = MacMinuteCmd(_FakeClient())
        cmd.setParams(market, code)
        return cmd.parseResponse(_mac_minute_body(market, code, vol))[0]

    def test_index_vol_none_amount_vol_times_100(self):
        row = self._parse(1, "000001", 244638050)
        self.assertEqual(row["asset_class"], "index")
        self.assertIsNone(row["vol"])
        self.assertEqual(row["amount"], 24463805000.0)

    def test_stock_vol_preserved_amount_none(self):
        row = self._parse(1, "600000", 15377)
        self.assertEqual(row["vol"], 15377)
        self.assertIsNone(row["amount"])

    def test_index_399_vol_none(self):
        row = self._parse(0, "399001", 228913296)
        self.assertIsNone(row["vol"])
        self.assertEqual(row["amount"], 22891329600.0)


class TestStdMinuteAmountAdded(unittest.TestCase):
    """#5/#6 std 当日/历史分时：指数 vol=None + 新增 amount=vol×10000。"""

    def _index_body(self, trips=((100, 0, 92797708), (5, 0, 1), (-8, 0, 2))):
        body = bytearray(30)
        struct.pack_into("<H", body, 0, len(trips))
        for p, r, v in trips:
            body += _encode_varint(p) + _encode_varint(r) + _encode_varint(v)
        return bytes(body)

    def test_current_index_vol_none_amount_vol_times_10000(self):
        p = GetMinuteTimeData(_FakeClient())
        p.setParams(1, "000001")
        rows = p.parseResponse(self._index_body())
        self.assertTrue(p.index_like)
        self.assertTrue(all(r["vol"] is None for r in rows))
        self.assertEqual(rows[0]["amount"], 92797708 * 10000)

    def test_current_index_399_vol_none(self):
        p = GetMinuteTimeData(_FakeClient())
        p.setParams(0, "399001")
        rows = p.parseResponse(self._index_body())
        self.assertTrue(p.index_like)
        self.assertIsNone(rows[0]["vol"])
        self.assertEqual(rows[0]["amount"], 92797708 * 10000)

    def test_stock_current_vol_preserved_amount_none(self):
        body = (Path(__file__).parent / "fixtures" / "minute_051d_sh601919.bin").read_bytes()
        p = GetMinuteTimeData(_FakeClient())
        p.setParams(1, "601919")
        rows = p.parseResponse(body)
        self.assertIsInstance(rows[0]["vol"], int)
        self.assertIsNone(rows[0]["amount"])

    def test_history_index_amount_vol_times_10000(self):
        p = GetHistoryMinuteTimeData(_FakeClient())
        p.setParams(1, "000001", 20261127)
        body = bytearray(6)
        struct.pack_into("<H", body, 0, 1)
        body += _encode_varint(100) + _encode_varint(0) + _encode_varint(92797708)
        rows = p.parseResponse(bytes(body))
        self.assertIsNone(rows[0]["vol"])
        self.assertEqual(rows[0]["amount"], 92797708 * 10000)

    def test_current_index_899_vol_none(self):
        p = GetMinuteTimeData(_FakeClient())
        p.setParams(2, "899001")
        rows = p.parseResponse(self._index_body())
        self.assertTrue(p.index_like, "北交所 899 须判为指数")
        self.assertIsNone(rows[0]["vol"])
        self.assertEqual(rows[0]["amount"], 92797708 * 10000)

    def test_history_stock_vol_preserved_amount_none(self):
        """#6 历史分时个股防线：vol 保留、amount=None。"""
        p = GetHistoryMinuteTimeData(_FakeClient())
        p.setParams(1, "600000", 20261127)
        body = bytearray(6)
        struct.pack_into("<H", body, 0, 1)
        body += _encode_varint(100) + _encode_varint(0) + _encode_varint(15377)
        rows = p.parseResponse(bytes(body))
        self.assertEqual(rows[0]["vol"], 15377)
        self.assertIsNone(rows[0]["amount"])


class TestVipdocIndexMinVolumeCleared(unittest.TestCase):
    """#7 vipdoc lc_min_bar_reader：指数 volume=None、amount 保持 row[6]。"""

    def _write_lc5(self, path, vol):
        date_raw = ((2026 - 2004) << 11) | (11 << 7) | 27
        rec = struct.pack("<HHfffffII", date_raw, 14 * 60 + 55,
                          3500.0, 3510.0, 3490.0, 3505.0, 18377779200.0, vol, 0)
        Path(path).write_bytes(rec)

    def _make_lc5(self, d, market_dir, code, vol):
        fp = Path(d) / market_dir / f"{code}.lc5"
        fp.parent.mkdir(parents=True, exist_ok=True)
        self._write_lc5(fp, vol)
        return fp

    def test_index_lc5_volume_none_amount_kept(self):
        with tempfile.TemporaryDirectory() as d:
            fp = self._make_lc5(d, "sh/minline", "000001", 183777778)
            rows = TdxLCMinBarReader().parse_data_by_file(str(fp), market="stock")
            self.assertIsNone(rows[0]["vol"], "指数 .lc5 volume 是金额/100，必须清空")
            self.assertEqual(rows[0]["amount"], 18377779200.0)

    def test_index_lc5_with_market_prefix_filename(self):
        """真实 vipdoc 文件名带市场前缀（sh000001.lc5）——剥离前缀后仍须清空 volume。

        四路复审数据路抓出的静默错数据：前缀文件名 code[:2]='sh' 漏判指数。
        """
        with tempfile.TemporaryDirectory() as d:
            fp = Path(d) / "sh" / "fzline" / "sh000001.lc5"
            fp.parent.mkdir(parents=True, exist_ok=True)
            self._write_lc5(fp, 183777778)
            rows = TdxLCMinBarReader().parse_data_by_file(str(fp), market="stock")
            self.assertIsNone(rows[0]["vol"], "sh000001.lc5 是指数，volume 必须清空")
            self.assertEqual(rows[0]["amount"], 18377779200.0)

    def test_stock_lc5_with_market_prefix_filename_preserved(self):
        """个股前缀文件名 sh600000.lc5 的 volume 保留（防线）。"""
        with tempfile.TemporaryDirectory() as d:
            fp = Path(d) / "sh" / "minline" / "sh600000.lc5"
            fp.parent.mkdir(parents=True, exist_ok=True)
            self._write_lc5(fp, 7987300)
            rows = TdxLCMinBarReader().parse_data_by_file(str(fp), market="stock")
            self.assertEqual(rows[0]["vol"], 7987300)

    def test_stock_lc5_volume_preserved(self):
        with tempfile.TemporaryDirectory() as d:
            fp = self._make_lc5(d, "sh/minline", "600000", 7987300)
            rows = TdxLCMinBarReader().parse_data_by_file(str(fp), market="stock")
            self.assertEqual(rows[0]["vol"], 7987300)

    def test_sz_000001_stock_not_misjudged_as_index(self):
        """防线：深市 000001=平安银行（个股），不能因 000 前缀误判为指数。"""
        with tempfile.TemporaryDirectory() as d:
            fp = self._make_lc5(d, "sz/minline", "000001", 7987300)
            rows = TdxLCMinBarReader().parse_data_by_file(str(fp), market="stock")
            self.assertEqual(rows[0]["vol"], 7987300, "sz.000001 是个股，volume 必须保留")

    def test_index_399_lc5_volume_none(self):
        with tempfile.TemporaryDirectory() as d:
            fp = self._make_lc5(d, "sz/minline", "399001", 183777778)
            rows = TdxLCMinBarReader().parse_data_by_file(str(fp), market="stock")
            self.assertIsNone(rows[0]["vol"])

    def test_index_899_lc5_volume_none(self):
        with tempfile.TemporaryDirectory() as d:
            fp = self._make_lc5(d, "bj/minline", "899001", 183777778)
            rows = TdxLCMinBarReader().parse_data_by_file(str(fp), market="stock")
            self.assertIsNone(rows[0]["vol"])

    def test_sz_899_not_treated_as_index(self):
        """L3 守门：899 只在 BJ 市场是指数段；sz 目录的 899 代码须保留 volume。

        真实市场无 sz.899xxx，此用例防的是「把 sz+899 判定加回去」的回归——
        加回去后该用例会红（volume 被错清 None）。
        """
        with tempfile.TemporaryDirectory() as d:
            fp = self._make_lc5(d, "sz/minline", "899001", 183777778)
            rows = TdxLCMinBarReader().parse_data_by_file(str(fp), market="stock")
            self.assertEqual(rows[0]["vol"], 183777778)

    def test_index_code_without_market_dir_raises(self):
        """M1 fail-closed：指数段代码路径无市场目录须报错，不能静默把金额当成交量。"""
        with tempfile.TemporaryDirectory() as d:
            fp = Path(d) / "000001.lc5"  # 无 sh/sz/bj 目录
            self._write_lc5(fp, 183777778)
            with self.assertRaises(ValueError) as ctx:
                TdxLCMinBarReader().parse_data_by_file(str(fp), market="stock")
            self.assertIn("市场目录", str(ctx.exception))

    def test_stock_code_without_market_dir_ok(self):
        """非指数段代码无目录仍可读（fail-closed 只针对指数段）。"""
        with tempfile.TemporaryDirectory() as d:
            fp = Path(d) / "600000.lc5"
            self._write_lc5(fp, 7987300)
            rows = TdxLCMinBarReader().parse_data_by_file(str(fp), market="stock")
            self.assertEqual(rows[0]["vol"], 7987300)

    def test_futures_lc5_volume_preserved(self):
        """防线：期货模式不受指数判定影响。"""
        with tempfile.TemporaryDirectory() as d:
            fp = self._make_lc5(d, "ds/minline", "000001", 183777778)
            rows = TdxLCMinBarReader().parse_data_by_file(str(fp), market="futures")
            self.assertEqual(rows[0]["vol"], 183777778)


if __name__ == "__main__":
    unittest.main()
