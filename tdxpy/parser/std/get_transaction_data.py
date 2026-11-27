# cython: language_level=3
import struct

from tdxpy.frame_residue import residue_hex
from tdxpy.helper import get_price, get_tick_coefficient, get_time
from tdxpy.parser.base import BaseParser
from tdxpy.tick_fields import build_std_tick_row, classify_std_asset


class GetTransactionData(BaseParser):
    def setParams(self, market, code, start, count):
        """
        设置请求参数
        :param market:
        :param code:
        :param start:
        :param count:
        """
        # 2026-11-20 修复：self.code 必须存编码前的 str——classify_std_asset 依赖代码段
        # 匹配，存 bytes 会得到 "b'600000'" 而落到未登记段（asset_class=None，解码全废）
        self.market = market
        self.code = code
        # 分笔专用系数（2026-11-30 债券 10× 修复）：分笔帧债券类按 ×1000 存、
        # quote/分时帧按 ×10000 存，故 0.0001 档（含 BJ 优先股/定转）分笔系数 ×10。
        # 禁用 get_security_coefficient（quote 尺度）——会让分笔债券价格低 10×。
        # 非 0.0001 档（A 股 0.01 / ETF 0.001）两帧同尺度，系数不变。
        self.coefficient = get_tick_coefficient(market=market, code=code)

        if type(code) is str:
            code = code.encode("utf-8")

        pkg = bytearray.fromhex("0c 17 08 01 01 01 0e 00 0e 00 c5 0f")
        pkg.extend(struct.pack("<H6sHH", market, code, start, count))

        self.send_pkg = pkg

    def parseResponse(self, body_buf):
        """
        解析返回结果
        :param body_buf:
        :return:
        """
        pos = 0

        (num,) = struct.unpack("<H", body_buf[:2])

        # 上界守卫：单条记录最小 7B（time 2 + price/vol/num/buyorsell/reserved 各 varint ≥1B）。
        # start 越过末尾时服务器只回 2B，前两字节会被当成巨值 num（实测 65280~65531），
        # 直接循环会抛 IndexError/struct.error；此处按"空结果"处理。
        if num == 0 or len(body_buf) < 2 + 7 * num:
            self.unknow_bytes = ""
            return []

        pos += 2

        ticks = []
        last_price = 0
        asset_class = classify_std_asset(getattr(self, "market", None), getattr(self, "code", None))

        for _ in range(num):
            hour, minute, pos = get_time(body_buf, pos)
            price_raw, pos = get_price(body_buf, pos)

            vol, pos = get_price(body_buf, pos)
            trade_num, pos = get_price(body_buf, pos)

            buy_or_sell, pos = get_price(body_buf, pos)
            _, pos = get_price(body_buf, pos)

            last_price = last_price + price_raw

            tick = build_std_tick_row(
                hour, minute, float(last_price) * self.coefficient, vol, asset_class, buy_or_sell,
                num=trade_num,
            )
            ticks.append(tick)

        # 帧内未解析字节（2B 笔数已消费，记录区之后的尾巴）
        residue = residue_hex(body_buf, [(0, 2), (2, pos)])
        self.unknow_bytes = residue
        for tick in ticks:
            tick["unknow_bytes"] = residue

        return ticks
