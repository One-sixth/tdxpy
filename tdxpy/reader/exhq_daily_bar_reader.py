# cython: language_level=3
import struct
from pathlib import Path

import pandas as pd

from tdxpy.reader.base_reader import BaseReader
from tdxpy.reader.base_reader import TdxFileNotFoundException

#: EX 日线 b20-23 位经 oracle 逐值确证为 **f32 成交额(百万元)** 的市场。
#: 62 CSI / 102 CNI / 27 HK_INDEX（2026-11-28 全谱交叉）+ 68/69/70（2026-11-29 oracle：
#: 17 标的×3 市场快照 amount 误差 4.5e-8、1803/1803 跨市场字节同一性）。
#: reader 旧按 u32 读出 ~1.2e9 垃圾值——方案 A：重解为 amount，**×1e6 转元**（铁律：全库
#: 成交额统一为元），vol_in_stock=None。注意 f32 原值单位是百万元，不是元（旧注释「元」为
#: 循环论证误标：指数 TQ Amount 的量纲是百亿元，不是万元）。
_VIPDOC_F32_AMOUNT_MARKETS = frozenset({27, 62, 68, 69, 70, 102})
#: 27 的 b28-31 settlement 位双时期：SMALL(1997~2008, 2699 行)=前一交易日 close（合法前收，
#: 精确 2699/2699）；BIG(2024-03~2026-06, 555 行)=金额型巨额（HSI≈2.31e9），jz/TQ_Amount
#: 中位 7.44e7、CV 27.92% 无固定倍率（旧"6.88e7~7.43e7"后段子样本作废，两假说已证伪）。
#: 两时期正面口径未闭环 → 统一清 None（安全、无误标），不写 amount 避免污染 f32 成交额。
#: 实验数据见 `untrack/investigation/语义列实验数据台账.md` 第3章。
_VIPDOC_SETTLEMENT_AMOUNT_MARKETS = frozenset({27})


def _market_from_filename(filename):
    """从 `{market}#{code}.day` 文件名提取 EX market id；非该格式显式报错（fail-closed）。"""
    stem = Path(filename).stem
    if "#" not in stem:
        raise ValueError(
            f"EX 日线文件名须为 {{market}}#{{code}}.day 格式（如 62#000300.day），"
            f"收到 {stem!r}——无法判定 market 做字段分型，拒绝静默猜测"
        )
    head = stem.split("#", 1)[0]
    if not head.isdigit():
        raise ValueError(f"EX 日线文件名市场前缀须为数字，收到 {head!r}（{stem!r}）")
    return int(head)


class TdxExHqDailyBarReader(BaseReader):
    """
    读取通达信扩展市场日线（vipdoc/ds/lday/*.day，期货/中证指数/基金等）

    每条 32 字节，低字节在前（2026-09 与 tqcenter API 逐值对照实测）：
      00~03 日期 (u32, YYYYMMDD)
      04~07 开盘 (f32)   08~11 最高 (f32)
      12~15 最低 (f32)   16~19 收盘 (f32)
      20~23 vol_in_stock / 成交额位（按市场分型，见下）
      24~27 vol 成交量 (u32)
      28~31 settlement 结算价位（按市场分型，见下）

    字段分型（2026-11-28 全谱 oracle 定案，方案 A 错误语义不传递）：
    - 期货（28/29/30/47/66 等）：b20-23=持仓量(u32 手)、b28-31=结算价(f32)，原样保留。
    - 指数 27/62/68/69/70/102：b20-23 实为 **f32 成交额(百万元)**，旧按 u32 读得 ~1.2e9
      垃圾值——重解为末尾 amount 列并 **×1e6 转元**（铁律：全库成交额统一为元），
      vol_in_stock=None；成交量仍在 b24-27 vol。
    - 27 HK_INDEX：b28-31 settlement 是金额型巨额（倍率未闭环）→ settlement=None。
    - 68/69/70 已由 oracle 确证同形态（2026-11-29），纳入 f32 分型。
    get_df 追加末尾 amount 列（元）；期货/其他市场 amount=None。
    """

    def parse_data_by_file(self, filename):
        """
        按文件名解析内容
        :param filename:
        :return:
        """
        if not Path(filename).is_file():
            raise TdxFileNotFoundException(f"no tdx kline data, please check path {filename}")

        content = Path(filename).read_bytes()
        content = self.unpack_records("<IffffIIf", content)  # noqa

        return content

    def get_df(self, code_or_file, **kwargs):
        """
        转换 pd.DataFrame 格式
        :param code_or_file:
        :param kwargs:
        :return:
        """
        market = _market_from_filename(code_or_file)
        f32_amount = market in _VIPDOC_F32_AMOUNT_MARKETS
        clear_settlement = market in _VIPDOC_SETTLEMENT_AMOUNT_MARKETS

        columns = ["date", "open", "high", "low", "close", "vol_in_stock", "vol", "settlement", "amount"]  # noqa
        # iron rule: amount 单位=元; f32 原值是百万元, 由 _df_convert ×1e6 转元.
        data = [self._df_convert(row, f32_amount, clear_settlement)
                for row in self.parse_data_by_file(code_or_file)]

        df = pd.DataFrame(data=data, columns=columns)
        df.index = pd.to_datetime(df.date)
        # settlement=结算价（原拼音 jiesuan，2026-11-29 全改英文）
        df = df[["open", "high", "low", "close", "vol_in_stock", "vol", "settlement", "amount"]]  # noqa

        return df

    @staticmethod
    def _df_convert(row, f32_amount=False, clear_settlement=False):
        """
        原始行 → (datestr, open, high, low, close, vol_in_stock, vol, settlement, amount)

        f32_amount=True（指数市场）：b20-23 按 f32 重解为成交额(百万元)并 ×1e6 转元，
            vol_in_stock=None（铁律：amount 单位元）。
        clear_settlement=True（27）：settlement 金额型未知口径 → None。
        期货/其他：vol_in_stock=持仓量(u32)、settlement=结算价保留、amount=None。
        """
        t_date = str(row[0])
        datestr = t_date[:4] + "-" + t_date[4:6] + "-" + t_date[6:]

        variant_4 = row[5]  # b20-23 原始载荷位：期货=持仓量 u32 / 指数=f32 成交额百万元
        settlement = row[7]  # 结算价（原拼音 jiesuan）
        amount = None
        if f32_amount:
            # 铁律：成交额统一为元。b20-23 f32 原值单位是百万元（oracle 确证），×1e6 转元。
            amount = struct.unpack("<f", struct.pack("<I", variant_4))[0] * 1e6
            variant_4 = None
        if clear_settlement:
            settlement = None

        return (datestr, row[1], row[2], row[3], row[4], variant_4, row[6], settlement, amount)
