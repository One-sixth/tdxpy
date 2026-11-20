# -*- coding: utf-8 -*-
"""采集「字段语义锚点」基线 → tests/fixtures/field_anchors.json

与 tests/test_anchor_matrix.py 的分工：
  - anchor_matrix 守护「历史 K 线数值不变」（95 格）；
  - 本文件守护「字段语义不变」——品种分型、逐笔解码列、EX 第 5 字段分型、
    退市 prev_close、MAC 分时持仓量等 2026-11 解明的新结论。

三层锚点：
  1. decode：纯函数黄金样本（decode_tick_fields 的输入→输出冻结），离线可跑；
  2. online：固定历史日期的真实响应取值（逐笔/分时/区间 K 线/退市线），联网跑；
  3. identities：跨源恒等式（EX 成交额恒等式、退市 prev_close 链、std↔MAC 同源），
     不依赖绝对值，天然抗基本面变化。

用法：python tools/gen_field_anchors.py [--check]
  --check  只校验现有基线是否仍成立，不覆盖文件（等价于跑一遍在线锚点）。
"""
import argparse
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from tdxpy.client import TdxClient  # noqa: E402
from tdxpy.tick_fields import decode_tick_fields  # noqa: E402

FIXTURE = pathlib.Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "field_anchors.json"

# 逐笔解码黄金样本：(id, asset_class, bs_flag, trade_count, ex_channel, hour, minute)
DECODE_SPEC = [
    # 个股小值空间
    ("stock_bs0_buy", "stock", 0, 5, False, 10, 30),
    ("stock_bs1_sell", "stock", 1, 12, False, 10, 30),
    ("stock_bs2_neutral", "stock", 2, 0, False, 10, 30),
    ("stock_bs5_after_hours", "stock", 5, 3, False, 15, 10),
    ("stock_bs8_auction_order", "stock", 8, 0, False, 9, 25),
    # ETF/基金：连续段均价×1000，盘后转笔数
    ("fund_continuous_avg", "fund", 0, 4059, False, 10, 30),
    ("fund_after_hours_trades", "fund", 5, 7, False, 15, 10),
    # 指数：聚合笔 + 均价×1000
    ("index_aggregate", "index", 2, 3515683, False, 10, 30),
    ("index_open_auction", "index", 3, 3500000, False, 9, 25),
    # 债券（2026-11-20 并入小值空间）
    ("bond_bs0_buy", "bond", 0, 3, False, 14, 59),
    ("bond_bs1_sell", "bond", 1, 1, False, 15, 29),
    # 优先股 / 期权：未实测，落 unknow
    ("preferred_unknown", "preferred", 0, 4, False, 10, 0),
    ("option_unknown", "option", 0, 4, False, 10, 0),
    # 期货：方向码×10000+秒（0=买 / 1=卖 / 2=中性）
    ("futures_code0_buy_05s", "futures", 5, 12, True, 10, 30),
    ("futures_code1_sell_05s", "futures", 10005, 12, True, 10, 30),
    ("futures_code2_neutral_59s", "futures", 20059, -3, True, 10, 30),
    # 期货秒位越界（>=60）视为缺值
    ("futures_second_out_of_range", "futures", 10061, 1, True, 10, 30),
    # EX 权益类：trade_count 空转（0 不写，非 0 落 unknow_2）
    ("ex_stock_zero", "stock", 0, 0, True, 22, 0),
    ("ex_stock_nonzero", "stock", 1, 7, True, 22, 0),
]

# 在线锚点：(id, 方法, 位置参数, 关键字参数, 行号, 期望字段, 期望包含子串, 期望行数)
ONLINE_SPEC = [
    ("mac_ticks_bond_cb", "mac_ticks", ["sh.113692"], {"date": "20261119", "count": 3}, 0,
     {"asset_class": "bond", "trade_count_kind": "trades"}, {"unknow_bytes": "0:29"}, 3),
    ("mac_ticks_bond_gz", "mac_ticks", ["sh.019547"], {"date": "20261119", "count": 3}, 0,
     {"asset_class": "bond", "trade_count_kind": "trades"}, None, 3),
    ("mac_ticks_etf_after_hours", "mac_ticks", ["sh.510300"], {"date": "20261119", "count": 3}, 0,
     {"asset_class": "fund", "bs_label": "盘后", "trade_count_kind": "trades"}, None, 3),
    ("mac_ticks_index_aggregate", "mac_ticks", ["sh.000001"], {"date": "20261119", "count": 3}, 0,
     {"asset_class": "index", "bs_label": "聚合笔", "trade_count_kind": "avg_price"}, None, 3),
    ("mac_ticks_stock", "mac_ticks", ["sh.600000"], {"date": "20261119", "count": 3}, 0,
     {"asset_class": "stock", "trade_count_kind": "trades"}, {"unknow_bytes": "0:29"}, 3),
    ("std_ticks_stock", "ticks", ["sh.600000"], {"date": "20261119", "all": False}, 0,
     {"asset_class": "stock"}, {"unknow_bytes": "2:4="}, None),
    ("std_ticks_bond", "ticks", ["sh.113692"], {"date": "20261119", "all": False}, 0,
     {"asset_class": "bond"}, None, None),
    ("mac_ex_ticks_us", "mac_ex_ticks", ["us.AAPL"], {"date": "20261119", "count": 3}, 0,
     {"asset_class": "stock", "trade_count_kind": None}, None, 3),
    ("mac_ex_ticks_futures", "mac_ex_ticks", ["上期所.CUL8"], {"date": "20261119", "count": 3}, 0,
     {"asset_class": "futures", "trade_count_kind": "position_change"}, None, 3),
    ("mac_ex_minute_futures", "mac_ex_minute", ["上期所.CUL8"], {"date": "20261119"}, 0,
     {"asset_class": "futures"}, None, None),
    ("mac_minute_index", "mac_minute", ["sh.000001"], {"date": "20261119"}, 0,
     {"asset_class": "index", "position": 0}, None, None),
]

# 恒等式锚点（参数随条目走，断言逻辑在测试里）
IDENTITY_SPEC = [
    {"id": "ex_equity_amount_identity", "kind": "amount_ratio",
     "symbol": "de.SAP", "date": "20261119", "tol": 0.05},
    {"id": "delisted_prev_close_chain", "kind": "prev_close_chain",
     "symbol": "sh.600001", "count": 5},
    {"id": "delisted_prev_close_states", "kind": "prev_close_states",
     "symbol": "sh.600087", "count": 800},
    {"id": "std_mac_tick_same_source", "kind": "std_mac_vol",
     "symbol": "sh.600000", "date": "20261119"},
]


def _num(v):
    """把 numpy 标量转成原生类型，便于 JSON 与精确比较。"""
    if v is None:
        return None
    if isinstance(v, (int, float, str, bool)):
        return v.item() if hasattr(v, "item") else v
    return str(v)


def build_decode():
    out = []
    for cid, asset, bs, tc, ex, hour, minute in DECODE_SPEC:
        row = decode_tick_fields(bs, tc, asset, ex_channel=ex, hour=hour, minute=minute)
        out.append({
            "id": cid,
            "asset_class": asset,
            "bs_flag": bs,
            "trade_count": tc,
            "ex_channel": ex,
            "hour": hour,
            "minute": minute,
            "expect": {k: _num(v) for k, v in row.items()},
        })
    return out


def build_online(client):
    out = []
    for eid, call, args, kwargs, row, fields, contains, nrows in ONLINE_SPEC:
        df = getattr(client, call)(*args, **kwargs)
        entry = {"id": eid, "call": call, "args": args, "kwargs": kwargs, "row": row,
                 "nrows": nrows, "expect": {}, "contains": {}}
        if df is None or len(df) == 0:
            print("  !! %s 无数据，跳过" % eid)
            continue
        rec = df.iloc[row]
        for col, val in fields.items():
            if val is not None and col not in df.columns:
                raise KeyError("%s: 列 %s 不存在（实际列 %s）" % (eid, col, list(df.columns)))
            entry["expect"][col] = _num(rec[col]) if col in df.columns else None
        for col, sub in (contains or {}).items():
            text = str(rec[col])
            if sub not in text:
                raise AssertionError("%s: %s=%r 不含 %r" % (eid, col, text, sub))
            entry["contains"][col] = sub
        out.append(entry)
        print("  ok %s" % eid)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="只校验现有基线，不覆盖文件")
    opts = ap.parse_args()

    decode = build_decode()
    with TdxClient() as client:
        online = build_online(client)

    data = {
        "note": "字段语义锚点：由 tools/gen_field_anchors.py 生成；数值变化=协议或数据定义变了，先复测再改基线",
        "decode": decode,
        "online": online,
        "identities": IDENTITY_SPEC,
    }

    if opts.check:
        old = json.loads(FIXTURE.read_text(encoding="utf-8")) if FIXTURE.exists() else {}
        for key in ("decode", "online"):
            a = json.dumps(old.get(key), sort_keys=True, ensure_ascii=False)
            b = json.dumps(data[key], sort_keys=True, ensure_ascii=False)
            print("%s: %s" % (key, "一致" if a == b else "有差异"))
        return

    FIXTURE.parent.mkdir(parents=True, exist_ok=True)
    FIXTURE.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("已写入 %s（decode %d 条 / online %d 条 / identities %d 条）"
          % (FIXTURE, len(decode), len(online), len(IDENTITY_SPEC)))


if __name__ == "__main__":
    main()
