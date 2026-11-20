# cython: language_level=3
"""逐笔多义字段解码（MAC 0x122F / std 0x0FB5 / EX 0x0FC6 共用）。

同一字段在不同品种类型下语义不同，按「品种类型」分派，绝不跨市场套用：

**bs_flag（MAC）/ buyorsell（std）**
  - 小值空间 ``{0,1,2,5,8}``（个股 / ETF 基金 / 债券 / 北交所 / 美股 / 港股）：
    0=买（主动买）、1=卖（主动卖）、2=中性、5=盘后段（15:05–15:29 属性，非方向码）、
    8=集合竞价委托（非成交，vol 为累计值）
  - 指数空间 ``{2,3}``：2=聚合笔标记（指数无单笔方向语义）、3=开盘集合竞价撮合笔
  - 期货复合编码 ``方向码×10000+秒``：``//10000`` 0=买 1=卖 2=中性；``%10000``=秒 [0-59]
    （秒 = ``bs_flag % 10000``，仅在 ≤59 时视为秒，越界视作缺值；**不是位运算低 4 位**）
  - 债券并入小值空间的依据（2026-11-20 实测）：``sh.019547``（国债）45 行、
    ``sh.113692`` / ``sz.123107``（转债）各 3000+ 行，``bs_flag ∈ {0,1,2}``；
    方向偏置与个股同构（0 后跌 66.9% / 1 后涨 66.9%，个股为 买→后跌 39.8% / 卖→后涨 43.8%）

**trade_count**
  - 个股 / 债券 = 成交笔数（有符号 int32；北交所 MAC 通道恒 0 属数据缺失；
    债券实测 0~92 小整数、中位 1~4，远非 price×1000≈121000）
  - 指数 = 均价×1000（非笔数）
  - ETF / 基金 = 连续竞价段为均价×1000；盘后固定价格段（``bs_flag=5``，15:05–15:29）
    与竞价委托（``bs_flag=8``）记录里该字段转为成交笔数（2026-11-20 实测 510300
    盘后 1~77 笔、159915 同型，连续段均价恒等式 std≈0.0003）
  - 期货 = 逐笔持仓量变化（≡ std zengcang）
  - 美股 / 港股 / 恒指 = 恒 0（字段空转，已知无意义，不输出数值列）
  - 优先股 / 期权 = 无样本（优先股逐笔 0 行、期权无 oracle），落 unknow 列


**未知处理（2026-11-20 定稿）**
  - 原始 ``bs_flag`` / ``trade_count`` 两列不再输出；能解码的语义写入对应语义列
  - 解不出来的原始值按**自增编号**写入 ``unknow_1`` / ``unknow_2``（编号按字段身份固定：
    ``unknow_1`` = 方向字段，``unknow_2`` = 计数字段）。判为未知的情形：品种类型未实测
    （期权/优先股/未登记段）、编码空间已知但取值不在表内
  - 「已知无意义」不算未知（美股/港股/恒指的 trade_count 恒 0 空转）——不写 unknow 列
  - 逐笔记录的字段位宽与类型已全部解明（定长 18B：time u32 / price f32 / vol u32 /
    trade_count i32 / bs_flag u16），因此未知字段只需保留整数原值，**不需要字节流兜底**；
    真正「字段边界未解明」的区域（如 0x122A 尾部 68B）不在此函数范围内

用法：调用方先按通道与品种算出 ``asset_class``，再对每条记录调用
:func:`decode_tick_fields`；返回的列在所有品种上保持同一组键（不适用处为 None），
便于 pandas 空表/混合品种保持稳定列结构。std 两个分笔 parser 另用
:func:`build_std_tick_row` 组装整行（含「实时 num 字段按品种视为成交笔数」的规则）。
"""
from collections import OrderedDict

from tdxpy.helper import get_security_type

_INDEX_TYPES = frozenset({"SH_INDEX", "SZ_INDEX", "BJ_INDEX"})
_FUND_TYPES = frozenset({"SH_FUND", "SZ_FUND"})
_STOCK_TYPES = frozenset({"SH_A_STOCK", "SH_B_STOCK", "SZ_A_STOCK", "SZ_B_STOCK", "BJ_STOCK"})
_BOND_TYPES = frozenset({"SH_BOND", "SZ_BOND", "BJ_BOND"})
_PREFERRED_TYPES = frozenset({"SH_PREFERRED", "SZ_PREFERRED", "BJ_PREFERRED"})

#: EX 市场分型（2026-11-11 五所逐笔实测 + 2026-11-20 复核）：
#: 期货 = 郑商所/大商所/上期所/中金所/广期所/主力连续；期权未定性（不解码）；
#: 指数 = 各类指数市场（恒指是唯一逐笔实测过 {2} 的样本，其余指数据同类小值空间解码，
#: 出现大值自然回落未知）；权益类 = 港美英德新/新三板/B转H/港债/港股暗盘。
_EX_FUTURES = frozenset({28, 29, 30, 47, 66, 60})
_EX_OPTIONS = frozenset({4, 5, 6, 7, 8, 9, 24, 26, 67})
_EX_INDEX = frozenset({12, 27, 42, 62, 68, 69, 70, 102, 105})
_EX_EQUITY = frozenset({1, 22, 31, 43, 44, 48, 49, 73, 74, 75, 78, 98})

#: 小值空间标签 → (语义, 方向)；方向取 {-1,0,1}，None = 该值不编码方向
_SMALL_LABELS = {
    0: ("买", 1),
    1: ("卖", -1),
    2: ("中性", 0),
    5: ("盘后", None),
    8: ("竞价委托", None),
}
#: 指数空间标签 → (语义, 方向)；指数逐笔是成分聚合，无单笔方向
_INDEX_LABELS = {
    2: ("聚合笔", None),
    3: ("开盘竞价", None),
}
#: 期货方向码 → (语义, 方向)
_FUTURES_LABELS = {
    0: ("买", 1),
    1: ("卖", -1),
    2: ("中性", 0),
}


def classify_std_asset(market, code):
    """标准通道（7709）品种类型：stock / fund / index / bond / preferred / None。

    基于 ``helper.get_security_type`` 的代码段登记表；未登记段返回 None（不解码，
    不抛错——逐笔查询不该因新品种段而失败）。
    """
    try:
        security_type = get_security_type(market=market, code=code)
    except (NotImplementedError, ValueError):
        return None

    if security_type in _INDEX_TYPES:
        return "index"
    if security_type in _FUND_TYPES:
        return "fund"
    if security_type in _STOCK_TYPES:
        return "stock"
    if security_type in _BOND_TYPES:
        return "bond"
    if security_type in _PREFERRED_TYPES:
        return "preferred"
    return None


def classify_ex_asset(market):
    """MAC EX 通道（7727）品种类型：futures / option / index / stock / None。"""
    try:
        market_id = int(market)
    except (TypeError, ValueError):
        return None

    if market_id in _EX_FUTURES:
        return "futures"
    if market_id in _EX_OPTIONS:
        return "option"
    if market_id in _EX_INDEX:
        return "index"
    if market_id in _EX_EQUITY:
        return "stock"
    return None


def _decode_bs_flag(bs_flag, asset_class):
    """返回 (bs_label, direction, bs_second)。"""
    if asset_class == "futures":
        code, second = divmod(int(bs_flag), 10000)
        label, direction = _FUTURES_LABELS.get(code, (None, None))
        if label is None:
            return None, None, None
        if not 0 <= second <= 59:
            second = None
        return label, direction, second

    if asset_class == "index":
        label, direction = _INDEX_LABELS.get(int(bs_flag), (None, None))
        return label, direction, None

    if asset_class in ("stock", "fund", "bond"):
        label, direction = _SMALL_LABELS.get(int(bs_flag), (None, None))
        return label, direction, None

    # 优先股 / 期权 / 未知品种：编码空间未实测，交给 unknow 列
    return None, None, None


def decode_tick_fields(bs_flag, trade_count, asset_class, ex_channel=False, hour=None, minute=None):
    """解码一条逐笔记录的多义字段，返回固定 11 列的 OrderedDict。

    :param bs_flag: MAC 逐笔方向字段（std buyorsell 同编码空间可用同一函数）
    :param trade_count: MAC 逐笔笔数/均价/持仓变化字段（std 无此字段时传 None）
    :param asset_class: :func:`classify_std_asset` / :func:`classify_ex_asset` 的结果
    :param ex_channel: True = MAC EX 通道（贸易类字段口径与 A 股 MAC 不同）
    :param hour: 记录时刻小时（仅用于拼 ``time_bs``）
    :param minute: 记录时刻分钟（仅用于拼 ``time_bs``）
    :return: 键固定为 asset_class / bs_label / direction / bs_second / time_bs /
        trade_count_kind / trades / avg_price / position_change / unknow_1 / unknow_2
    """
    bs_label = direction = bs_second = None
    unknow_1 = None
    if bs_flag is not None:
        bs_label, direction, bs_second = _decode_bs_flag(bs_flag, asset_class)
        if bs_label is None:
            unknow_1 = int(bs_flag)

    time_bs = None
    if bs_second is not None and hour is not None and minute is not None:
        time_bs = "%02d:%02d:%02d" % (int(hour), int(minute), bs_second)

    kind = trades = avg_price = position_change = None
    unknow_2 = None
    if trade_count is not None:
        if ex_channel:
            # EX 通道只有期货的 trade_count 有语义（持仓变化）；
            # 美股/港股/指数恒 0 属已知空转——0 不写，非 0 仍留痕到 unknow_2
            if asset_class == "futures":
                kind, position_change = "position_change", int(trade_count)
            elif int(trade_count):
                unknow_2 = int(trade_count)
        elif asset_class in ("stock", "bond"):
            kind, trades = "trades", int(trade_count)
        elif asset_class == "index":
            kind, avg_price = "avg_price", float(trade_count) / 1000.0
        elif asset_class == "fund":
            if bs_flag is not None and int(bs_flag) in (5, 8):
                # 基金/ETF 盘后固定价格段（15:05–15:29）与竞价委托记录：该字段是成交笔数，
                # 不是均价×1000（2026-11-20 实测 510300/159915 盘后 1~77 笔）
                kind, trades = "trades", int(trade_count)
            else:
                kind, avg_price = "avg_price", float(trade_count) / 1000.0
        else:
            # 优先股 / 期权 / 未登记品种：编码空间未实测
            unknow_2 = int(trade_count)

    return OrderedDict(
        [
            ("asset_class", asset_class),
            ("bs_label", bs_label),
            ("direction", direction),
            ("bs_second", bs_second),
            ("time_bs", time_bs),
            ("trade_count_kind", kind),
            ("trades", trades),
            ("avg_price", avg_price),
            ("position_change", position_change),
            ("unknow_1", unknow_1),
            ("unknow_2", unknow_2),
        ]
    )


#: std 实时分笔 ``num`` 字段按品种分派（历史分笔无该字段）：
#: 个股/债券 = 成交笔数；指数/ETF 基金 = 均价×1000（与 MAC 侧 trade_count 同义）；
#: 其余（优先股/未登记段）无法解释 → 落 unknow_2。
_STD_NUM_AS_TRADES = ("stock", "bond")
_STD_NUM_AS_AVG_PRICE = ("index", "fund")


def build_std_tick_row(hour, minute, price, vol, asset_class, buy_or_sell, num=None):
    """组装 std 分笔的一行（实时/历史两个 parser 共用）。

    :param price: 已按品种系数换算的价格
    :param num: 实时分笔的 num 字段；历史分笔传 None（无该字段，不写 trades/avg_price）
    """
    row = OrderedDict(
        [
            ("time", "%02d:%02d" % (hour, minute)),
            ("price", price),
            ("vol", vol),
        ]
    )
    row.update(decode_tick_fields(buy_or_sell, None, asset_class, hour=hour, minute=minute))
    if num is not None:
        if asset_class in _STD_NUM_AS_TRADES:
            row["trade_count_kind"] = "trades"
            row["trades"] = int(num)
        elif asset_class in _STD_NUM_AS_AVG_PRICE:
            row["trade_count_kind"] = "avg_price"
            row["avg_price"] = float(num) / 1000.0
        elif int(num):
            # 优先股/未登记段：语义未知，按自增编号落 unknow_2（不静默丢弃）
            row["unknow_2"] = int(num)
    return row
