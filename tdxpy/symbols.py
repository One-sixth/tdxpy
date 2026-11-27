# cython: language_level=3
"""点分式 symbol 解析（纯函数，无 IO，无连接状态）。

从 client.py 顶部剥离（重构"剥叶子"，2026-12-01）。client.py 仍从本模块再导出同名
符号，``from tdxpy.client import _parse_symbol`` 等旧引用不变。

symbol 唯一格式（2026-09-17 定版）：``"{市场}.{代码}"``，只按第一个 "." 拆分。
"""

from tdxpy.helper import is_index_code
from tdxpy.markets import ExMarket, StdMarket

#: 港股 EX 市场 id（ExMarket 枚举成员，IntEnum 兼容 int 比较）
HK_EX_MARKET_MAIN = ExMarket.HK_MAIN
HK_EX_MARKET_GROWTH = ExMarket.HK_GROWTH
HK_EX_MARKET_INDEX = ExMarket.HK_INDEX

#: 【已废弃别名，v0.2.8 保留一期】原指数前缀表。权威判定现统一走
#: helper.get_security_type / is_index_code（号段表 + market 维度，未知段抛错）。
#: 模块级常量（非包级导出），未来版本移除；勿在新代码引用。
INDEX_CODE_PREFIXES = {
    1: ("000", "880", "999"),
    0: ("399",),
    2: ("899",),
}


def _is_index_code(market_id, code):
    """指数段 bool 判定（兼容旧调用点），统一委托权威 is_index_code（fail-closed）。

    旧实现按前三位前缀表漏判 SH 881 / SZ 395；未知市场静默 False。现未登记
    市场/代码段抛 NotImplementedError。bars() 已改用品种类型分支，不再用本函数。
    """
    return is_index_code(market_id, code)


#: 退市股代码前缀 → 市场 id（8 字符写法显式市场段）
_DELISTED_PREFIX_MARKET = {"sz": 0, "sh": 1, "bj": 2, "t": None}


def _normalize_delisted_symbol(symbol):
    """退市股代码归一化 → (market_id, code, 标准点分 symbol)。

    兼容四种写法（0x052B 门面 delisted_bars 用，规则与 eltdx NormalizedCode::parse 对齐）：
      "sz.000038"（点分式）/ "sz000038"（前缀式）/ "T000038"（eltdx t 前缀=按数字推断）
      / "000038"（裸 6 位数字，按首位推断：92→BJ、6/9→SH、0/1/2/3→SZ、8→BJ）
    """
    text = str(symbol).strip().lower()

    if "." in text:  # 点分式：复用门面统一解析（只认 std 市场）
        kind, market_id, code = _parse_symbol(text)
        if kind != "std":
            raise ValueError(f"退市股日线仅支持标准市场（sh/sz/bj），收到 {symbol!r}")
        return market_id, code, f"{StdMarket(market_id).name.lower()}.{code}"

    if len(text) == 8 and text[:2] in ("sz", "sh", "bj"):  # 前缀式
        market_id = _DELISTED_PREFIX_MARKET[text[:2]]
        code = text[2:]
    elif len(text) == 7 and text[0] == "t":  # eltdx t 前缀：剥掉后按数字推断
        code = text[1:]
        market_id = None
    elif len(text) == 6 and text.isdigit():
        code = text
        market_id = None
    else:
        raise ValueError(
            f"无法解析退市股代码 {symbol!r}：支持 'sz.000038'/'sz000038'/'T000038'/'000038' 四种写法"
        )

    if not (len(code) == 6 and code.isdigit()):
        raise ValueError(f"退市股代码段须为 6 位数字，{symbol!r} 解析出 {code!r}")

    if market_id is None:  # 按首位数字推断市场（eltdx 同规则）
        head = code[0]
        if code.startswith("92") or head == "8":
            market_id = 2
        elif head in ("6", "9"):
            market_id = 1
        elif head in ("0", "1", "2", "3"):
            market_id = 0
        else:
            raise ValueError(
                f"无法推断 {code!r} 的市场归属（首位 {head!r} 不在任何已知代码段）。"
                "请显式指定市场，如 'sz.000038'"
            )

    market_name = {0: "sz", 1: "sh", 2: "bj"}[market_id]
    return market_id, code, f"{market_name}.{code}"


def _resolve_hk(code):
    """点分式 hk 市场段的代码段 → (ex_market_id, ex_code)。

    规则：5 位数字 "08" 开头=创业板(48，如 hk.08001)、其余 5 位数字=主板(31，如 hk.01398)；
    非数字（如 HSI/HSCEI）=香港指数(27，upper 后返回——香港指数代码服务器侧大写)。
    """
    code = str(code).strip()
    if not code:
        raise ValueError("hk 市场段后须跟代码：'hk.01398'（主板）/ 'hk.08001'（创业板）/ 'hk.HSI'（指数）")
    if code.isdigit():
        if len(code) != 5:
            raise ValueError(f"港股代码须为 5 位数字（如 hk.01398），收到 {code!r}")
        if code.startswith("08"):
            return HK_EX_MARKET_GROWTH, code
        return HK_EX_MARKET_MAIN, code
    return HK_EX_MARKET_INDEX, code.upper()


def _parse_symbol(symbol):
    """点分式 symbol → (kind, market_id, code)。

    格式 "{市场}.{代码}"，只按第一个 "." 拆分。市场段 strip+lower 后先查
    StdMarket（sh/sz/bj 及中文昵称 → kind="std"），再查 ExMarket 别名表
    （us/美股/hk/main/上期所… → kind="ex"）；都不命中时纯数字段按 ExMarket
    id 直用（仅已登记 id，如 "38.1_GDP"），仍不命中 raise（教学式文案）。
    "hk" 市场段先过 _resolve_hk 细分（主板 31 / 创业板 48 / 香港指数 27）。

    :param symbol: "sh.601919"/"us.AAPL"/"hk.01398"/"上期所.cu2510" 等
    :return: (kind, market_id, code)；kind ∈ {"std", "ex"}；
             market_id：std ∈ {0,1,2}，ex ∈ ExMarket id
    :raises TypeError: symbol 非 str
    :raises ValueError: 裸代码 / 旧式无点前缀 / 市场段无法识别 / 代码段为空
    """
    if not isinstance(symbol, str):
        raise TypeError(f"symbol 必须是字符串（如 'sh.601919' 或 'us.AAPL'），收到 {type(symbol).__name__}")

    symbol = symbol.strip()
    if "." not in symbol:
        if symbol[:2].isalpha():
            head = symbol[:2].lower()
            raise ValueError(
                f"旧式无点前缀已移除，请改用点分式 '{head}.{symbol[2:]}'，如 'sh.601919'/'us.AAPL'"
            )
        raise ValueError(
            "裸代码已不支持（市场归属有歧义）。请用 '市场.代码' 格式，"
            "如 'sh.601919'/'us.AAPL'；市场别名全表见 tdxpy.markets.ex_market_table()"
        )

    market_part, code = symbol.split(".", 1)
    code = code.strip()
    if not code:
        raise ValueError(f"symbol 代码段为空：{symbol!r}。请用 '市场.代码' 格式，如 'sh.601919'")

    market_key = market_part.strip().lower()

    try:  # 标准市场优先（sh/sz/bj 及中文昵称）
        return "std", int(StdMarket(market_key)), code
    except ValueError:
        pass

    if market_key == "hk":  # 港股细分：主板 31 / 创业板 48 / 香港指数 27
        market_id, hk_code = _resolve_hk(code)
        return "ex", int(market_id), hk_code

    try:  # 扩展市场别名（short_name / 英文成员名小写 / 中英文昵称）
        ex_id = int(ExMarket(market_key))
    except ValueError:
        # 纯数字市场段 = ExMarket id 直用（如 "38.1_GDP" 宏观指标；2026-11-05
        # MEDIUM②：IntEnum 不收 str，数字段此前直接 raise——仅接受已登记 id 且
        # id>=3：0/1/2 属 std 市场号语义空间，id=1(TEMP 临时股) 与 std 沪市 1
        # 冲突，直用会静默误路由（交叉复审 F4），故数字段一律排除）
        ex_id = None
        if market_key.isdigit():
            if int(market_key) < 3:
                raise ValueError(
                    f"数字市场段 {market_key} 与标准市场号 0/1/2 语义冲突（id=1 为 EX 临时股，"
                    f"误路由会静默出错）。std 市场请用 sh/sz/bj，EX 市场请用别名或 >=3 的 id"
                ) from None
            try:
                ex_id = int(ExMarket(int(market_key)))
            except ValueError:
                pass

    if ex_id is None:
        raise ValueError(
            f"无法识别的市场 '{market_part.strip()}'。可用别名见 tdxpy.markets.ex_market_table()（离线）"
            f"或 client.ex_markets()（实时）"
        )

    # hk 泛别名（港股/香港/hk→31、港股创业板→48）遇非数字代码 → 香港指数（与 hk 细分规则一致，如 "港股.HSI"）
    if ex_id in (int(HK_EX_MARKET_MAIN), int(HK_EX_MARKET_GROWTH)) and not code.isdigit():
        ex_id = int(HK_EX_MARKET_INDEX)
        code = code.upper()  # 香港指数代码服务器侧大写（与 _resolve_hk 一致）

    return "ex", ex_id, code
