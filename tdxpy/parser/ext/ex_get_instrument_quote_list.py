# cython: language_level=3
import struct
from collections import OrderedDict

from tdxpy.logger import logger
from tdxpy.parser.base import BaseParser

#: 外盘期货 KaiCang/today_open 伪值市场（16 COMEX/17 NYMEX/18 CBOT/23 香港金融期货）。
#: 模块级常量供 @staticmethod extract_futures 引用（无 self）；与单只报价
#: GetInstrumentQuote.TODAY_OPEN_UNRELIABLE 同集合、与 EX 逐笔 POS_UNRELIABLE_MARKETS 同集合。
_TODAY_OPEN_UNRELIABLE = frozenset({16, 17, 18, 23})


class GetInstrumentQuoteList(BaseParser):
    """EX 行情列表（0x0B24）。

    ⚠️ 外盘期货 16/17/18/23 的 ``KaiCang``（今开仓量，与单只报价 today_open 同源）
    是 u32 回绕伪值（2026-11-30 路4取证 + 主会话抽验，如 GC26Z=4294958785、
    |−8511|>vol=425 物理不可能）→ 一律清 None；``ChiCangLiang``（持仓量）保留。
    """
    #: 外盘期货 KaiCang 伪值市场（模块级常量，@staticmethod 也引用同一来源）
    TODAY_OPEN_UNRELIABLE = _TODAY_OPEN_UNRELIABLE

    def setParams(self, market, category, start, count):
        """

        :param market:
        :param category:
        :param start:
        :param count:
        """
        pkg = bytearray.fromhex("01 c1 06 0b 00 02 0b 00 0b 00 00 24")
        pkg.extend(struct.pack("<BHHHH", market, 0, start, count, 1))

        self.category = category
        self.send_pkg = pkg

    def parseResponse(self, body_buf):
        """

        :param body_buf:
        :return:
        """
        pos = 0

        data_list = []

        if len(body_buf) < 2:
            raise ValueError(f"quote_list 响应过短：{len(body_buf)}B（至少需 2B 数量头）")

        (num,) = struct.unpack("<H", body_buf[pos : pos + 2])

        if num == 0:
            return []

        pos += 2

        if self.category not in [2, 3]:
            raise NotImplementedError("暂时不支持期货,港股之外的品类")

        # 2026-11-09 新增块长校验：每块固定 300B（10B market+code + 290B 数据）。
        # 传输层只保证「收到头声明的字节数」，不保证 body 内 num 与长度自洽——
        # 缺此校验时末块截断会静默返回错位/垃圾数据（struct.unpack 短 buffer 只解前
        # 140B 也算成功），num 虚高则读出空 code 的垃圾条目。异常即报错，不静默降级。
        need = 2 + num * 300
        if len(body_buf) < need:
            raise ValueError(
                f"quote_list 响应长度不足：num={num} 需 {need}B，实际 {len(body_buf)}B")

        for _ in range(num):
            # 每个块一共300bytes
            market, code = struct.unpack("<B9s", body_buf[pos : pos + 10])
            code = code.strip(b"\0").decode("gbk", "ignore")  # to unicode
            pos += 10

            if self.category == 3:
                # 2026-11-09：解析异常不再静默吞掉——格式变更时让调用方看到错误，
                # 而不是把「解析坏了」伪装成「该市场只有前几条数据」。
                pos = self.extract_futures(market, code, body_buf, data_list, pos)
                logger.debug(pos)

            elif self.category == 2:
                pos = self.extract_hongkong_stocks(market, code, body_buf, data_list, pos)

        return data_list

    @staticmethod
    def extract_hongkong_stocks(market, code, body_buf, datalist, pos):
        """

        :param market:
        :param code:
        :param body_buf:
        :param datalist:
        :param pos:
        :return:
        """
        data_pack_format = "<IfffffIfIIfIIIIfffffIIIIIfffffIIIII"
        (
            activity,        # 活跃度
            pre_close,       # 昨收
            open_price,      # 今开
            high,            # 最高
            low,             # 最低
            price,           # 现价
            _,  # 0
            price2,          # 现价快照（用户 11-30 确认 = price）
            vol,             # 总成交量
            cur_vol,         # 现量
            amount,          # 总成交额
            _,  # ?
            _,  # ?
            unknow_nei,      # 语义未定（恒0，已排除内外盘）：2026-11-30 用户拍板标 unknow
            unknow_wai,      # 语义未定：2026-11-30 用户拍板标 unknow（原 Wai，排除内外盘/时间/整数拼接/f32-gain 后仍无法定性）
            bid1, bid2, bid3, bid4, bid5,                    # 买入价一~五
            bid_vol1, bid_vol2, bid_vol3, bid_vol4, bid_vol5,  # 买入量一~五
            ask1, ask2, ask3, ask4, ask5,                    # 卖出价一~五
            ask_vol1, ask_vol2, ask_vol3, ask_vol4, ask_vol5,  # 卖出量一~五
        ) = struct.unpack(data_pack_format, body_buf[pos : pos + 140])

        pos += 290

        one = OrderedDict(
            [
                ("market", market),
                ("code", code),
                ("activity", activity),        # 活跃度
                ("pre_close", pre_close),      # 昨收
                ("open", open_price),          # 今开
                ("high", high),                # 最高
                ("low", low),                  # 最低
                ("price", price),              # 现价
                ("price2", price2),            # 现价快照（=price，用户确认）
                ("vol", vol),                  # 总成交量
                ("cur_vol", cur_vol),          # 现量
                ("amount", amount),            # 总成交额
                ("unknow_nei", unknow_nei),    # 语义未定（恒0，排除内外盘），2026-11-30 用户拍板 unknow
                ("unknow_wai", unknow_wai),    # 语义未定，2026-11-30 用户拍板标 unknow（原 Wai）
                ("bid1", bid1),                # 买入价一
                ("bid2", bid2),                # 买入价二
                ("bid3", bid3),                # 买入价三
                ("bid4", bid4),                # 买入价四
                ("bid5", bid5),                # 买入价五
                ("bid_vol1", bid_vol1),        # 买入量一
                ("bid_vol2", bid_vol2),        # 买入量二
                ("bid_vol3", bid_vol3),        # 买入量三
                ("bid_vol4", bid_vol4),        # 买入量四
                ("bid_vol5", bid_vol5),        # 买入量五
                ("ask1", ask1),                # 卖出价一
                ("ask2", ask2),                # 卖出价二
                ("ask3", ask3),                # 卖出价三
                ("ask4", ask4),                # 卖出价四
                ("ask5", ask5),                # 卖出价五
                ("ask_vol1", ask_vol1),        # 卖出量一
                ("ask_vol2", ask_vol2),        # 卖出量二
                ("ask_vol3", ask_vol3),        # 卖出量三
                ("ask_vol4", ask_vol4),        # 卖出量四
                ("ask_vol5", ask_vol5),        # 卖出量五
            ]
        )

        datalist.append(one)

        return pos

    @staticmethod
    def extract_futures(market, code, body_buf, datalist, pos):
        """

        :param market:
        :param code:
        :param body_buf:
        :param datalist:
        :param pos:
        :return:
        """

        data_pack_format = "<IfffffIIIIfIIfIfIIIIIIIIIfIIIIIIIII"

        (
            variant_1,        # 协议原始多义槽位：期货=当日累计成交笔数（用户 11-30 确认，
            #                 全天值 11-27 AP2701=17565）；中立名不预设语义（2026-12-03）
            pre_settlement,   # 昨结
            open_price,       # 今开
            high,             # 最高
            low,              # 最低
            price,            # 最新成交价（用户 11-30 确认：AP2701=6139/IC500=6572.73）
            today_open,       # 今开仓量
            _,
            vol,              # 总成交量
            cur_vol,          # 现量
            amount,           # 总成交额
            inner_vol,        # 内盘
            outer_vol,        # 外盘
            _,
            open_interest,    # 持仓量
            bid1,             # 买入价（单档）
            _,
            _,
            _,
            _,
            bid_vol1,         # 买入量（单档）
            _,
            _,
            _,
            _,
            ask1,             # 卖出价（单档）
            _,
            _,
            _,
            _,
            ask_vol1,         # 卖出量（单档）
            _,
            _,
            _,
            _,
        ) = struct.unpack(data_pack_format, body_buf[pos : pos + 140])

        pos += 290

        one = OrderedDict(
            [
                ("market", market),
                ("code", code),
                ("trades", variant_1),                     # 当日累计成交笔数（原 trade_count）
                ("pre_settlement", pre_settlement),        # 昨结
                ("open", open_price),                      # 今开
                ("high", high),                            # 最高
                ("low", low),                              # 最低
                ("price", price),                          # 最新成交价
                # 外盘期货 16/17/18/23 的 today_open（原 KaiCang）是 u32 回绕伪值 → 清 None；
                # open_interest（持仓量）仍保留。
                ("today_open", None if market in _TODAY_OPEN_UNRELIABLE else today_open),  # 今开仓量
                ("vol", vol),                              # 总成交量
                ("cur_vol", cur_vol),                      # 现量
                ("amount", amount),                        # 总成交额
                ("inner_vol", inner_vol),                  # 内盘
                ("outer_vol", outer_vol),                  # 外盘
                ("open_interest", open_interest),          # 持仓量
                ("bid1", bid1),                            # 买入价（单档）
                ("bid_vol1", bid_vol1),                    # 买入量（单档）
                ("ask1", ask1),                            # 卖出价（单档）
                ("ask_vol1", ask_vol1),                    # 卖出量（单档）
            ]
        )

        datalist.append(one)

        # 2026-11-09 修复：原为 `return datalist`——调用方用本返回值作为下一块的
        # 起始偏移（pos），list + int 会抛 "can only concatenate list (not int)"，
        # 表现为期货市场（category=3）quote_list 全部失败。港股分支返回的也是 pos。
        return pos
