# -*- coding: utf-8 -*-
"""0x0547 增量刷新离线单测：帧构造 / varint / 记录解析 / marker 分割 / seq 配额。

fixture 取自 2026-11-10 盘中真实响应（probe_0547 抓包）。
"""

import struct
import unittest

from tdxpy.parser.std.refresh_stream import CMD_REFRESH_STREAM
from tdxpy.parser.std.refresh_stream import MSG_ID_ROUTE
from tdxpy.parser.std.refresh_stream import MAX_CODES_PER_REQUEST
from tdxpy.parser.std.refresh_stream import RefreshStreamCmd
from tdxpy.parser.std.refresh_stream import decode_refresh_body
from tdxpy.parser.std.refresh_stream import encode_refresh_payload
from tdxpy.subscription import QuoteSubscription
from tdxpy.subscription import normalize_codes


def _make_api(seq_start=0):
    """最小 API 替身（只提供 _cmd 工厂所需属性 + seq 配额）。"""

    class _FakeAPI:
        def __init__(self):
            self._refresh_seq = seq_start
            self.client = object()
            self.lock = None
            self.api = None

        def next_refresh_seq(self):
            self._refresh_seq += 1
            if self._refresh_seq > 0xFFFF:
                from tdxpy.parser.std.refresh_stream import RefreshSeqExhaustedError

                raise RefreshSeqExhaustedError("exhausted")
            return self._refresh_seq

    return _FakeAPI()


def _encode_varint(value):
    """按 TDX varint wire 格式编码非负整数（首字节低 6 位 + bit6 符号位 + bit7 续）。"""
    if value < 0:
        raise ValueError("fixture 编码仅支持非负数")
    out = bytearray()
    out.append(value & 0x3F)
    rest = value >> 6
    if rest:
        out[0] |= 0x80
    while rest:
        byte = rest & 0x7F
        rest >>= 7
        if rest:
            byte |= 0x80
        out.append(byte)
    return bytes(out)


def _build_record(market, code, price_raw, time_raw, *, n_levels=5):
    """按 wire 格式构造一条合成记录（价格用指定 raw 值，差分全 0）。"""
    body = bytearray()
    body += struct.pack("<B6sH", market, code.encode(), 1)  # market/code/active
    body += _encode_varint(price_raw)  # current
    body += b"\x00" * 4  # last_close/open/high/low 差分 = 0（即与 current 同价）
    body += struct.pack("<I", time_raw)
    body.append(0x00)  # status
    body.append(0x05)  # total_hand=5
    body.append(0x03)  # cur_hand=3
    body += struct.pack("<I", 0)  # amount_raw=0
    for _ in range(4):  # inside/outer/unknown/open_amount
        body.append(0x00)
    for _ in range(n_levels):  # 盘口 bd/sd/bv/sv
        body += bytes([0x00, 0x02, 0x01, 0x01])  # bd=0 sd=2 bv=1 sv=1
    return bytes(body)


def _xor93(data):
    return bytes(b ^ 0x93 for b in data)


class TestEncodeFrame(unittest.TestCase):
    def test_payload_layout(self):
        payload = encode_refresh_payload([(1, "600000", 0), (0, "000001", 153002)])
        self.assertEqual(payload[:2], struct.pack("<H", 2))
        self.assertEqual(payload[2:3], b"\x01")
        self.assertEqual(payload[3:9], b"600000")
        self.assertEqual(payload[9:13], struct.pack("<I", 0))
        self.assertEqual(payload[13:14], b"\x00")
        self.assertEqual(payload[14:20], b"000001")
        self.assertEqual(payload[20:24], struct.pack("<I", 153002))
        self.assertEqual(len(payload), 2 + 2 * 11)

    def test_payload_limit_100(self):
        items = [(1, f"{600000 + i}"[-6:].zfill(6), 0) for i in range(MAX_CODES_PER_REQUEST)]
        self.assertEqual(len(encode_refresh_payload(items)), 2 + 100 * 11)
        with self.assertRaises(ValueError):
            encode_refresh_payload([(1, "600000", 0)] * (MAX_CODES_PER_REQUEST + 1))

    def test_frame_head(self):
        api = _make_api()
        cmd = RefreshStreamCmd(api.client, lock=None)
        cmd.api = api
        cmd.setParams([(1, "600000", 0)])
        frame = cmd.send_pkg
        self.assertEqual(frame[0], 0x0C)
        msg_id = struct.unpack_from("<I", frame, 1)[0]
        self.assertEqual(msg_id, MSG_ID_ROUTE | 1)  # 0x00290001
        self.assertEqual(frame[5], 0x01)
        length = struct.unpack_from("<H", frame, 6)[0]
        self.assertEqual(length, struct.unpack_from("<H", frame, 8)[0])
        self.assertEqual(length, len(frame) - 12 + 2)
        self.assertEqual(struct.unpack_from("<H", frame, 10)[0], CMD_REFRESH_STREAM)

    def test_seq_increments(self):
        api = _make_api()
        for expected in (1, 2, 3):
            cmd = RefreshStreamCmd(api.client, lock=None)
            cmd.api = api
            cmd.setParams([(1, "600000", 0)])
            msg_id = struct.unpack_from("<I", cmd.send_pkg, 1)[0]
            self.assertEqual(msg_id, MSG_ID_ROUTE | expected)

    def test_seq_exhausted(self):
        from tdxpy.parser.std.refresh_stream import RefreshSeqExhaustedError

        api = _make_api(seq_start=0xFFFF)
        cmd = RefreshStreamCmd(api.client, lock=None)
        cmd.api = api
        with self.assertRaises(RefreshSeqExhaustedError):
            cmd.setParams([(1, "600000", 0)])


class TestDecodeRecord(unittest.TestCase):
    def test_stock_record(self):
        # 沪主板 600000：price_raw=1016 → ×0.01 = 10.16（盘中实测同值）
        rec_wire = _build_record(1, "600000", 1016, 141733)
        body = _xor93(struct.pack("<H", 1) + rec_wire)
        records = decode_refresh_body(body, [(1, "600000", 0)])
        self.assertEqual(len(records), 1)
        r = records[0]
        self.assertEqual(r["market"], 1)
        self.assertEqual(r["code"], "600000")
        self.assertEqual(r["price"], 10.16)
        self.assertEqual(r["last_close"], 10.16)  # 差分 0
        self.assertEqual(r["update_time_raw"], 141733)
        self.assertEqual(r["servertime"], "14:17:33")
        self.assertEqual(r["vol"], 5)
        self.assertEqual(r["cur_vol"], 3)
        self.assertEqual(r["amount"], 0.0)
        self.assertEqual(len(r["buy_levels"]), 5)
        self.assertEqual(r["buy_levels"][0]["bid_price"], 10.16)  # bd=0
        self.assertEqual(r["sell_levels"][0]["ask_price"], 10.18)  # sd=2 → +0.02
        self.assertEqual(r["sell_levels"][0]["ask_vol"], 1)

    def test_etf_price_scale(self):
        # 沪 ETF 510300：price_raw=4135 → ×0.001 = 4.135（盘中实测同值）
        rec_wire = _build_record(1, "510300", 4135, 140758)
        body = _xor93(struct.pack("<H", 1) + rec_wire)
        records = decode_refresh_body(body, [(1, "510300", 0)])
        self.assertEqual(records[0]["price"], 4.135)

    def test_bond_price_scale(self):
        # 深转债 123259：price_raw=1452670 → ×0.0001 = 145.267（盘中实测同值）
        rec_wire = _build_record(0, "123259", 1452670, 140757)
        body = _xor93(struct.pack("<H", 1) + rec_wire)
        records = decode_refresh_body(body, [(0, "123259", 0)])
        self.assertEqual(records[0]["price"], 145.267)

    def test_empty_body(self):
        body = _xor93(struct.pack("<H", 0))
        self.assertEqual(decode_refresh_body(body, [(1, "600000", 0)]), [])

    def test_multi_record_marker_split(self):
        r1 = _build_record(1, "600000", 1016, 141733)
        r2 = _build_record(0, "000001", 1182, 141733)
        r3 = _build_record(1, "510300", 4135, 141700)
        body = _xor93(struct.pack("<H", 3) + r1 + r2 + r3)
        # 2 元组形态（订阅层 push 路径传 codes 2 元组）与 3 元组形态都要能分割
        for items in (
            [(1, "600000"), (0, "000001"), (1, "510300")],
            [(1, "600000", 0), (0, "000001", 0), (1, "510300", 0)],
        ):
            records = decode_refresh_body(body, items)
            self.assertEqual(len(records), 3)
            self.assertEqual([r["code"] for r in records], ["600000", "000001", "510300"])
            self.assertEqual(records[2]["price"], 4.135)

    def test_trailing_bytes_on_empty(self):
        body = _xor93(struct.pack("<H", 0) + b"\x00\x00")
        with self.assertRaises(ValueError):
            decode_refresh_body(body, [(1, "600000", 0)])

    def test_truncated_record_varint_raises_valueerror(self):
        rec_wire = _build_record(1, "600000", 1016, 141733)[:-4]  # 尾部截断
        body = _xor93(struct.pack("<H", 1) + rec_wire)
        with self.assertRaises(ValueError):
            decode_refresh_body(body, [(1, "600000", 0)])


class TestNormalizeCodes(unittest.TestCase):
    def test_prefix_form(self):
        self.assertEqual(normalize_codes(["sh600000", "sz000001"]), [(1, "600000"), (0, "000001")])

    def test_pair_form_and_dedup(self):
        codes = normalize_codes([(1, "600000"), (0, "000001"), (1, "600000")])
        self.assertEqual(codes, [(1, "600000"), (0, "000001")])

    def test_over_100_raises(self):
        codes = [(1, f"{600000 + i}") for i in range(101)]
        with self.assertRaises(ValueError):
            normalize_codes(codes)

    def test_bad_code_raises(self):
        with self.assertRaises(ValueError):
            normalize_codes(["xx600000"])
        with self.assertRaises(ValueError):
            normalize_codes(["sh60000"])

    def test_uppercase_and_invalid_market(self):
        # 大写前缀合法（strip+lower）
        self.assertEqual(normalize_codes(["SH600000"]), [(1, "600000")])
        # 非法 market 值 → StdMarket raise（非静默）
        with self.assertRaises(ValueError):
            normalize_codes([(5, "600000")])

    def test_market_type_guard(self):
        # float/bool market 友好报错
        with self.assertRaises(ValueError):
            encode_refresh_payload([(1.0, "600000", 0)])
        with self.assertRaises(ValueError):
            encode_refresh_payload([(True, "600000", 0)])

    def test_non_ascii_code_raises(self):
        with self.assertRaises(UnicodeEncodeError):
            encode_refresh_payload([(1, "六〇〇〇〇〇", 0)])

    def test_none_records_defense(self):
        # raise_exception=False 时 refresh_quotes 返回 None → _remember/_dispatch 静默防御
        class _FakeSub(QuoteSubscription):
            def __init__(self):  # 跳过真实 __init__，仅构造最小属性
                self._cursors = {(1, "600000"): 0}
                self._code_set = {(1, "600000")}
                self._filter_codes = True
                self._callback = lambda r: None
                self._dispatched = 0
                self._on_error = None

        sub = _FakeSub()
        sub._remember(None)  # 不应抛 TypeError
        self.assertEqual(sub._dispatch(None), 0)


if __name__ == "__main__":
    unittest.main()
