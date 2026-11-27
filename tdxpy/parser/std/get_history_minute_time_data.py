# cython: language_level=3
import struct
from collections import OrderedDict

from tdxpy.helper import get_price, get_security_coefficient, is_index_code
from tdxpy.parser.base import BaseParser


class GetHistoryMinuteTimeData(BaseParser):
    def __init__(self, client, lock=None):
        super().__init__(client, lock)
        self.coefficient = 0.001

    def setParams(self, market, code, date):
        """
        设置参数
        :param market: 0/1 股票市场
        :param code: '000001' 股票代码
        :param date: 20161201  类似这样的整型
        :return:
        """
        self.coefficient = get_security_coefficient(market=market, code=code)
        # 2026-11-28 判定统一走 helper.is_index_code（权威号段表 + market 维度，未知段 raise）。
        # 禁止静默兜底：try 只包 int(market) 合法性检查；is_index_code 的 raise 原样冒出。
        try:
            int(market)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"指数段判定需要合法 market（0/1/2），收到 {market!r}") from exc
        self.index_like = is_index_code(market, code)

        if (type(date) is str) or (type(date) is bytes):
            date = int(date)

        if type(code) is str:
            code = code.encode("utf-8")

        pkg = bytearray.fromhex("0c 01 30 00 01 01 0d 00 0d 00 b4 0f")
        pkg.extend(struct.pack("<IB6s", date, market, code))

        self.send_pkg = pkg

    def parseResponse(self, body_buf):
        """

        :param body_buf:
        :return:
        """
        pos = 0

        (num,) = struct.unpack("<H", body_buf[:2])
        last_price = 0

        # 跳过了4个字节，实在不知道是什么意思
        pos += 6
        prices = []
        # 指数历史分时 0x0FB4 的 variant_3 位同当日分时：成交额/10000（万元）。
        # 方案 A：指数 vol=None、新增 amount=variant_3×10000（元）；个股 vol 是真手数。
        index_like = getattr(self, "index_like", False)

        for _ in range(num):
            price_raw, pos = get_price(body_buf, pos)
            reversed1, pos = get_price(body_buf, pos)

            variant_3, pos = get_price(body_buf, pos)  # 量载荷原始位(手数/额)
            last_price = last_price + price_raw

            price = OrderedDict(
                [
                    ("price", float(last_price) * self.coefficient),
                    ("vol", None if index_like else variant_3),
                    ("amount", variant_3 * 10000 if index_like else None),
                ]
            )
            prices.append(price)

        return prices
