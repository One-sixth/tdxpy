# cython: language_level=3
import datetime
import struct
from collections import OrderedDict

from tdxpy.frame_residue import residue_hex
from tdxpy.parser.base import BaseParser


class GetHistoryTransactionData(BaseParser):
    date = None
    #: 港股系市场：direction 用「方向码×256+秒」独立编码（0=B / 256=S / 512=中性），
    #: 不适用「方向码×10000+秒」，秒位不越界检查、拆分列置 None（2026-11-29 实证）。
    HK_STYLE_MARKETS = frozenset({31, 48, 49})  # 31 港股主板 / 48 创业板 / 49 港股基金
    #: 外盘期货逐笔 zengcang（持仓变化）不可靠（2026-11-30 路2取证 + 915/915 OI 闭环）：
    #: 服务器把日级 ΔOI 塞进随机逐笔——GC00Y 某笔 vol=6 手却 pc=−30853（物理不可能），
    #: 11 天中 10 天 Σ逐笔pc == 当日 ΔOI；FV26Z/HSIL8 全天 Σpc=0 但 ΔOI 在变。
    #: 与 tick_fields._EX_FUTURES_POS_UNRELIABLE 同一集合，两路径一致清 None。
    #: 逐笔拿不到真实持仓变化；日 ΔOI 走 bars().position。
    POS_UNRELIABLE_MARKETS = frozenset({16, 17, 18, 23})
    #: 16 COMEX / 17 NYMEX / 18 CBOT / 23 香港金融期货

    def setParams(self, market, code, date, start, count, ignore_invalid_second=False,
                  ignore_invalid_time=False):
        if type(code) is str:
            code = code.encode("utf-8")

        pkg = bytearray.fromhex("01 01 30 00 02 01 16 00 16 00 06 24")
        pkg.extend(struct.pack("<IB9siH", date, market, code, start, count))

        self.send_pkg = pkg
        self.date = date
        #: 秒位越界处置：False=默认 raise（便于立刻发现异常）；True=该笔秒置 None。
        self.ignore_invalid_second = ignore_invalid_second
        #: 时分越界处置（与秒位对称）：False=默认 raise；True=hour/minute 置 None。
        self.ignore_invalid_time = ignore_invalid_time

    def parseResponse(self, body_buf):
        pos = 0
        market, code, _, num = struct.unpack("<B9s4sH", body_buf[pos : pos + 16])

        pos += 16
        result = []
        # HK_INDEX(27) 逐笔 variant_3 位是成交额/1000 → vol=None + 末尾 amount=variant_3×1000（元）
        ex27 = market == 27
        # 外盘期货 16/17/18/23 逐笔 zengcang 是日级 ΔOI 错配（伪值）→ 一律清 None
        pos_unreliable = market in self.POS_UNRELIABLE_MARKETS
        ignore_invalid_second = getattr(self, "ignore_invalid_second", False)
        ignore_invalid_time = getattr(self, "ignore_invalid_time", False)

        for rec_idx in range(num):
            raw_time, price, variant_3, variant_1, variant_2 = struct.unpack("<HIIiH", body_buf[pos : pos + 16])

            pos += 16
            year = self.date // 10000
            month = self.date % 10000 // 100
            day = self.date % 100
            hour = raw_time // 60
            minute = raw_time % 60
            # 时分越界（两通道统一）：短帧/畸形帧会给出 raw_time>=1440（hour>23）。
            # 默认 raise（带 market/code/raw_time 上下文立刻暴露，与秒位同一纪律）；
            # ignore_invalid_time=True 则 hour/minute 置 None，date 用 0 占位——绝不静默编造 0。
            invalid_time = not (0 <= hour <= 23 and 0 <= minute <= 59)
            if invalid_time:
                if not ignore_invalid_time:
                    raise ValueError(
                        f"EX 逐笔时分越界：market={market} code={code.decode('utf-8', 'replace').rstrip(chr(0))} "
                        f"record[{rec_idx}] raw_time={raw_time} → hour={hour} minute={minute} 越界；"
                        f"如确认为已知畸形帧请传 ignore_invalid_time=True 置 hour/minute 为 None"
                    )
                hour_out, minute_out = None, None
                hour, minute = 0, 0  # 仅用于构造 date 占位，真实时分在 hour/minute 列表达
            else:
                hour_out, minute_out = hour, minute
            nature = variant_2  # 保持老接口的兼容性
            # 港股系（31/48/49）用独立编码「方向码×256+秒」：0=B / 256=S / 512=中性。
            # 2026-11-29 实证：49 曾漏此白名单致 512 被误读成买盘"多换"。
            hk_style = market in self.HK_STYLE_MARKETS
            # 秒位分型：港股系取 %256（512→0秒），其余取 %10000（10005→5秒）。
            second = variant_2 % 256 if hk_style else variant_2 % 10000
            value = variant_2 // 256 if hk_style else variant_2 // 10000
            position_label = "换手"

            # 秒位越界（两通道统一）：港股系 %256 后应为 0..59（512→0 合法），
            # 其余市场 %10000 后应为 0..59。越界默认 raise（带上下文立刻暴露）；
            # ignore_invalid_second=True 置 None（绝不编造 0）。
            if second > 59:
                if not ignore_invalid_second:
                    raise ValueError(
                        f"EX 逐笔秒位越界：market={market} code={code.decode('utf-8', 'replace').rstrip(chr(0))} "
                        f"record[{rec_idx}] direction={variant_2} 秒位={second}>59，"
                        f"港股系按方向码×256、其余按×10000 解码；如确认为已知合法编码请传 "
                        f"ignore_invalid_second=True 置秒为 None"
                    )
                second = None

            # second=None（ignore 开关吞掉的越界秒）：date 用 0 秒构造占位，
            # 另设 second 列显式输出 None，表达"真实秒未知"，绝不静默编造 0 秒。
            date = datetime.datetime(year, month, day, hour, minute,
                                     second if second is not None else 0)

            if value == 0:
                direction = 1
                if variant_1 > 0:
                    if variant_3 > variant_1:
                        position_label = "多开"
                    elif variant_3 == variant_1:
                        position_label = "双开"
                elif variant_1 == 0:
                    position_label = "多换"
                else:
                    if variant_3 == -variant_1:
                        position_label = "双平"
                    else:
                        position_label = "空平"
            elif value == 1:
                direction = -1
                if variant_1 > 0:
                    if variant_3 > variant_1:
                        position_label = "空开"
                    elif variant_3 == variant_1:
                        position_label = "双开"
                elif variant_1 == 0:
                    position_label = "空换"
                else:
                    if variant_3 == -variant_1:
                        position_label = "双平"
                    else:
                        position_label = "多平"
            else:
                direction = 0
                if variant_1 > 0:
                    if variant_3 > variant_1:
                        position_label = "开仓"
                    elif variant_3 == variant_1:
                        position_label = "双开"
                elif variant_1 < 0:
                    if variant_3 > -variant_1:
                        position_label = "平仓"
                    elif variant_3 == -variant_1:
                        position_label = "双平"
                else:
                    position_label = "换手"

            if hk_style:  # 港股系 31/48/49：0=B / 256=S / 512=中性
                if nature == 0:
                    direction = 1
                    position_label = "B"
                elif nature == 256:
                    direction = -1
                    position_label = "S"
                else:  # 512
                    direction = 0
                    position_label = ""

            result.append(
                OrderedDict(
                    [
                        ("date", date),
                        ("hour", hour_out),
                        ("minute", minute_out),
                        # second：真实秒（越界被 ignore 开关吞掉时为 None，绝不编造 0）
                        ("second", second),
                        ("price", price),
                        ("vol", None if ex27 else variant_3),
                        # 外盘期货 16/17/18/23：zengcang 是日级 ΔOI 错配伪值 → 清 None；
                        # nature_name（开平标签）由它推导同样不可靠 → 一并清 None。
                        ("position_change", None if pos_unreliable else variant_1),
                        ("position_label", None if pos_unreliable else position_label),
                        ("direction", direction),
                        ("nature", nature),
                        # 多义字段拆分：期货/权益类 nature = 方向码×10000+秒；
                        # 港股系（31/48/49）独立编码不拆分
                        ("nature_mark", None if hk_style else value),
                        ("nature_value", None if hk_style else nature % 10000),
                        ("amount", float(variant_3) * 1000.0 if ex27 else None),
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
