# cython: language_level=3
from collections import OrderedDict
from pathlib import Path

import pandas as pd

from tdxpy.helper import is_index_code
from tdxpy.markets import StdMarket
from tdxpy.reader.base_reader import BaseReader
from tdxpy.reader.base_reader import TdxFileNotFoundException


class TdxLCMinBarReader(BaseReader):
    """
    读取通达信分钟数据（vipdoc/{sh,sz,bj}/minline/*.lc1、fzline/*.lc5，
    及 vipdoc/ds/minline|fzline/*.lc1|lc5 期货分钟线）

    每条 32 字节，低字节在前：
      00~01 日期 (u16, y*2048+m*100+d, 年份+2004)
      02~03 时间 (u16, h*60+m)
      04~07 开盘 (f32)    08~11 最高 (f32)
      12~15 最低 (f32)    16~19 收盘 (f32)
      20~23 字节依品种而异（2026-09 与 tqcenter API 逐值对照实测）：
        - 股票/基金等标准市场：amount 成交额 (f32, 单位元)  → market="stock"（默认）
        - 期货/扩展市场：vol_in_stock 持仓量 (u32, 单位手)   → market="futures"
      24~27 成交量 (u32, 股票单位股/期货单位手)
      28~31 保留 (恒 0)
    """

    def __init__(self, vipdoc_path=None, market="stock"):
        """
        :param vipdoc_path: tdx 的 vipdoc 目录
        :param market: "stock"(默认, 20~23字节为成交额f32) 或 "futures"(为持仓量u32)
        """
        super().__init__(vipdoc_path)
        self.market = market

    def parse_data_by_file(self, filename, market=None):
        """
        :param filename: .lc1/.lc5 文件路径
        :param market: None=用构造时的 self.market
        :return: list[OrderedDict]
        """
        if not Path(filename).is_file():
            raise TdxFileNotFoundException(f"no tdx kline data, please check path {filename}")

        if market is None:
            market = self.market
        # 指数分钟级 vipdoc 文件（.lc1/.lc5）的 vol 位实为成交额/100，无成交量语义。
        # 方案 A：指数且 stock 模式 vol=None，真值已在 amount 列（row[6]，元）。
        # 2026-11-28 判定统一走 helper.is_index_code（权威号段表 + market 维度，未知段 raise）。
        # 只 import helper/markets，禁 import client（避免循环依赖）。
        path = Path(filename)
        code = path.stem
        # 真实 vipdoc 文件名带市场前缀（sh000001.lc5 / sz399001.lc5，QUICK_REFERENCE 示例
        # 也是 sh600000.lc1 前缀式）——先剥离 sh/sz/bj 前缀，避免 code[:2]='sh' 漏判指数
        # （2026-11-28 四路复审数据路抓出的静默错数据：成交额/100 被当成交量输出）。
        # 裸名（000001.lc5）保持兼容。
        if len(code) > 6 and code[:2].lower() in ("sh", "sz", "bj") and code[2:].isdigit():
            code = code[2:]
        # 市场目录可能在 parent 或 parent.parent（vipdoc/sh/minline/xxx.lc5）
        market_dir = ""
        for part in reversed(path.parts[:-1]):
            if part.lower() in ("sh", "sz", "bj"):
                market_dir = part.lower()
                break
        # 指数候选前缀按市场维度分组（权威已登记指数段的前缀超集，新增段须同步）。
        # 非候选段是「确定非指数」（如 sz 目录的 899001——SZ 指数只有 39 段），
        # 不是未知分支，保留 vol（守门测试）。
        prefix_by_market = {
            StdMarket.SH: ("00", "88", "99"),
            StdMarket.SZ: ("39",),
            StdMarket.BJ: ("89",),
        }
        all_index_prefixes = ("00", "88", "99", "39", "89")
        if market_dir:
            std_market = StdMarket(market_dir)
            suspected_index = code[:2] in prefix_by_market[std_market]
        else:  # 无目录无法确定市场 → 用全前缀超集触发 fail-closed
            std_market = None
            # 009 已按号段表登记 SH_BOND（非指数），排除以免错报"指数段"
            suspected_index = code[:2] in all_index_prefixes and code[:3] != "009"
        # 候选段但路径无市场目录 → 静默保留 row[7] 会把「成交额/100」当成交量
        # 输出（错误语义传递）。显式报错；期货模式/非指数段仍可读。
        if market == "stock" and suspected_index and not market_dir:
            raise ValueError(
                f"vipdoc 候选指数段代码 {code} 的路径缺市场目录（sh/sz/bj），无法判定指数段："
                f"{filename}——请提供完整 vipdoc 路径，避免成交额被当作成交量输出"
            )
        # 只对候选段调权威口径确认；期货模式短路，非候选段不查 get_security_type。
        index_like = (
            std_market is not None
            and market == "stock"
            and suspected_index
            and is_index_code(std_market, code)
        )
        # 20~23 字节类型不同：股票=成交额f32；期货=持仓量u32（其余字段一致）
        fmt = "<HHfffffII" if market == "stock" else "<HHffffIII"
        content = Path(filename).read_bytes()
        raw_li = self.unpack_records(fmt, content)

        data = []
        for row in raw_li:
            year, month, day = self._parse_date(row[0])
            hour, minute = self._parse_time(row[1])

            item = OrderedDict(
                [
                    ("date", f"{year:04d}-{month:02d}-{day:02d} {hour:02d}:{minute:02d}"),
                    ("year", year),
                    ("month", month),
                    ("day", day),
                    ("hour", hour),
                    ("minute", minute),
                    ("open", row[2]),
                    ("high", row[3]),
                    ("low", row[4]),
                    ("close", row[5]),
                ]
            )
            if market == "stock":
                item["amount"] = row[6]
            else:
                item["vol_in_stock"] = row[6]
            item["vol"] = None if index_like else row[7]
            data.append(item)

        return data

    def get_df(self, code_or_file, market=None, **kwargs):
        """
        :param code_or_file: 文件路径（或代码，配合 vipdoc_path）
        :param market: "stock"/"futures"，None=用构造时的 self.market
        :return: pd.DataFrame，index=datetime
        """
        df = pd.DataFrame(data=self.parse_data_by_file(code_or_file, market))
        df.index = pd.to_datetime(df.date)
        cols = ["open", "high", "low", "close", "amount", "vol"]
        if (market or self.market) == "futures":
            cols = ["open", "high", "low", "close", "vol_in_stock", "vol"]

        return df[cols]
