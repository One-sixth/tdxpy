# cython: language_level=3
"""zhb.zip 盘后配置总包：下载、解压、解析。

zhb.zip 经 report file 协议（0x06B9）整体下发，内含 46 个 GBK 文本/二进制配置文件。
tdxhy.cfg 不在 zhb.zip 内，需单独经同一协议拉取。

用法::

    from tdxpy import TdxClient
    with TdxClient.auto() as c:
        df = c.zhb_stat()            # 全市场个股统计（PE/股息率/连涨连跌/区间涨跌幅）
        df = c.zhb_industry()        # 行业归属（通达信 T + 申万 X）
        df = c.zhb_sp_block()        # 大型指数成分（中证2000/1000/500 等）
"""

import io
import zipfile

import pandas as pd

__all__ = [
    "ZHB",
    "parse_tdxstat",
    "parse_tdxstat2",
    "parse_tdxzs",
    "parse_tdxbk",
    "parse_spblock",
    "parse_xgsg",
    "parse_tdxbjmore",
    "parse_tdxhy",
]


class ZHB:
    """zhb.zip 总包下载与缓存。

    首次调用 ``load()`` 下载并解压，后续调用直接返回缓存。
    盘后数据日内不变，实例生命周期内不重复拉取。
    """

    def __init__(self):
        self._files: dict[str, bytes] | None = None

    @property
    def loaded(self) -> bool:
        return self._files is not None

    def load(self, client) -> dict[str, bytes]:
        """下载 zhb.zip + tdxhy.cfg，解压成 dict{filename: bytes}。

        :param client: TdxClient 门面实例（用其 std 连接拉取）
        :return: 文件名 → 原始字节
        """
        if self._files is not None:
            return self._files

        api = client._ensure_hq()
        raw = api.get_report_file_by_size("zhb.zip")
        if len(raw) < 4 or raw[:4] != b"PK\x03\x04":
            raise ValueError(f"zhb.zip 下载异常：{len(raw)} 字节，非 ZIP 魔数")

        zf = zipfile.ZipFile(io.BytesIO(raw))
        files = {info.filename: zf.read(info.filename) for info in zf.infolist()}
        zf.close()

        # tdxhy.cfg 不在 zhb.zip 内，单独拉
        hy_raw = api.get_report_file_by_size("tdxhy.cfg")
        if len(hy_raw) == 0:
            raise ValueError("tdxhy.cfg 下载返回 0 字节，行业归属数据不可用")
        files["tdxhy.cfg"] = hy_raw

        self._files = files
        return files

    def invalidate(self):
        """清除缓存（强制下次重新下载）。"""
        self._files = None


def _gbk(text: bytes) -> str:
    return text.decode("gbk", errors="replace")


def _split_lines(text: str) -> list[str]:
    """按行分割，去空行和 # 注释行。"""
    return [ln.rstrip("\r") for ln in text.split("\n") if ln.strip() and not ln.startswith("#")]


def _f(s: str) -> float:
    """安全 float 解析，空/失败返回 0.0。"""
    try:
        return float(s)
    except (ValueError, TypeError):
        return 0.0


def _i(s: str) -> int:
    """安全 int 解析，空/失败返回 0。"""
    try:
        return int(float(s))
    except (ValueError, TypeError):
        return 0


def parse_tdxstat(raw: bytes) -> pd.DataFrame:
    """解析 tdxstat.cfg → 全市场个股综合统计。

    35 字段 ``|`` 分隔。已核验字段（10 只大市值股对照实盘）：
    [3]PE_TTM [5]连涨连跌天数 [6]涨跌幅% [9]静态市盈率 [10]股息率%
    [28]5日涨跌幅 [30]10日 [18]20日 [20]60日 [21]年初至今
    """
    lines = _split_lines(_gbk(raw))
    rows = []
    for ln in lines:
        f = ln.split("|")
        if len(f) < 12 or not f[1]:
            continue
        rows.append({
            "market": _i(f[0]),
            "code": f[1],
            "pe_ttm": _f(f[3]),
            "trend_days": _i(f[5]),
            "date": f[4],
            "change_pct": _f(f[6]),
            "pe_static": _f(f[9]),
            "div_yield": _f(f[10]),
            "chg_5d": _f(f[28]) if len(f) > 28 else 0.0,
            "chg_10d": _f(f[30]) if len(f) > 30 else 0.0,
            "chg_20d": _f(f[18]) if len(f) > 18 else 0.0,
            "chg_60d": _f(f[20]) if len(f) > 20 else 0.0,
            "chg_ytd": _f(f[21]) if len(f) > 21 else 0.0,
            "raw_fields": f,
        })
    return pd.DataFrame(rows)


def parse_tdxstat2(raw: bytes) -> pd.DataFrame:
    """解析 tdxstat2.cfg → 个股资金流向 + 板块归属。

    21 字段。已核验：[3]今日成交额(万) [5]昨日成交额(万)
    [13]板块指数代码 [16]IPO发行价 [17]52周最高 [18]52周最低
    """
    lines = _split_lines(_gbk(raw))
    rows = []
    for ln in lines:
        f = ln.split("|")
        if len(f) < 14 or not f[1]:
            continue
        rows.append({
            "market": _i(f[0]),
            "code": f[1],
            "date": f[2],
            "amount_today_wan": _f(f[3]),
            "amount_prev_wan": _f(f[5]),
            "block_index": f[13] if len(f) > 13 else "",
            "ipo_price": _f(f[16]) if len(f) > 16 else 0.0,
            "high_52w": _f(f[17]) if len(f) > 17 else 0.0,
            "low_52w": _f(f[18]) if len(f) > 18 else 0.0,
            "raw_fields": f,
        })
    return pd.DataFrame(rows)


def parse_tdxzs(raw: bytes) -> pd.DataFrame:
    """解析 tdxzs.cfg → 板块指数代码映射。

    6 字段：名称|指数代码|类型|子类型|flag|成分标识
    """
    lines = _split_lines(_gbk(raw))
    rows = []
    for ln in lines:
        f = ln.split("|")
        if len(f) < 2 or not f[0] or not f[1]:
            continue
        rows.append({
            "name": f[0],
            "index_code": f[1],
            "type": _i(f[2]) if len(f) > 2 else 0,
            "sub_type": _i(f[3]) if len(f) > 3 else 0,
            "ref": f[5] if len(f) > 5 else "",
        })
    return pd.DataFrame(rows)


def parse_tdxbk(raw: bytes) -> pd.DataFrame:
    """解析 tdxbk.cfg → 概念板块简称↔全称。

    4 字段：flag|简称|全称|flag2
    """
    lines = _split_lines(_gbk(raw))
    rows = []
    for ln in lines:
        f = ln.split("|")
        if len(f) < 3 or not f[1] or not f[2]:
            continue
        rows.append({"short": f[1], "full": f[2]})
    return pd.DataFrame(rows)


def parse_spblock(raw: bytes) -> pd.DataFrame:
    """解析 spblock.dat → 大型指数成分。

    格式：``#板块名`` 段头 + 7 位成分行（市场1位+代码6位）。
    """
    text = _gbk(raw)
    rows = []
    cur_name = None
    for ln in text.split("\n"):
        ln = ln.strip().rstrip("\r").strip("\x00")
        if not ln:
            continue
        if ln.startswith("#"):
            cur_name = ln[1:].strip()
            continue
        if cur_name and len(ln) == 7 and ln.isdigit():
            rows.append({"name": cur_name, "market": int(ln[0]), "code": ln[1:]})
    return pd.DataFrame(rows)


def parse_xgsg(raw: bytes) -> pd.DataFrame:
    """解析 xgsg.cfg → 新股申购。

    18 字段。已核验：[0]市场 [1]代码 [2]申购日期 [3]发行价 [14]名称
    """
    lines = _split_lines(_gbk(raw))
    rows = []
    for ln in lines:
        f = ln.split("|")
        if len(f) < 15 or not f[1]:
            continue
        rows.append({
            "market": _i(f[0]),
            "code": f[1],
            "date": f[2],
            "issue_price": _f(f[3]),
            "name": f[14],
            "raw_fields": f,
        })
    return pd.DataFrame(rows)


def parse_tdxbjmore(raw: bytes) -> pd.DataFrame:
    """解析 tdxbjmore.cfg → 北交所代码+名称。

    6 字段：市场|代码|类型|名称|flag|flag2
    """
    lines = _split_lines(_gbk(raw))
    rows = []
    for ln in lines:
        f = ln.split("|")
        if len(f) < 4 or not f[1]:
            continue
        rows.append({
            "market": _i(f[0]),
            "code": f[1],
            "type": _i(f[2]),
            "name": f[3],
        })
    return pd.DataFrame(rows)


def parse_tdxhy(raw: bytes) -> pd.DataFrame:
    """解析 tdxhy.cfg → 行业归属。

    6 字段：市场|代码|通达信行业(T)|||申万行业(X)
    """
    lines = _split_lines(_gbk(raw))
    rows = []
    for ln in lines:
        f = ln.split("|")
        if len(f) < 6 or not f[1]:
            continue
        rows.append({
            "market": _i(f[0]),
            "code": f[1],
            "tdx_hy": f[2],
            "sw_hy": f[5],
        })
    return pd.DataFrame(rows)
