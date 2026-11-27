# cython: language_level=3
import struct
from collections import OrderedDict

from tdxpy.helper import get_datetime
from tdxpy.helper import get_volume
from tdxpy.parser.base import BaseParser

XDXR_CATEGORY_MAPPING = {
    1: "除权除息",
    2: "送配股上市",
    3: "非流通股上市",
    4: "未知股本变动",
    5: "股本变化",
    6: "增发新股",
    7: "股份回购",
    8: "增发新股上市",
    9: "转配股上市",
    10: "可转债上市",
    11: "扩缩股",
    12: "非流通股缩股",
    13: "送认购权证",
    14: "送认沽权证",
}


class GetXdXrInfo(BaseParser):
    def setParams(self, market, code):
        """
        设置参数
        :param market: 市场
        :param code: 股票代码
        """
        if type(code) is str:
            code = code.encode("utf-8")

        pkg = bytearray.fromhex("0c 1f 18 76 00 01 0b 00 0b 00 0f 00 01 00")
        pkg.extend(struct.pack("<B6s", market, code))

        self.send_pkg = pkg

    def parseResponse(self, body_buf):
        """
        解析返回结果
        :param body_buf:
        :return:
        """
        pos = 0

        if len(body_buf) < 11:
            return []

        pos += 9  # skip 9
        (num,) = struct.unpack("<H", body_buf[pos : pos + 2])

        pos += 2
        rows = []

        def _get_v(v):
            if v == 0:
                return 0

            return get_volume(v)

        for _ in range(num):
            pos += 7
            pos += 1

            year, month, day, hour, minute, pos = get_datetime(9, body_buf, pos)
            (category,) = struct.unpack("<B", body_buf[pos : pos + 1])
            pos += 1

            share_lockup = None
            float_shares_before, float_shares_after, total_shares_before, total_shares_after = None, None, None, None
            bonus_share, dividend, allot_share, allot_price = None, None, None, None
            split_ratio, new_price = None, None

            if category == 1:
                dividend, allot_price, bonus_share, allot_share = struct.unpack("<ffff", body_buf[pos : pos + 16])
            elif category in [11, 12]:
                _, _, share_lockup, _ = struct.unpack("<IIfI", body_buf[pos : pos + 16])
            elif category in [13, 14]:
                new_price, _, split_ratio, _ = struct.unpack("<fIfI", body_buf[pos : pos + 16])
            else:
                float_shares_before_raw, total_shares_before_raw, float_shares_after_raw, total_shares_after_raw = struct.unpack(
                    "<IIII", body_buf[pos : pos + 16]
                )
                float_shares_before = _get_v(float_shares_before_raw)
                float_shares_after = _get_v(float_shares_after_raw)
                total_shares_before = _get_v(total_shares_before_raw)
                total_shares_after = _get_v(total_shares_after_raw)

            pos += 16

            # 2026-11-29 拼音字段全改英文（注释=中文语义，便于识别）
            row = OrderedDict(
                [
                    ("year", year),
                    ("month", month),
                    ("day", day),
                    ("category", category),
                    ("name", self.get_category_name(category)),
                    ("dividend", dividend),  # 分红（原 fenhong）
                    ("allot_price", allot_price),  # 配股价（原 peigujia）
                    ("bonus_share", bonus_share),  # 送转股（原 songzhuangu）
                    ("allot_share", allot_share),  # 配股（原 peigu）
                    ("share_lockup", share_lockup),  # 锁定期（原 suogu）
                    ("float_shares_before", float_shares_before),  # 盘前流通股本（原 panqianliutong）
                    ("float_shares_after", float_shares_after),  # 盘后流通股本（原 panhouliutong）
                    ("total_shares_before", total_shares_before),  # 盘前总股本（原 qianzongguben）
                    ("total_shares_after", total_shares_after),  # 盘后总股本（原 houzongguben）
                    ("split_ratio", split_ratio),  # 拆分比例（原 fenshu）
                    ("new_price", new_price),  # 行权价（原 xingquanjia）
                ]
            )
            rows.append(row)

        return rows

    @staticmethod
    def get_category_name(category_id):
        """
        获取分类名称
        如果配置内没有，则返回 category_id
        :param category_id:
        :return: mixed
        """
        return XDXR_CATEGORY_MAPPING.get(category_id, str(category_id))
