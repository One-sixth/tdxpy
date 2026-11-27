# cython: language_level=3
import struct
from collections import OrderedDict

from tdxpy.constants import HANDSHAKE_MODE
from tdxpy.helper import get_datetime
from tdxpy.helper import get_price
from tdxpy.helper import get_volume
from tdxpy.parser.base import BaseParser


class GetIndexBarsCmd(BaseParser):
    def setParams(self, category, market, code, start, count, adjust=0, parameter=1):
        """

        :param category:
        :param market:
        :param code:
        :param start:
        :param count:
        :param adjust: 服务端复权模式：0=不复权 1=前复权 2=后复权（仅新协议 42 字节 payload 支持）
        :param parameter: 参数化周期 N（category=8 时 = N 分钟）。默认 1 保持既有行为。
        """
        if type(code) is str:
            code = code.encode("utf-8")

        self.category = category

        if HANDSHAKE_MODE == "legacy":
            # pytdx 传统 26 字节 payload：现代服务器已拒绝该格式，返回空数据
            val = (
                0x10C,
                0x01016408,
                0x1C,
                0x1C,
                0x052D,
                market,
                code,
                category,
                parameter,
                start,
                count,
                0,
                0,
                0,
            )  # I + I +  H total 10 zero
            pkg = struct.pack("<HIHHHH6sHHHHIIH", *val)  # noqa
        else:
            # 2026+ 新协议 42 字节 payload（须搭配 NewHandshakeCmd 新式握手），格式同 GetSecurityBarsCmd
            val = (
                0x10C,
                0x01016408,
                0x2C,
                0x2C,
                0x052D,
                market,
                code,
                category,
                parameter,
                start,
                count,
                adjust,
                0,
            )
            pkg = struct.pack("<HIHHHH6sHHHHHI", *val) + b"\x00" * 20  # noqa

        self.send_pkg = pkg

    def parseResponse(self, body_buf):
        """

        :param body_buf:
        :return:
        """
        (ret_count,) = struct.unpack("<H", body_buf[0:2])

        pos = 2

        klines = []  # noqa
        pre_diff_base = 0

        for _ in range(ret_count):
            year, month, day, hour, minute, pos = get_datetime(self.category, body_buf, pos)  # noqa

            price_open_diff, pos = get_price(body_buf, pos)
            price_close_diff, pos = get_price(body_buf, pos)

            price_high_diff, pos = get_price(body_buf, pos)
            price_low_diff, pos = get_price(body_buf, pos)

            (variant_3,) = struct.unpack("<I", body_buf[pos : pos + 4])  # 量载荷原始位(手数/额)
            # 指数分钟级数据面不给成交量：variant_3 位实为成交额/100（百元）。
            # 方案 A：该位置 None，真值已在独立 amount 列（db_vol，元），绝不让错误语义传递。
            # 日线/周/月（category 4/5/6）vol 是真成交量，保留。
            vol = None if self.category in (0, 1, 2, 3, 7, 8) else get_volume(variant_3)

            pos += 4

            (db_vol_raw,) = struct.unpack("<I", body_buf[pos : pos + 4])
            db_vol = get_volume(db_vol_raw)

            pos += 4

            (up_count, down_count) = struct.unpack("<HH", body_buf[pos : pos + 4])

            pos += 4  # noqa

            open_ = self._cal_price1000(price_open_diff, pre_diff_base)
            price_open_diff = price_open_diff + pre_diff_base

            close = self._cal_price1000(price_open_diff, price_close_diff)
            high = self._cal_price1000(price_open_diff, price_high_diff)
            low = self._cal_price1000(price_open_diff, price_low_diff)

            pre_diff_base = price_open_diff + price_close_diff

            # 为了避免python处理浮点数的时候，浮点数运算不精确问题，这里引入了多余的代码
            kline = OrderedDict(
                [
                    ("open", open_),
                    ("close", close),
                    ("high", high),
                    ("low", low),
                    ("vol", vol),
                    ("amount", db_vol),
                    ("year", year),
                    ("month", month),
                    ("day", day),
                    ("hour", hour),
                    ("minute", minute),
                    ("datetime", f"{year:d}-{month:02d}-{day:02d} {hour:02d}:{minute:02d}"),
                    ("up_count", up_count),
                    ("down_count", down_count),
                ]
            )

            klines.append(kline)

        return klines
