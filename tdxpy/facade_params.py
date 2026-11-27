# cython: language_level=3
"""门面参数解析（纯函数，无 IO，无连接状态）。

从 client.py 顶部剥离（重构"剥叶子"，2026-12-01）：周期/复权字符串 → 协议编码的
纯映射逻辑，与门面连接管理无关。client.py 仍从本模块再导出同名符号，旧引用不变。

- ``PERIOD_MAP`` / ``PERIOD_ALIASES`` / ``ADJUST_MAP``：字符串 → category/复权码常量。
- ``normalize_period``：周期字符串 → std category。
- ``resolve_std_period``：std K 线 period/parameter → (category, parameter)。
- ``resolve_mac_period``：MAC/MAC EX K 线 period/times → (category, times)。
- ``normalize_adjust``：复权字符串 → 底层 adjust 字段（0/1/2）。
- ``normalize_date``：多种日期写法 → int(YYYYMMDD)。
"""

import re

#: 字符串周期 → 底层 K 线 category
PERIOD_MAP = {
    "1min": 7,
    "5min": 0,
    "15min": 1,
    "30min": 2,
    "1h": 3,
    "day": 4,
    "week": 5,
    "month": 6,
}
PERIOD_ALIASES = {
    "1": "1min", "1m": "1min", "min1": "1min", "1min": "1min",
    "5": "5min", "5m": "5min", "min5": "5min", "5min": "5min",
    "15": "15min", "15m": "15min", "15min": "15min",
    "30": "30min", "30m": "30min", "30min": "30min",
    "60": "1h", "60m": "1h", "h": "1h", "1h": "1h", "hour": "1h",
    "d": "day", "1d": "day", "daily": "day", "day": "day",
    "w": "week", "1w": "week", "weekly": "week", "week": "week",
    "mo": "month", "mon": "month", "1mo": "month", "monthly": "month", "month": "month",
}

#: 字符串复权 → 底层 adjust 字段
ADJUST_MAP = {"none": 0, "qfq": 1, "hfq": 2}


def normalize_period(period):
    """字符串周期 → category int。支持 "1min"/"5min"/"day" 及常用别名。"""
    if isinstance(period, int):
        if period in PERIOD_MAP.values():
            return period
        raise ValueError(f"未知周期编号 {period}，合法值：{sorted(set(PERIOD_MAP.values()))}")
    key = str(period).strip().lower()
    key = PERIOD_ALIASES.get(key, key)
    if key in PERIOD_MAP:
        return PERIOD_MAP[key]
    raise ValueError(f"未知周期 {period!r}，合法值：{sorted(PERIOD_MAP)}（含常见别名）")


def resolve_std_period(period, parameter=None):
    """period/parameter → (std category, parameter)（std 0x052D K 线专用）。

    协议编码（2026-11-30 在线实锤 category=8 + parameter=N）：
    - ``8=N 分钟``：payload 的 parameter 字段=N → N 分钟 bar（实测 2/3/5/10 全通，
      与固定 5min(cat0) 逐值一致）；
    - ``13=N 秒``：数据可返回但 ``get_datetime`` 尚不支持其时间编码（读成乱日期），
      暂不接门面，传秒周期 raise 明确提示。

    规则：
    - "Nmin"（N≥2 且不在 PERIOD_MAP，如 "10min"/"45min"）→ (8, N)；
      标准名 "5min"/"15min" 等保持原固定周期映射（cat 0/1/2），零行为变更；
    - "Ns" / "Nsec"（秒周期）→ raise（解析未通，避免静默错数据）；
    - 其余周期 → normalize_period 直传，parameter 非 None 且 ≠1 raise（不静默丢弃）。

    :raises ValueError: period 与 parameter 冲突 / 秒周期暂不支持 / 参数越界
    """
    key = str(period).strip().lower()
    m = re.fullmatch(r"(\d{1,3})min", key)
    if m and key not in PERIOD_MAP:
        n = int(m.group(1))
        if n < 2:
            raise ValueError(f"参数化分钟周期 n={n} 须 ≥2（1min 用固定 cat7）")
        if n > 240:
            raise ValueError(f"参数化分钟周期 n={n} 超出合理范围 [2, 240]")
        if parameter is not None and int(parameter) != n:
            raise ValueError(f"period={period!r} 与 parameter={parameter} 冲突，二者只能传一个")
        return 8, n
    if re.fullmatch(r"\d{1,3}(s|sec|secs|second|seconds)", key):
        raise ValueError(f"秒级周期 {period!r} 暂不支持：std category=13 的时间编码 get_datetime 未适配，避免静默错数据")
    category = normalize_period(period)
    if parameter is not None and int(parameter) != 1:
        raise ValueError(
            f"parameter={parameter} 仅对参数化 N 分钟周期生效；period={period!r} 的 parameter 须为 1 或省略"
        )
    return category, 1


def resolve_mac_period(period, times=None):
    """period/times → (mac_category, times_value)（MAC/MAC EX 通道 K 线专用）。

    与标准通道的编码差异（2026-10-21 三台 MAC 服务器实测勘误）：
    MAC 侧 ``7`` = 固定 1 分钟（times 被服务器忽略），``8`` = 参数化 1 分钟
    （times=N → N 分钟 bar，实测 2/3/4/5/7/10/15/20/30/45/60/120 全通）。
    标准通道 "1min"=7 直传 MAC 7 会**静默丢失 times**（曾致门面参数化周期失效）。

    规则：
    - "Nmin"（N≥2，如 "10min"）→ (8, N)——参数化 N 分钟别名；
    - "1min"（std cat=7）→ (8, times 或 1)——映射到 MAC 参数化编码；
    - 其余周期（std cat 0-6 与 MAC 0-6 同值）→ 直传，times>1 raise
      （times 仅对 1 分钟系生效，不静默丢弃）。

    :raises ValueError: period 与 times 冲突 / times 用于非 1 分钟系周期

    ⚠️ int/str 输入不对称是刻意的：int 输入 = std category（合法值仅 0-7，
    int 8 不是合法 std 值会 raise）；"Nmin" 别名仅存在于 str 路径（"8min"
    是新周期别名）。需要 MAC 参数化编码请传 "1min"+times 或 "Nmin"。
    """
    if isinstance(period, int):
        category = normalize_period(period)
        if times is not None and int(times) > 1 and category != 7:
            raise ValueError(f"times 仅对 1 分钟系周期生效，period={period} 传 times={times} 会被丢弃")
        if category == 7:
            return 8, int(times) if times is not None else 1
        return category, 1
    key = str(period).strip().lower()
    m = re.fullmatch(r"(\d{1,3})min", key)
    if m and int(m.group(1)) >= 2 and key not in PERIOD_MAP:
        # 仅接管 PERIOD_MAP 之外的新周期（10min/2min/45min…）；"5min" 等标准名
        # 保持原映射（MAC 0/1/2 固定周期），不做语义变更
        n = int(m.group(1))
        if times is not None and int(times) != n:
            raise ValueError(f"period={period!r} 与 times={times} 冲突，二者只能传一个")
        if n > 240:
            raise ValueError(f"N 分钟参数 n={n} 超出合理范围 [1, 240]")
        return 8, n
    category = normalize_period(period)
    if category == 7:  # std 1min → MAC 参数化 1min 编码
        return 8, int(times) if times is not None else 1
    if times is not None and int(times) > 1:
        raise ValueError(f"times 仅对 1 分钟系周期生效（period={period!r} 传 times={times} 会被 MAC 服务器忽略）")
    return category, 1


def normalize_adjust(adjust):
    """None/"qfq"/"hfq" → 底层 adjust 字段（0=不复权 1=前复权 2=后复权）。"""
    if adjust is None:
        return 0
    if isinstance(adjust, int) and adjust in (0, 1, 2):
        return adjust
    key = str(adjust).strip().lower()
    if key in ADJUST_MAP:
        return ADJUST_MAP[key]
    raise ValueError(f"adjust 仅支持 None/'qfq'/'hfq'，收到 {adjust!r}")


def normalize_date(date):
    """'2020-01-02' / '20200102' / 20200102 / date → int(YYYYMMDD)。"""
    if isinstance(date, int):
        return date
    if hasattr(date, "strftime"):
        return int(date.strftime("%Y%m%d"))
    text = str(date).strip().replace("-", "").replace("/", "")
    if not text.isdigit() or len(text) != 8:
        raise ValueError(f"日期须为 'YYYY-MM-DD' / 'YYYYMMDD' / 8 位整数，收到 {date!r}")
    return int(text)
