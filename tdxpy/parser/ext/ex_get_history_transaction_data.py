# cython: language_level=3
import datetime
import struct
from collections import OrderedDict

from tdxpy.frame_residue import residue_hex
from tdxpy.parser.base import BaseParser


class GetHistoryTransactionData(BaseParser):
    date = None

    def setParams(self, market, code, date, start, count):
        if type(code) is str:
            code = code.encode("utf-8")

        pkg = bytearray.fromhex("01 01 30 00 02 01 16 00 16 00 06 24")
        pkg.extend(struct.pack("<IB9siH", date, market, code, start, count))

        self.send_pkg = pkg
        self.date = date

    def parseResponse(self, body_buf):
        pos = 0
        market, code, _, num = struct.unpack("<B9s4sH", body_buf[pos : pos + 16])

        pos += 16
        result = []

        for _ in range(num):
            raw_time, price, volume, zengcang, direction = struct.unpack("<HIIiH", body_buf[pos : pos + 16])

            pos += 16
            year = self.date // 10000
            month = self.date % 10000 // 100
            day = self.date % 100
            hour = raw_time // 60
            minute = raw_time % 60
            # 越界守卫：短帧/畸形帧会给出 raw_time>=1440，直接进 datetime 会抛
            # ValueError("hour must be in 0..23")，把整批解析带崩；按缺值处理。
            if not (0 <= hour <= 23 and 0 <= minute <= 59):
                hour = minute = 0
            second = direction % 10000
            nature = direction  # 保持老接口的兼容性
            value = direction // 10000
            nature_name = "换手"

            # 港股/创业板（31/48）用独立编码：nature 0=B / 256=S / 其他=中性，
            # 不是「方向码×10000+秒」——拆分列置 None，避免把 256 误读成 0 秒 256。
            hk_style = market in [31, 48]

            # 对于大于59秒的值，属于无效数值
            if second > 59:
                second = 0

            date = datetime.datetime(year, month, day, hour, minute, second)

            if value == 0:
                direction = 1
                if zengcang > 0:
                    if volume > zengcang:
                        nature_name = "多开"
                    elif volume == zengcang:
                        nature_name = "双开"
                elif zengcang == 0:
                    nature_name = "多换"
                else:
                    if volume == -zengcang:
                        nature_name = "双平"
                    else:
                        nature_name = "空平"
            elif value == 1:
                direction = -1
                if zengcang > 0:
                    if volume > zengcang:
                        nature_name = "空开"
                    elif volume == zengcang:
                        nature_name = "双开"
                elif zengcang == 0:
                    nature_name = "空换"
                else:
                    if volume == -zengcang:
                        nature_name = "双平"
                    else:
                        nature_name = "多平"
            else:
                direction = 0
                if zengcang > 0:
                    if volume > zengcang:
                        nature_name = "开仓"
                    elif volume == zengcang:
                        nature_name = "双开"
                elif zengcang < 0:
                    if volume > -zengcang:
                        nature_name = "平仓"
                    elif volume == -zengcang:
                        nature_name = "双平"
                else:
                    nature_name = "换手"

            if market in [31, 48]:
                if nature == 0:
                    direction = 1
                    nature_name = "B"
                elif nature == 256:
                    direction = -1
                    nature_name = "S"
                else:  # 512
                    direction = 0
                    nature_name = ""

            result.append(
                OrderedDict(
                    [
                        ("date", date),
                        ("hour", hour),
                        ("minute", minute),
                        ("price", price),
                        ("volume", volume),
                        ("zengcang", zengcang),
                        ("natrue_name", nature_name),
                        ("nature_name", nature_name),  # 修正了nature_name的拼写错误(natrue), 为了保持兼容性，原有的natrue_name还会保留一段时间
                        ("direction", direction),
                        ("nature", nature),
                        # 多义字段拆分（2026-11-20）：期货/权益类 nature = 方向码×10000+秒；
                        # 港股创业板（31/48）独立编码不拆分
                        ("nature_mark", None if hk_style else value),
                        ("nature_value", None if hk_style else nature % 10000),
                    ]
                )
            )

        # 16B 头中 market(0-1)/code(1-10)/num(14-16) 已解析，10-14 的 4B 间隔未解；
        # 记录区之后若有尾巴同样落 unknow_bytes
        residue = residue_hex(body_buf, [(0, 10), (14, 16), (16, 16 + 16 * num)])
        self.unknow_bytes = residue
        for row in result:
            row["unknow_bytes"] = residue

        return result
