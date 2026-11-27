# cython: language_level=3
import struct
from datetime import datetime

from tdxpy.constants import INDEX_TYPES, SECURITY_COEFFICIENT
from tdxpy.logger import logger
from tdxpy.markets import StdMarket


def get_price(data, pos):
    """
    分析了一下，貌似是类似utf-8的编码方式保存有符号数字

    :param data:
    :param pos:
    :return:
    """

    pos_byte = 6

    bdata = index_bytes(data, pos)
    int_data = bdata & 0x3F

    if bdata & 0x40:
        sign = True
    else:
        sign = False

    if bdata & 0x80:
        while True:
            pos += 1

            bdata = index_bytes(data, pos)

            int_data += (bdata & 0x7F) << pos_byte
            pos_byte += 7

            if bdata & 0x80:
                pass
            else:
                break

    pos += 1

    if sign:
        int_data = -int_data

    return int_data, pos


def get_volume(vol):
    """
    获取交易量
    :param vol:
    :return:
    """
    if vol == 0:
        # 0 字节直接归零：否则按位运算算出 2^-127 ≈ 5.877e-39 的浮点垃圾
        # （指数基日等无成交记录的 bar 实测触发，2026-09-25 修复）
        return 0.0

    logpoint = vol >> (8 * 3)

    hleax = (vol >> (8 * 2)) & 0xFF  # [2]
    lheax = (vol >> 8) & 0xFF  # [1]
    lleax = vol & 0xFF  # [0]

    dw_ecx = logpoint * 2 - 0x7F
    dw_edx = logpoint * 2 - 0x86

    dw_esi = logpoint * 2 - 0x8E
    dw_eax = logpoint * 2 - 0x96

    if dw_ecx < 0:
        tmp_eax = -dw_ecx
    else:
        tmp_eax = dw_ecx

    dbl_xmm6 = pow(2.0, tmp_eax)

    if dw_ecx < 0:
        dbl_xmm6 = 1.0 / dbl_xmm6

    if hleax > 0x80:
        dwtmpeax = dw_edx + 1
        tmpdbl_xmm3 = pow(2.0, dwtmpeax)

        dbl_xmm0 = pow(2.0, dw_edx) * 128.0
        dbl_xmm0 += (hleax & 0x7F) * tmpdbl_xmm3
        dbl_xmm4 = dbl_xmm0

    else:
        if dw_edx >= 0:
            dbl_xmm0 = pow(2.0, dw_edx) * hleax
        else:
            dbl_xmm0 = (1 / pow(2.0, dw_edx)) * hleax

        dbl_xmm4 = dbl_xmm0

    dbl_xmm3 = pow(2.0, dw_esi) * lheax
    dbl_xmm1 = pow(2.0, dw_eax) * lleax

    if hleax & 0x80:
        dbl_xmm3 *= 2.0
        dbl_xmm1 *= 2.0

    dbl_ret = dbl_xmm6 + dbl_xmm4 + dbl_xmm3 + dbl_xmm1

    return dbl_ret


def get_datetime(category, buffer, pos):
    """
    获取日期时间
    :param category:
    :param buffer:
    :param pos:
    :return:
    """
    minute = 0
    hour = 15

    if category < 4 or category == 7 or category == 8:
        zip_day, minutes = struct.unpack("<HH", buffer[pos: pos + 4])

        month = int((zip_day % 2048) / 100)
        year = (zip_day >> 11) + 2004
        day = (zip_day % 2048) % 100

        minute = minutes % 60
        hour = int(minutes / 60)
    else:
        (zip_day,) = struct.unpack("<I", buffer[pos: pos + 4])

        month = int((zip_day % 10000) / 100)
        year = int(zip_day / 10000)
        day = zip_day % 100

    pos += 4

    return year, month, day, hour, minute, pos


def get_time(buffer, pos):
    """
    获取时间
    :param buffer:
    :param pos:
    :return:
    """
    (minutes,) = struct.unpack("<H", buffer[pos: pos + 2])

    hour = int(minutes / 60)
    minute = minutes % 60

    pos += 2

    return hour, minute, pos


def index_bytes(data, pos):
    """
    索引比特
    :param data:
    :param pos:
    :return:
    """
    return data[pos]


# def get_security_coefficient(market, name):
#     return SECURITY_COEFFICIENT[get_security_type(market, name)]


# TODO 增加 get_coefficient 函数
def get_security_coefficient(market=None, code=None):
    """按 (market, code) 查**快照/分时/其它通道**价格系数（quote 尺度）。

    未知代码段直接 raise NotImplementedError（绝不静默回退 0.01——
    静默回退曾导致 58 段科创ETF/18 段REITs 快照价格 ×10，2026-09-17 修复）。
    ⚠️ std **分笔**帧的价格尺度与 quote 不同（见 get_tick_coefficient），
    分笔 parser 应调后者，勿用本函数。
    """
    security_type = get_security_type(market=market, code=code)
    return SECURITY_COEFFICIENT[security_type][0]


#: 分笔帧价格尺度为 quote 帧 1/10 的品种类型（2026-11-30 三方取证定案）。
#: 这些类型通用系数 0.0001（quote 帧 ×10000 存），但 std 分笔帧按 ×1000 存，
#: 分笔 parser 必须用 ×10 的系数才能还原真实价格。fail-closed：表内 0.0001
#: 档位增删时下面断言红，强制同步复核分笔口径。
_TICK_DECIMAL4_TYPES = frozenset({"SH_BOND", "SZ_BOND", "BJ_BOND", "BJ_PREFERRED"})
assert _TICK_DECIMAL4_TYPES == frozenset(
    k for k, v in SECURITY_COEFFICIENT.items() if v[0] == 0.0001
), "SECURITY_COEFFICIENT 的 0.0001 档变化，须同步复核 _TICK_DECIMAL4_TYPES 与分笔尺度"


def get_tick_coefficient(market=None, code=None):
    """按 (market, code) 查 **std 分笔** 价格系数（tick 尺度，债券类 ×10）。

    std 分笔帧（实时 0x0512 / 历史 0x0F01）的价格字段，对 0.0001 档品种
    （SH_BOND/SZ_BOND/BJ_BOND/BJ_PREFERRED）按 ×1000 存，而 quote/分时帧
    按 ×10000 存——共用 0.0001 系数会让分笔价格低 10×（2026-11-30 修复）。
    其余品种两帧同尺度，系数不变。

    全局 SECURITY_COEFFICIENT 表**不动**（动它会把分时/refresh_stream 的
    四类价格打成 10×错误）；仅分笔 parser 调用本函数。
    """
    security_type = get_security_type(market=market, code=code)
    base = SECURITY_COEFFICIENT[security_type][0]
    return base * 10 if security_type in _TICK_DECIMAL4_TYPES else base


def get_security_type(market, code):
    """
    获取股票类型, A股, B股, 指数等

    :param market: 市场（StdMarket 成员 / "sh"/"sz"/"bj" / 0/1/2 / 中文昵称）
    :param code: 代码
    :return:
    """
    try:
        market_id = int(StdMarket(market))
    except ValueError:
        raise NotImplementedError(
            f"未知市场 {market!r}：支持 StdMarket 成员 / 'sh'/'sz'/'bj' / 0/1/2"
        ) from None

    code = str(code)
    code_head = str(code)[:2]

    if market_id == StdMarket.SZ:
        if code_head in ["00", "30"]:
            return "SZ_A_STOCK"

        if code_head in ["20"]:
            return "SZ_B_STOCK"

        if code_head in ["39"]:
            return "SZ_INDEX"

        if code_head in ["15", "16", "18"]:  # 18=REITs（1801xx，2026-09-17 实测 raw×1000）
            return "SZ_FUND"

        # 2026-11-28 按官方号段表分型（深交所证券代码号段 1|4|0~9）：
        #   140 = 优先股（dp=2，在线仅宁行优01/铁汉优01 2 只）→ 系数 0.01 保留；
        #   143/144/146 = 企业 ABS、148/149 = 公司债（dp=4，共 1083 只）→ 0.0001。
        # 旧版整段当优先股（0.01）致 1083 只快照价 ×100、日线却正确——静默错数据。
        # 141/142（资管份额转让）、145（信用保护凭证）在线无标的，保持 raise 防御。
        if str(code)[:3] == "140":
            return "SZ_PREFERRED"

        if str(code)[:3] in ("143", "144", "146", "148", "149"):
            return "SZ_BOND"

        # 10-13 转债/债券；19/50/52/56 地方债/ABS/公司债（2026-11-05 LOW 批次登记，
        # 全量 security_list dp=4 + MAC K线恒等式 amount/(vol×close)=10（手）实测）
        if code_head in ["10", "11", "12", "13", "19", "50", "52", "56"]:
            return "SZ_BOND"

    if market_id == StdMarket.SH:
        if code_head in ["60", "68", "78"]:  # 688XXX科创板；78=科创板新股申购段（787827 等，2026-11-05 登记）
            return "SH_A_STOCK"

        if code_head == "36":  # 2026-11-05 登记：36 段优先股（农行优1 等，dp=2）
            return "SH_PREFERRED"

        if code_head in ["90"]:
            return "SH_B_STOCK"

        # 2026-11-28 号段表 0|09 = 国债。必须是三位前缀「009」——
        # 两位「09」既漏 "009001"[:2]=="00"，又误伤 090/091/099。须在 00 段前判定。
        if str(code)[:3] == "009":
            return "SH_BOND"

        # 2026-11-28 号段表 7|5x = 国债预发行/债券分销/可转债申购配号（债券类）。
        # 实锤：security_list 全量 27930 条中 75 段仅 754163 圣晖发债 / 756163 圣晖配号，
        # dp=4、个股命令 close=100（面值）；不登记会让 fail-closed 误伤正常标的。
        if code_head == "75":
            return "SH_BOND"

        if code_head in ["00", "88", "99"]:
            return "SH_INDEX"

        if code_head in ["50", "51", "52", "53", "55", "56", "58"]:  # 沪市基金全段（50/51 ETF、56 中证系、58 科创ETF；52/53/55 LOF/封基）
            return "SH_FUND"

        # 01 国债回购定价/10-14 转债可交换债、20 贴债整理；02 贴现国债、15-19/23/24/27
        # 地方政府债/公司债/城投债（2026-11-05 LOW 批次登记：全量 security_list dp=4 +
        # MAC K线恒等式 amount/(vol×close)=10（手）三段实测；SH 79 段"资金控制"为交易所
        # 内部占用段，保持 raise 防御不登记）
        if code_head in ["01", "02", "10", "11", "12", "13", "14", "15", "16", "17", "18", "19", "20", "23", "24", "27"]:
            return "SH_BOND"

    if market_id == StdMarket.BJ:
        if code_head in ["43", "83", "87", "88", "92"]:  # 北交所股票段（92 现役；43/83/87/88 老三板/历史，防御保留）
            return "BJ_STOCK"

        # 2026-10-19 官方规测定性（北证公告〔2024〕20号《证券代码、证券简称编制指引》）：
        #   810 首三位 = 向特定对象发行可转换公司债券（简称后四位"定转"）；vipdoc 实测 810011/810014 价格贴面值 100、raw×10000
        #   820 首三位（老版"首两位 82"）= 优先股；vipdoc 现役文件全为 821xxx，同为固收类精度
        #   80/811+ 号段 = 政府债券（北交所《启用政府债券代码号段的通知》）——不登记，raise 防御
        if str(code)[:3] == "810":
            return "BJ_BOND"

        if code_head == "82":
            return "BJ_PREFERRED"

        if code_head in ["89"]:  # 89 段指数（899050 北证50 等，系数同 SH_INDEX）
            return "BJ_INDEX"

    logger.debug("Unknown security exchange !")
    raise NotImplementedError(
        f"未登记的品种代码段：market={market!r} code={code!r}（价格系数未知，拒绝猜测）。"
        "请在 tdxpy.helper.get_security_type 与 tdxpy.constants.SECURITY_COEFFICIENT 登记该代码段"
    )


def is_index_code(market, code):
    """是否指数段（bool 语义点专用：板块码入口/分时/vipdoc/锚点工具）。

    判定统一走权威 get_security_type；未登记市场/代码段直接抛 NotImplementedError
    （fail-closed，不吞异常）。bars() 不用本函数，而是用 get_security_type 的
    品种类型直接分支路由（见 client.bars）。
    """
    if isinstance(code, (bytes, bytearray)):
        code = code.decode("ascii", "ignore")
    return get_security_type(market, code) in INDEX_TYPES


def dump(buf):
    from pprint import pprint

    try:
        from hexdump import hexdump

        pprint(hexdump(buf))
    except ImportError:
        pprint(buf)


def time_frame(current_time=None):
    """
    判断时间是否在交易时间段内
    :param current_time: 要检查的时间, 如果空则默认当前时间
    :return: 在交易时间段内返回 True， 否则返回 False
    """
    current_time = current_time or datetime.now()

    start_time = datetime.strptime(str(current_time.date()) + '9:30', '%Y-%m-%d%H:%M')
    end_time = datetime.strptime(str(current_time.date()) + '11:30', '%Y-%m-%d%H:%M')

    if start_time < current_time < end_time:
        return True

    start_time = datetime.strptime(str(current_time.date()) + '13:00', '%Y-%m-%d%H:%M')
    end_time = datetime.strptime(str(current_time.date()) + '15:00', '%Y-%m-%d%H:%M')

    if start_time < current_time < end_time:
        return True

    return False
