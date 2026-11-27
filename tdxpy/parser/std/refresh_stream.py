# cython: language_level=3
"""0x0547 行情增量刷新（订阅推送通道，std 7709 专属命令）。

2026-11-10 自 eltdx v3.3.3 协议提炼并在 STD_SERVERS 池实测打通（协议/盘中推送/
21 品种矩阵/EX 负例/池抽样五轮探测，探测脚本 tmp_tdx_probe/probe_0547*.py，
协议全规格见知识库《数据获取经验》0x0547 节）。

协议要点：
- 请求帧 12B 头: ``0x0C | msg_id u32 LE | 0x01 | len u16 | len u16 | 0x0547 u16 LE | payload``
- **msg_id 路由规则（0x0547 专属）**：请求 msg_id = ``0x0029_0000 | seq``（seq 从 1 起，
  单连接槽 65535 次耗尽须重建连接）；``0x00290000`` 保留给服务端主动推送帧。
  用普通 msg_id 服务端不会主动推送。
- payload: ``count u16 LE + N × [market u8 | code 6B ASCII | cursor u32 LE]``（每条 11B）
- 响应 body 逐字节 XOR 0x93 解码；解码后 ``count u16 + N 条变长记录``
- 多记录按 ``[market u8 + code 6B]`` 7B marker 在流中定位分割；
  **无效/无数据代码服务端静默跳过不占记录**——消费方必须按返回记录的 code 对齐
- 单条记录: market u8 | code 6B | active u16 | 5×varint 价格差分（current 为基，
  其余相对 current）| update_time_raw u32 LE（游标，服务端日内时刻，非单调序号，
  次日早盘变小也须跟随更新）| status/total_hand/cur_hand varint | amount u32（get_volume
  浮点编码）| inside/outer/unknown/open_amount varint | 5 组盘口 [buy_delta|sell_delta|
  buy_vol|sell_vol]（盘口价差相对 current）
- 价格还原: ``price = delta_raw × coefficient``（coefficient = get_security_coefficient
  代码段系数：股票/指数 0.01、ETF/B股 0.001、转债/逆回购 0.0001）。
  与 eltdx 的 milli/divisor 公式在 ``raw % 10 == 0`` 时逐位等价（服务端按品种
  最小变动单位发放 raw，实测恒满足）；Python 保留全精度不做整数截断
"""

import struct
from collections import OrderedDict

from tdxpy.exceptions import TdxFunctionCallError
from tdxpy.helper import get_price
from tdxpy.helper import get_security_coefficient
from tdxpy.helper import get_volume
from tdxpy.parser.base import BaseParser
from tdxpy.tick_fields import classify_std_asset

#: 0x0547 请求消息路由段（高 16 位 0x0029，低 16 位为请求序号，0 保留给推送）
MSG_ID_ROUTE = 0x0029_0000
#: 服务端主动推送帧 msg_id
PUSH_MSG_ID = 0x0029_0000
#: 命令号
CMD_REFRESH_STREAM = 0x0547
#: 单次请求代码数上限（服务端对超限请求静默截断，客户端硬限制防丢数据）
MAX_CODES_PER_REQUEST = 100
#: 单连接槽刷新请求序号上限（耗尽须重建连接）
SEQ_LIMIT = 0xFFFF


class RefreshSeqExhaustedError(TdxFunctionCallError):
    """单连接槽的 0x0547 刷新序号耗尽（65535 次），须重建连接。"""


def encode_refresh_payload(items):
    """构造 0x0547 payload：``count u16 + N × [market u8 + code 6s + cursor u32]``。

    :param items: [(market, code, cursor), ...]，cursor 首刷用 0，续期用该代码
        最后收到的 update_time_raw；超出 100 只 raise（服务端对超限请求静默截断）
    """
    if not items:
        raise ValueError("0x0547 至少需要 1 个代码")
    if len(items) > MAX_CODES_PER_REQUEST:
        raise ValueError(
            f"0x0547 单次最多 {MAX_CODES_PER_REQUEST} 个代码，收到 {len(items)}——请拆分请求"
        )

    payload = bytearray(struct.pack("<H", len(items)))
    for market, code, cursor in items:
        if not isinstance(market, int) or isinstance(market, bool):
            raise ValueError(f"market 须为 int（0=深 1=沪 2=北），收到 {type(market).__name__}: {market!r}")
        if isinstance(code, str):
            code = code.encode("ascii")
        if len(code) != 6:
            raise ValueError(f"代码须为 6 字节 ASCII: {code!r}")
        payload.extend(struct.pack("<B6sI", market, code, cursor))

    return bytes(payload)


def decode_refresh_body(body_buf, items):
    """解析 0x0547 响应 body（XOR 0x93 解码 + marker 分割 + 逐条解析）。

    :param body_buf: 响应 body（未解码）
    :param items: 发起请求时的 [(market, code, cursor), ...]，供 marker 分割定序
    :return: list[OrderedDict]，每只返回记录含 market/code/active/五档/游标等；
        服务端对无效代码静默跳过，因此返回条数可能少于请求数
    """
    decoded = bytes(b ^ 0x93 for b in body_buf)
    if len(decoded) < 2:
        raise ValueError(f"0x0547 响应过短: {len(decoded)} 字节")

    (count,) = struct.unpack_from("<H", decoded, 0)
    if count == 0:
        if len(decoded) != 2:
            raise ValueError(
                f"0x0547 空响应携带尾随字节: {len(decoded) - 2} 字节（预期仅 count 头）"
            )
        return []

    stream = decoded[2:]
    records_raw = _split_records(stream, items, count)
    return [_parse_refresh_record(rec) for rec in records_raw]


def _split_records(stream, items, count):
    """按 [market u8 + code 6B] marker 在解码流中切分 count 条变长记录。

    count==1 时整段即单条记录，无需 marker 定位。
    """
    if count == 1:
        return [stream]

    markers = []
    for item in items:
        # 兼容 (market, code) 与 (market, code, cursor) 两种形态（订阅层传 2 元组）
        market, code = item[0], item[1]
        code_b = code.encode("ascii") if isinstance(code, str) else code
        markers.append(struct.pack("<B6s", market, code_b))

    starts = [0]
    search_from = 7  # 首条记录自身头部（7B marker）之后才可能出现的下一条 marker
    while len(starts) < count:
        positions = []
        for marker in markers:
            pos = stream.find(marker, search_from)
            if pos != -1:
                positions.append(pos)
        if not positions:
            raise ValueError(
                f"0x0547 多记录 marker 定位失败（声称 {count} 条，已定位 {len(starts)} 条）"
            )
        nxt = min(positions)
        starts.append(nxt)
        search_from = nxt + 7

    return [stream[a:b] for a, b in zip(starts, starts[1:] + [len(stream)])]


def _parse_refresh_record(rec):
    """解析单条刷新记录（变长；价格为 varint 原始值 × 代码段系数）。

    返回 OrderedDict，字段风格对齐 get_security_quotes（price/last_close/open/high/low/
    servertime + 订阅专属 update_time_raw/盘口五档/内外盘等）。
    """
    if len(rec) < 9:
        raise ValueError(f"0x0547 记录过短: {len(rec)} 字节")

    market = rec[0]
    code = rec[1:7].decode("ascii")
    active = struct.unpack_from("<H", rec, 7)[0]
    coefficient = get_security_coefficient(market=market, code=code)
    pos = 9

    def _varint(offset):
        try:
            value, offset = get_price(rec, offset)
        except IndexError as exc:
            raise ValueError(f"0x0547 记录 varint 越界（截断/畸形流）: offset={offset}") from exc
        return value, offset

    price_raw, pos = _varint(pos)
    last_close_diff, pos = _varint(pos)
    open_diff, pos = _varint(pos)
    high_diff, pos = _varint(pos)
    low_diff, pos = _varint(pos)

    (update_time_raw,) = struct.unpack_from("<I", rec, pos)
    pos += 4

    status_raw, pos = _varint(pos)
    total_hand, pos = _varint(pos)
    cur_hand, pos = _varint(pos)

    (amount_raw,) = struct.unpack_from("<I", rec, pos)
    pos += 4
    amount = get_volume(amount_raw)

    inside_dish, pos = _varint(pos)
    outer_disc, pos = _varint(pos)
    unknown_after_outer, pos = _varint(pos)
    open_amount_raw, pos = _varint(pos)

    buy_levels = []
    sell_levels = []
    for _ in range(5):
        bid_diff, pos = _varint(pos)
        ask_diff, pos = _varint(pos)
        # 一档量原始载荷：个股=挂单量、指数=涨跌家数（variant_6，多义勿当固定挂单量）
        variant_6_bid, pos = _varint(pos)
        variant_6_ask, pos = _varint(pos)
        buy_levels.append(
            OrderedDict(
                [
                    ("bid_price", round((price_raw + bid_diff) * coefficient, 6)),
                    ("bid_vol", variant_6_bid),
                ]
            )
        )
        sell_levels.append(
            OrderedDict(
                [
                    ("ask_price", round((price_raw + ask_diff) * coefficient, 6)),
                    ("ask_vol", variant_6_ask),
                ]
            )
        )

    tail_raw = bytes(rec[pos:])

    servertime = (
        f"{update_time_raw // 10000:02d}:{update_time_raw // 100 % 100:02d}:{update_time_raw % 100:02d}"
    )

    # 指数盘口字段语义错位（2026-11-27 实证，同 0x053E）：buy_levels[0].bid_vol /
    # sell_levels[0].ask_vol 实为涨跌家数、其余档位与 cur_vol 无效。按「错误语义不传递」：
    # 指数行嵌套五档整体置 None、cur_vol 置 None，真值写入新增 up_count/down_count；
    # 个股行全保留。判定用 classify_std_asset（权威，含 SH 881 全段）。
    is_index = classify_std_asset(market, code) == "index"
    row = OrderedDict(
        [
            ("market", market),
            ("code", code),
            ("active", active),
            ("price", round(price_raw * coefficient, 6)),
            ("last_close", round((price_raw + last_close_diff) * coefficient, 6)),
            ("open", round((price_raw + open_diff) * coefficient, 6)),
            ("high", round((price_raw + high_diff) * coefficient, 6)),
            ("low", round((price_raw + low_diff) * coefficient, 6)),
            ("servertime", servertime),
            ("update_time_raw", update_time_raw),
            ("status_raw", status_raw),
            ("vol", total_hand),
            ("cur_vol", cur_hand),
            ("amount", amount),
            ("amount_raw", amount_raw),
            ("s_vol", inside_dish),
            ("b_vol", outer_disc),
            ("reversed_bytes2", unknown_after_outer),
            ("open_amount_raw", open_amount_raw),
            ("buy_levels", buy_levels),
            ("sell_levels", sell_levels),
            ("tail_raw", tail_raw),
        ]
    )
    if is_index:
        row["up_count"] = buy_levels[0]["bid_vol"] if buy_levels else None
        row["down_count"] = sell_levels[0]["ask_vol"] if sell_levels else None
        row["buy_levels"] = None
        row["sell_levels"] = None
        row["cur_vol"] = None
    else:
        row["up_count"] = None
        row["down_count"] = None
    return row


class RefreshStreamCmd(BaseParser):
    """0x0547 单次增量刷新：请求 [(market, code, cursor)]，返回刷新记录列表。

    订阅式持续接收（推送游标续期/派发循环）见 :mod:`tdxpy.subscription`；
    本命令只负责一问一答的单次刷新。msg_id 路由与 seq 配额由所属 API 实例管理
    （``api.next_refresh_seq()``），同一连接槽耗尽 65535 次后须重建连接。
    """

    def setParams(self, items):
        """构造 0x0547 请求帧。

        :param items: [(market, code, cursor), ...]；首刷 cursor=0，续期传该代码
            最近一次 update_time_raw；单次 ≤100 只
        """
        payload = encode_refresh_payload(items)
        self._requested_items = list(items)

        if self.api is None:
            raise ValueError("RefreshStreamCmd 须经 API._cmd() 工厂创建（需要 api 注入 seq 配额）")
        seq = self.api.next_refresh_seq()
        msg_id = MSG_ID_ROUTE | seq

        length = len(payload) + 2
        head = b"\x0c" + struct.pack("<IBHHH", msg_id, 0x01, length, length, CMD_REFRESH_STREAM)
        self.send_pkg = head + payload

    def parseResponse(self, body_buf):
        """解析响应 body，返回 list[OrderedDict]（无效代码被服务端静默跳过）。"""
        return decode_refresh_body(bytes(body_buf), self._requested_items)
