# -*- coding: utf-8 -*-
"""盘口指数字段语义错位改造有牙测试（2026-11-27）。

指数：bid_vol1/ask_vol1=涨跌家数 → 清空原列 + 新增 up_count/down_count；
      其余档位量/价、cur_vol 无效 → 清空 None；个股/ETF 全字段保留。
"""
import struct
import unittest

from tdxpy.parser.std.get_security_quotes import GetSecurityQuotesCmd


class _FakeClient:
    pass


def _varint(v):
    sign = 0x40 if v < 0 else 0
    m = abs(v)
    out = bytearray([(m & 0x3F) | sign])
    m >>= 6
    while m:
        out[-1] |= 0x80
        out.append(m & 0x7F)
        m >>= 7
    return bytes(out)


def _quotes_body(stocks):
    """合成 0x053E：每只 = 9B 头 + 30 个 varint + 4B amount_raw + 2B + 4B。"""
    # parser: pos+=2(skip) + count@2:4 + pos+=2 → 记录从 offset 4 开始
    body = bytearray(struct.pack("<HH", 0, len(stocks)))
    for market, code, fields in stocks:
        body += struct.pack("<B6sH", market, code.encode("utf-8").ljust(6, b"\x00")[:6], 1)
        # parser 读取顺序（30 个 get_price + 1 个 u32 amount + 2B + 4B）
        for key in ("price", "last_close_diff", "open_diff", "high_diff", "low_diff",
                    "reversed_bytes0", "reversed_bytes1", "vol", "cur_vol"):
            body += _varint(fields.get(key, 0))
        body += struct.pack("<I", fields.get("amount_raw", 0))
        for key in ("s_vol", "b_vol", "reversed_bytes2", "reversed_bytes3",
                    "bid1", "ask1", "bid_vol1", "ask_vol1",
                    "bid2", "ask2", "bid_vol2", "ask_vol2",
                    "bid3", "ask3", "bid_vol3", "ask_vol3",
                    "bid4", "ask4", "bid_vol4", "ask_vol4",
                    "bid5", "ask5", "bid_vol5", "ask_vol5",
                    "reversed_bytes5", "reversed_bytes6", "reversed_bytes7", "reversed_bytes8"):
            body += _varint(fields.get(key, 0))
        body += struct.pack("<H", 0)       # reversed_bytes4
        body += struct.pack("<hH", 0, 1)   # reversed_bytes9, active2
    return bytes(body)


class TestQuoteIndexFieldsCleared(unittest.TestCase):
    """0x053E：指数行错标字段清空 + up_count/down_count；个股保留。"""

    def _parse(self, market, code, fields):
        cmd = GetSecurityQuotesCmd(_FakeClient())
        cmd.setParams([(market, code)])
        return cmd.parseResponse(_quotes_body([(market, code, fields)]))[0]

    def _index_fields(self):
        return {
            "price": 360649, "last_close_diff": 0, "open_diff": 0,
            "high_diff": 0, "low_diff": 0, "vol": 634626966, "cur_vol": 0,
            "amount_raw": 0x4B000000,
            "bid_vol1": 2227, "ask_vol1": 118,
            "bid_vol2": 220, "ask_vol2": 0, "bid_vol3": 1043, "ask_vol3": 677,
            "bid1": 493989, "ask1": 493990,
        }

    def test_index_bid_vol1_cleared_and_up_count_added(self):
        row = self._parse(1, "000001", self._index_fields())
        self.assertIsNone(row["bid_vol1"], "指数 bid_vol1 实为上涨家数，必须清空")
        self.assertIsNone(row["ask_vol1"], "指数 ask_vol1 实为下跌家数，必须清空")
        self.assertEqual(row["up_count"], 2227)
        self.assertEqual(row["down_count"], 118)

    def test_index_other_levels_cleared(self):
        row = self._parse(1, "000001", self._index_fields())
        for key in ("bid_vol2", "ask_vol2", "bid_vol3", "ask_vol3",
                    "bid1", "ask1", "cur_vol"):
            self.assertIsNone(row[key], f"指数 {key} 无效，必须清空")

    def test_index_vol_amount_preserved(self):
        row = self._parse(1, "000001", self._index_fields())
        # vol/amount/s_vol/b_vol 是真量/真额，不动
        self.assertEqual(row["vol"], 634626966)
        self.assertIsNotNone(row["amount"])

    def test_reversed_bytes4_is_scalar(self):
        """reversed_bytes4 必须是标量 int，不是 struct.unpack 的 tuple（2026-11-30 bug 修复）。"""
        row = self._parse(1, "600000", {})
        self.assertIsInstance(row["reversed_bytes4"], int,
                              f"reversed_bytes4 应为标量 int，实为 {type(row['reversed_bytes4'])}")
        self.assertEqual(row["reversed_bytes4"], 0)  # 构造值

    def test_reversed_bytes3_cleared_for_fund_and_bond(self):
        """reversed_bytes3=开盘金额/100 仅个股成立；ETF/债券误套模板 → 清 None。

        铁证（2026-11-30 盘中）：ETF 510300 rb3=0 但当日成交117亿（开盘额不可能0）；
        债券 019547 rb3=90 异常。个股 600000 rb3=46500、000001=294161 量级合理。
        """
        for market, code in [(1, "510300"), (0, "159915"), (1, "019547"), (1, "113692")]:
            row = self._parse(market, code, {"reversed_bytes3": 12345})
            self.assertIsNone(row["reversed_bytes3"],
                              f"{code} 非个股 rb3 应清 None，实得 {row['reversed_bytes3']}")

    def test_reversed_bytes3_kept_for_stock(self):
        """个股 reversed_bytes3 保留。"""
        row = self._parse(1, "600000", {"reversed_bytes3": 46500})
        self.assertEqual(row["reversed_bytes3"], 46500)

    def test_stock_fields_preserved(self):
        fields = self._index_fields()
        fields.update({"bid_vol1": 1240, "ask_vol1": 327, "cur_vol": 10725,
                       "bid1": 1157, "ask1": 1158})
        row = self._parse(1, "600000", fields)
        self.assertEqual(row["bid_vol1"], 1240)
        self.assertEqual(row["ask_vol1"], 327)
        self.assertEqual(row["cur_vol"], 10725)
        self.assertIsNone(row["up_count"], "个股 up_count 应为 None")
        self.assertIsNone(row["down_count"])


# --- 0x0547 订阅刷新：指数嵌套五档整体清空 + up_count/down_count ---

from tdxpy.parser.std.refresh_stream import _parse_refresh_record


def _varint0(v):
    return _varint(v)


def _refresh_record(market, code, bv1, sv1, cur_hand=5):
    """合成 0x0547 记录：5 档 bv/sv，首档为涨跌家数（指数）或真挂单（个股）。"""
    body = bytearray(struct.pack("<B6sH", market, code.encode("ascii").ljust(6, b" "), 1))
    body += _varint0(360649)  # price_raw
    body += b"\x00" * 4       # 差分
    body += struct.pack("<I", 0)  # time
    body.append(0x00)         # status
    body += _varint0(5)       # total_hand
    body += _varint0(cur_hand)  # cur_hand（varint，可能多字节）
    body += struct.pack("<I", 0)  # amount_raw
    for _ in range(4):        # inside/outer/unknown/open_amount
        body.append(0x00)
    levels = [(0, 2, bv1, sv1), (0, 0, 220, 0), (0, 0, 1043, 677), (0, 0, 0, 0), (0, 0, 0, 0)]
    for bd, sd, bv, sv in levels:
        body += bytes([bd, sd]) + _varint0(bv) + _varint0(sv)
    body += struct.pack("<I", 0)  # tail
    return bytes(body)


class TestRefreshStreamIndexFieldsCleared(unittest.TestCase):
    """0x0547：指数 buy_levels/sell_levels 整体 None + up_count/down_count；个股保留。"""

    def test_index_levels_cleared_and_counts_added(self):
        row = _parse_refresh_record(_refresh_record(1, "000001", 2227, 118, cur_hand=0))
        self.assertIsNone(row["buy_levels"], "指数嵌套五档无效，整体清空")
        self.assertIsNone(row["sell_levels"])
        self.assertEqual(row["up_count"], 2227)
        self.assertEqual(row["down_count"], 118)
        self.assertIsNone(row["cur_vol"], "指数 cur_vol 非现手，清空")
        self.assertIsNotNone(row["vol"], "指数 vol 真量，保留")
        self.assertIsNotNone(row["amount"], "指数 amount 真额，保留")

    def test_stock_levels_preserved(self):
        row = _parse_refresh_record(_refresh_record(1, "600000", 1240, 327, cur_hand=10725))
        self.assertEqual(len(row["buy_levels"]), 5)
        self.assertEqual(row["buy_levels"][0]["bid_vol"], 1240)
        self.assertEqual(row["sell_levels"][0]["ask_vol"], 327)
        self.assertEqual(row["cur_vol"], 10725)
        self.assertIsNone(row["up_count"])
        self.assertIsNone(row["down_count"])


if __name__ == "__main__":
    unittest.main()
