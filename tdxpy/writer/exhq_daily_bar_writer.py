# cython: language_level=3
import struct
from pathlib import Path

from tdxpy.writer.base_writer import BaseWriter


class TdxExHqDailyBarWriter(BaseWriter):
    """
    写入通达信扩展市场日线（vipdoc/ds/lday/*.day，期货/指数/基金等）

    每条 32 字节 `<IffffIIf`，与 TdxExHqDailyBarReader 对应：
      date(u32 YYYYMMDD) | open,high,low,close(f32)
      | vol_in_stock 持仓量(u32) | vol(u32) | settlement 结算价(f32)

    字段分型：期货 b20-23=持仓量、b28-31=结算价，API Amount 恒 0；
    指数 27/62/68/69/70/102 的 b20-23=f32 成交额(百万元)——reader 输出 vol_in_stock=None +
    amount(元，已 ×1e6)，本 writer 由 amount ÷1e6 反算 f32 位写回，保证 reader→writer 往返无损
    （27 的 settlement=None 写 0.0）。铁律：全库成交额统一为元，落盘位仍按协议百万元。
    settlement=结算价（原拼音 jiesuan，2026-11-29 全改英文）。
    """

    FMT = "<IffffIIf"

    def _encode_row(self, dt, o, h, l, c, vol_in_stock, vol, settlement, amount=None):
        """编码一行。reader 分型后指数/27 行 vol_in_stock 或 settlement 为 None：
        - vol_in_stock=None + amount 非 None：b20-23 由 f32 amount 反算位型写回（往返无损）；
          amount 是元（reader 已 ×1e6），写盘前 ÷1e6 还原百万元 f32 位。
        - settlement=None：b28-31 写 0.0（27 金额型未知口径，读回仍是 None）。
        期货/其他：vol_in_stock=持仓量(int)、settlement=结算价，原样写回。
        """
        date_num = dt.year * 10000 + dt.month * 100 + dt.day
        if vol_in_stock is None:
            if amount is None:
                raise ValueError(
                    "vol_in_stock=None 且 amount=None：无法还原 b20-23 位（拒绝静默写 0 丢数）"
                )
            # 铁律：amount 单位元；b20-23 落盘是 f32 百万元，故 ÷1e6 还原位型（往返无损）。
            b20 = struct.unpack("<I", struct.pack("<f", float(amount) / 1e6))[0]
        else:
            b20 = int(vol_in_stock)
        return (
            date_num,
            float(o),
            float(h),
            float(l),
            float(c),
            b20,
            int(vol),
            float(settlement) if settlement is not None else 0.0,
        )

    def _last_date_num(self, filename):
        size = Path(filename).stat().st_size
        with open(filename, "rb") as f:
            f.seek(max(0, size - 32))
            rec = f.read(32)

        return struct.unpack_from("<I", rec, 0)[0]

    def write_df(self, df, filename, append=False):
        """
        写入 DataFrame
        :param df: index 为 DatetimeIndex，列 open/high/low/close/vol_in_stock/vol/settlement
        :param filename: 目标 .day 文件路径
        :param append: True=追加（要求日期递增）；False=覆盖写
        :return: 写入条数
        """
        if append and Path(filename).is_file():
            last = self._last_date_num(filename)
            first_dt = df.index[0]
            first_num = first_dt.year * 10000 + first_dt.month * 100 + first_dt.day
            if first_num <= last:
                raise ValueError(f"append 数据首日 {first_num} 不晚于文件最后日期 {last}，拒绝乱序写入")

        has_amount = "amount" in df.columns
        rows = [
            self._encode_row(
                idx, row.open, row.high, row.low, row.close,
                row.vol_in_stock, row.vol, row.settlement,  # settlement=结算价（原 jiesuan）
                row.amount if has_amount else None,
            )
            for idx, row in df.iterrows()
        ]
        payload = self.pack_records(self.FMT, rows)
        self._ensure_parent(filename)
        with open(filename, "ab" if append else "wb") as f:
            f.write(payload)

        return len(rows)
