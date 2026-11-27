# cython: language_level=3
import struct
from collections import OrderedDict

from tdxpy.helper import get_price, get_security_coefficient, is_index_code
from tdxpy.logger import logger
from tdxpy.parser.base import BaseParser


class GetMinuteTimeData(BaseParser):
    """当日分时（0x051D）。

    2026-10-19 新格式破解（new 式握手会话下响应升级，实测 13 品种）：
      [num u16][变长头部 58~75B][记录流]
      - 头部：[2:4]=00 00、[4]=market u8、[5:11]=code ASCII6、[11:]=varint 摘要流
        （含 close×系数锚点、vol 总量、amount 等；除锚点外字段语义未定）
      - 记录流与 0x0FB4 完全同构：num 组 (price_diff, rev1, vol) varint 三元组，
        price 差分累积 ×coefficient
    解析算法（不依赖头部固定长度）：扫描记录起点 off——三元组流精确对齐到包尾、
    全部 vol ≥ 0、且差分累积收盘价（cum[-1]）出现在头部 varint 流中（锚点自检）。
    legacy 模式（老三条 SETUP 会话）下服务器仍返回旧格式（头部 6B：num+preclose f32），
    由 _try_legacy_layout 兜底解析。
    """

    def __init__(self, client, lock=None):
        super().__init__(client, lock)
        self.coefficient = 0.01

    def setParams(self, market, code):
        """
        设置参数
        :param market: 市场
        :param code: 代码
        """
        # 2026-09-16 修复：coefficient 判定必须在 encode 之前用原始 str code
        # （bytes 经 str() 变 "b'601919'" → 恒 NotImplementedError → 恒 fallback 0.01）
        self.coefficient = get_security_coefficient(market=market, code=code)

        # 指数帧头有锚点但与累积末值差 1~9 raw，严格相等失败 → 须放宽起点自检（2026-11-28 实证）。
        # 2026-11-28 判定统一走 helper.is_index_code（权威号段表 + market 维度，未知段 raise）。
        # 禁止静默兜底：try 只包 int(market) 合法性检查；is_index_code 调用在 try 外、raise 原样冒出。
        # 注：非法 market 在上方 get_security_coefficient 已抛 NotImplementedError，本 except 为方案要求的防御冗余。
        try:
            int(market)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"指数段判定需要合法 market（0/1/2），收到 {market!r}") from exc
        self.index_like = is_index_code(market, code)

        if type(code) is str:
            code = code.encode("utf-8")

        pkg = bytearray.fromhex("0c 1b 08 00 01 01 0e 00 0e 00 1d 05")
        pkg.extend(struct.pack("<H6sI", market, code, 0))

        self.send_pkg = pkg

    # ------------------------------------------------------------------
    # 记录流解码
    # ------------------------------------------------------------------

    @staticmethod
    def _decode_trips(body, num, off):
        """从 off 起解码 num 组 (price_diff, rev1, vol)；任何异常/不对齐返回 None。"""
        pos, trips = off, []
        try:
            for _ in range(num):
                p, pos = get_price(body, pos)
                r, pos = get_price(body, pos)
                v, pos = get_price(body, pos)
                trips.append((p, r, v))
        except (IndexError, struct.error):
            return None
        if pos != len(body):
            return None
        return trips

    @staticmethod
    def _header_varints(body, limit):
        """收集头部区 [12, limit) 的 varint 值集合（锚点自检用）。"""
        vals, pos = [], 12
        while pos < limit:
            try:
                v, pos = get_price(body, pos)
            except (IndexError, struct.error):
                break
            vals.append(v)
        return vals

    def _locate_records(self, body, num, strict=True):
        """扫描记录起点：精确对齐 + vol≥0 + close 锚点自检（cum[-1] ∈ 头部值集合）。

        头部含负值/大数摘要字段，锚点取正的收盘 raw 值；810/82 段固收品种
        价格贴面值、差分恒 0 时 cum[-1] 即绝对价 raw（如 1007440），同样命中锚点。
        返回 (off, trips)；无合格 off 返回 None。

        ``strict=False``：指数帧头**有** close 锚点，但与累积末值差 1~9 raw（跨通道
        舍入噪声），精确相等自检不过（2026-11-28 实证）。此时收集全部「精确对齐 +
        vol≥0 + 收盘 raw>0」的候选，取价格序列最平滑（归一化最大单步跳幅最小）的一个。
        平滑度只算相邻差分——首笔 cum[0] 是绝对价位（开盘价）、不是跳幅，计入会错选
        切进首 varint 的起点（末价 3606→159，2026-11-28 修复）。
        """
        candidates = []
        for off in range(12, 130):
            trips = self._decode_trips(body, num, off)
            if trips is None:
                continue
            if any(v < 0 for _, _, v in trips):
                continue
            cum, last = [], 0
            for p, _, _ in trips:
                last += p
                cum.append(last)
            close_raw = cum[-1] if cum else None
            if close_raw is None or close_raw <= 0:
                continue
            if close_raw in self._header_varints(body, off):
                return off, trips
            if not strict:
                candidates.append((off, trips, cum))
        if not strict and candidates:
            def _smoothness(item):
                cum = item[2]
                # cum[0] 是首笔绝对价位（开盘价），不是跳幅——计入会奖励错位起点
                steps = [abs(cum[i] - cum[i - 1]) for i in range(1, len(cum))] or [0]
                return max(steps) / max(1, abs(cum[-1]))

            best = min(candidates, key=_smoothness)
            return best[0], best[1]
        return None

    # ------------------------------------------------------------------
    # 旧格式（legacy 会话）兜底
    # ------------------------------------------------------------------

    def _try_legacy_layout(self, body):
        """旧格式：num u16@0 + preclose f32@[2:6] + 记录流@6。

        判据：记录流从 6 起精确对齐到包尾。f32 合理范围（0.01~1e5）仅辅助，
        不作为主判据（6B 头版本无 market/code 字段，preclose 可能落到其他语义）。
        """
        if len(body) < 8:
            return None
        preclose = struct.unpack("<f", body[2:6])[0]
        if not (0.01 <= preclose <= 1e5):
            return None
        (num,) = struct.unpack("<H", body[:2])
        return self._decode_trips(body, num, 6)

    # ------------------------------------------------------------------
    # 响应解析
    # ------------------------------------------------------------------

    def parseResponse(self, body_buf):
        num = struct.unpack("<H", body_buf[:2])[0]
        body = bytes(body_buf)

        trips = None
        located = self._locate_records(body, num, strict=True)
        if not located and getattr(self, "index_like", False):
            # 指数锚点非精确相等：放宽自检，取相邻差分最平滑的精确对齐候选
            located = self._locate_records(body, num, strict=False)
            if located:
                logger.info(f"0x051D 指数帧放宽锚点自检命中，记录起点 off={located[0]}")
        if located:
            _, trips = located
        else:
            # 新式握手老服务器（或未来回滚）兼容：旧 6B 头布局
            trips = self._try_legacy_layout(body)

        if trips is None:
            logger.error(
                f"0x051D 响应解析失败：len={len(body)} num={num}——"
                "记录起点扫描与旧格式兜底均未命中（服务器格式再变？请存原始响应排查）"
            )
            return []

        prices, last = [], 0
        # 指数分时 0x051D 的 variant_3 位实为成交额/10000（万元），无成交量语义。
        # 方案 A：指数 vol=None、新增 amount=variant_3×10000（元）；个股/ETF vol 是真手数，保留。
        index_like = getattr(self, "index_like", False)
        for p, _, variant_3 in trips:
            last += p
            prices.append(
                OrderedDict(
                    [
                        ("price", float(last) * self.coefficient),
                        ("vol", None if index_like else variant_3),
                        ("amount", variant_3 * 10000 if index_like else None),
                    ]
                )
            )

        return prices
