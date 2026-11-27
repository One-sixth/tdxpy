# cython: language_level=3
import struct
from collections import OrderedDict

from tdxpy.helper import get_price
from tdxpy.helper import get_security_coefficient
from tdxpy.helper import get_volume
from tdxpy.parser.base import BaseParser
from tdxpy.tick_fields import classify_std_asset


class GetSecurityQuotesCmd(BaseParser):
    def setParams(self, all_stock):
        """
        :param all_stock: 一个包含 (market, code) 元组的列表， 如 [ (0, '000001'), (1, '600001') ]
        :return:
        """
        stock_len = len(all_stock)

        if stock_len <= 0:
            return False

        pkgdatalen = stock_len * 7 + 12

        val = (0x10C, 0x02006320, pkgdatalen, pkgdatalen, 0x5053E, 0, 0, stock_len)
        pkg = bytearray(struct.pack("<HIHHIIHH", *val))

        for stock in all_stock:
            market, code = stock

            if type(code) is str:
                code = code.encode("utf-8")

            one_stock_pkg = struct.pack("<B6s", market, code)
            pkg.extend(one_stock_pkg)

        self.send_pkg = pkg

    def parseResponse(self, body_buf):
        """

        :param body_buf:
        :return:
        """
        pos = 0
        pos += 2  # skip b1 cb

        (num_stock,) = struct.unpack("<H", body_buf[pos : pos + 2])

        pos += 2
        stocks = []

        for _ in range(num_stock):
            # print(body_buf[pos:])
            # b'\x00000001\x95\n\x87\x0e\x01\x01\x05\x00\xb1\xb9\xd6\r\xc7\x0e\x8d\xd7\x1a\x84\x04S\x9c<M\xb6\xc8\x0e\x97\x8e\x0c\x00\xae\n\x00\x01\xa0\x1e\x9e\xb3\x03A\x02\x84\xf9\x01\xa8|B\x03\x8c\xd6\x01\xb0lC\x04\xb7\xdb\x02\xac\x7fD\x05\xbb\xb0\x01\xbe\xa0\x01y\x08\x01GC\x04\x00\x00\x95\n'
            market, code, active1 = struct.unpack("<B6sH", body_buf[pos : pos + 9])
            pos += 9

            price, pos = get_price(body_buf, pos)  # noqa
            last_close_diff, pos = get_price(body_buf, pos)

            open_diff, pos = get_price(body_buf, pos)
            high_diff, pos = get_price(body_buf, pos)
            low_diff, pos = get_price(body_buf, pos)

            reversed_bytes0, pos = get_price(body_buf, pos)
            reversed_bytes1, pos = get_price(body_buf, pos)

            vol, pos = get_price(body_buf, pos)
            cur_vol, pos = get_price(body_buf, pos)

            (amount_raw,) = struct.unpack("<I", body_buf[pos : pos + 4])
            amount = get_volume(amount_raw)
            pos += 4

            s_vol, pos = get_price(body_buf, pos)  # noqa
            b_vol, pos = get_price(body_buf, pos)

            reversed_bytes2, pos = get_price(body_buf, pos)
            reversed_bytes3, pos = get_price(body_buf, pos)

            bid1, pos = get_price(body_buf, pos)
            ask1, pos = get_price(body_buf, pos)

            # 一档量原始载荷：variant_6_bid/ask 个股=买卖一量、指数=涨跌家数（多义，勿当固定挂单量）
            variant_6_bid, pos = get_price(body_buf, pos)
            variant_6_ask, pos = get_price(body_buf, pos)

            bid2, pos = get_price(body_buf, pos)
            ask2, pos = get_price(body_buf, pos)

            bid_vol2, pos = get_price(body_buf, pos)
            ask_vol2, pos = get_price(body_buf, pos)

            bid3, pos = get_price(body_buf, pos)  # noqa
            ask3, pos = get_price(body_buf, pos)

            bid_vol3, pos = get_price(body_buf, pos)
            ask_vol3, pos = get_price(body_buf, pos)

            bid4, pos = get_price(body_buf, pos)
            ask4, pos = get_price(body_buf, pos)

            bid_vol4, pos = get_price(body_buf, pos)
            ask_vol4, pos = get_price(body_buf, pos)

            bid5, pos = get_price(body_buf, pos)
            ask5, pos = get_price(body_buf, pos)

            bid_vol5, pos = get_price(body_buf, pos)
            ask_vol5, pos = get_price(body_buf, pos)

            # 2026-11-30 修复：struct.unpack 返回 tuple，此前未取 [0] 致输出
            # `(5772,)` 列表而非标量，下游数值运算会出错。
            reversed_bytes4 = struct.unpack("<H", body_buf[pos : pos + 2])[0]
            pos += 2

            reversed_bytes5, pos = get_price(body_buf, pos)
            reversed_bytes6, pos = get_price(body_buf, pos)

            reversed_bytes7, pos = get_price(body_buf, pos)
            reversed_bytes8, pos = get_price(body_buf, pos)

            reversed_bytes9, active2 = struct.unpack("<hH", body_buf[pos : pos + 4])
            pos += 4

            code = code.decode("utf-8")
            coefficient = get_security_coefficient(market, code)

            one_stock = OrderedDict(
                [
                    ("market", market),
                    ("code", code),
                    ("active1", active1),
                    ("price", self._cal_price(price, 0, coefficient)),
                    ("last_close", self._cal_price(price, last_close_diff, coefficient)),
                    ("open", self._cal_price(price, open_diff, coefficient)),
                    ("high", self._cal_price(price, high_diff, coefficient)),
                    ("low", self._cal_price(price, low_diff, coefficient)),
                    ("servertime", self._format_time("%s" % reversed_bytes0)),
                    ("reversed_bytes0", reversed_bytes0),
                    ("reversed_bytes1", reversed_bytes1),
                    ("vol", vol),
                    ("cur_vol", cur_vol),
                    ("amount", amount),
                    ("s_vol", s_vol),
                    ("b_vol", b_vol),
                    ("reversed_bytes2", reversed_bytes2),
                    ("reversed_bytes3", reversed_bytes3),
                    ("bid1", self._cal_price(price, bid1, coefficient)),
                    ("ask1", self._cal_price(price, ask1, coefficient)),
                    ("bid_vol1", variant_6_bid),
                    ("ask_vol1", variant_6_ask),
                    ("bid2", self._cal_price(price, bid2, coefficient)),
                    ("ask2", self._cal_price(price, ask2, coefficient)),
                    ("bid_vol2", bid_vol2),
                    ("ask_vol2", ask_vol2),
                    ("bid3", self._cal_price(price, bid3, coefficient)),
                    ("ask3", self._cal_price(price, ask3, coefficient)),
                    ("bid_vol3", bid_vol3),
                    ("ask_vol3", ask_vol3),
                    ("bid4", self._cal_price(price, bid4, coefficient)),
                    ("ask4", self._cal_price(price, ask4, coefficient)),
                    ("bid_vol4", bid_vol4),
                    ("ask_vol4", ask_vol4),
                    ("bid5", self._cal_price(price, bid5, coefficient)),
                    ("ask5", self._cal_price(price, ask5, coefficient)),
                    ("bid_vol5", bid_vol5),
                    ("ask_vol5", ask_vol5),
                    ("reversed_bytes4", reversed_bytes4),
                    ("reversed_bytes5", reversed_bytes5),
                    ("reversed_bytes6", reversed_bytes6),
                    ("reversed_bytes7", reversed_bytes7),
                    ("reversed_bytes8", reversed_bytes8),
                    ("reversed_bytes9", reversed_bytes9 / 100.0),  # 涨速
                    ("active2", active2),
                ]
            )

            # 指数盘口字段语义错位（2026-11-27 实证）：bid_vol1/ask_vol1 实为涨跌家数、
            # 其余档位量/价与 cur_vol 无效。按「错误语义不传递」：指数行清空这些列，
            # 真值写入新增的 up_count/down_count（对齐 mac_bars 列名）；个股行全保留。
            # 判定用 classify_std_asset（权威，含 SH 881/99x 全段；_is_index_code 自 2026-11-28 起为其薄包装、同口径含 881）。
            asset_class = classify_std_asset(market, code)
            is_index = asset_class == "index"
            if is_index:
                one_stock["up_count"] = variant_6_bid
                one_stock["down_count"] = variant_6_ask
                for key in ("bid_vol1", "ask_vol1", "bid_vol2", "ask_vol2",
                            "bid_vol3", "ask_vol3", "bid_vol4", "ask_vol4",
                            "bid_vol5", "ask_vol5", "bid1", "ask1", "bid2", "ask2",
                            "bid3", "ask3", "bid4", "ask4", "bid5", "ask5", "cur_vol"):
                    one_stock[key] = None
            else:
                one_stock["up_count"] = None
                one_stock["down_count"] = None

            # reversed_bytes3=开盘金额/100 仅个股模板成立（2026-11-30 盘中铁证）：
            # ETF 510300 rb3=0 但当日成交117亿（开盘额不可能0）、债券 019547 rb3=90
            # 异常 → fund/bond 清 None（仅对有铁证的两类动手，preferred 等未实测不动）。
            if asset_class in ("fund", "bond"):
                one_stock["reversed_bytes3"] = None

            stocks.append(one_stock)

        return stocks

    @staticmethod
    def _cal_price(base_p, diff, coefficient=0.01):
        """

        :param base_p:
        :param diff:
        :return:
        """
        return float(base_p + diff) * coefficient

    @staticmethod
    def _format_time(time_stamp):
        """
        format time from reversed_bytes0
        by using method from https://github.com/rainx/pytdx/issues/187
        :param time_stamp:
        :return:
        """
        if not int(time_stamp):
            return time_stamp

        time = time_stamp[:8][:-6] + ":"

        if int(time_stamp[-6:-4]) < 60:
            time += "%s:" % time_stamp[-6:-4]
            time += "%06.3f" % (int(time_stamp[-4:]) * 60 / 10000.0)
        else:
            time += "%02d:" % (int(time_stamp[-6:]) * 60 / 1000000)
            time += "%06.3f" % ((int(time_stamp[-6:]) * 60 % 1000000) * 60 / 1000000.0)

        return time
