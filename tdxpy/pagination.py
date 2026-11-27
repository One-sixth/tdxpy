# cython: language_level=3
"""门面翻页 / 校验 / 守卫工具箱（纯函数，无连接状态）。

从 client.py 顶部剥离（重构"剥叶子"，2026-12-01）：这些是与具体门面方法无关的
分页状态机、批量页校验、DataFrame 组装等纯工具。client.py 仍从本模块再导出同名
符号，旧引用不变。

- ``_is_auction_order``：竞价委托判定（逐笔行）。
- ``_validate_batch_quotes``：批量报价页校验（缺失/外来/全零占位）。
- ``_page_stall_guard``：翻页停滞守卫。
- ``_paginate_adaptive``：自适应翻页（防哨兵误判丢数）。
- ``_rows_to_df`` / ``_sorted_df``：行 → DataFrame（后者按 datetime 排序）。
- ``_index_board_code``：指数代码 → MAC 板块成分码。
"""

import pandas as pd

from tdxpy.helper import is_index_code
from tdxpy.logger import logger


def _is_auction_order(row):
    """竞价委托判定（2026-11-20）。

    已解码品种看 ``bs_label``；未解码品种（bond / preferred / 未登记段）没有 label，
    按原始码值兜底：小值空间里 8 = 竞价委托。期货（方向码×10000+秒）与指数（{2,3}）
    不适用该兜底。
    """
    if row.get("bs_label") == "竞价委托":
        return True
    return row.get("unknow_1") == 8 and row.get("asset_class") not in ("futures", "index")


def _validate_batch_quotes(requested, page, on_missing="warn", ctx="0x122B"):
    """批量报价页校验（2026-11-05 MEDIUM⑤）：行数越界 raise / 外来记录告警 / 缺失与全零占位。

    EX 语义是"允许少于 N"（服务器可丢弃无报价成员，实测 6 请求回 5）——缺失默认
    只告警不炸；行数 > 请求数属服务器异常，无条件 raise（防外来记录混入）。

    :param requested: 请求对 [(market_id, code), ...]
    :param page: 该页返回 DataFrame（可能为空）
    :param on_missing: "warn"（默认，logger 告警）/ "raise"（缺失即 ValueError）/ "ignore"
    :param ctx: 日志上下文（门面名/命令名）
    """
    if on_missing not in ("warn", "raise", "ignore"):
        raise ValueError(f"on_missing 仅接受 'warn'/'raise'/'ignore'，收到 {on_missing!r}")
    if page is None or len(page) == 0:
        returned, zero_keys = set(), set()
    else:
        # 行数越界（> 请求数）= 外来记录/服务器异常，无条件 raise（含 ignore——
        # ignore 只关缺失/占位告警，不关防混入硬校验）
        if len(page) > len(requested):
            raise ValueError(
                f"{ctx} 返回 {len(page)} 行 > 请求 {len(requested)} 只（外来记录/服务器异常）"
            )
        keys = [(int(m), str(c)) for m, c in zip(page["market"], page["code"])]
        returned = set(keys)
        # 全零占位行（close/pre_close/vol/amount 全 0 = 无真实报价；pre_close 也 0
        # 才算——盘前/停牌 close=0 但 pre_close 有值，不误报）
        zero_mask = pd.Series(True, index=page.index)
        for col in ("close", "pre_close", "vol", "amount"):
            if col in page.columns:
                zero_mask &= page[col].fillna(0) == 0
        zero_keys = {k for k, z in zip(keys, zero_mask) if z}
    missing = [(int(m), str(c)) for m, c in requested if (int(m), str(c)) not in returned]
    if on_missing == "raise" and (missing or zero_keys):
        detail = f"缺失 {missing[:8]}{'…' if len(missing) > 8 else ''}"
        if zero_keys:
            detail += f"；全零占位 {sorted(zero_keys)[:8]}{'…' if len(zero_keys) > 8 else ''}"
        raise ValueError(f"{ctx} {detail}")
    if on_missing != "warn":
        return  # "ignore"：只保留防混入硬校验，缺失/占位告警关闭
    if missing:
        logger.warning(
            f"{ctx} 请求 {len(requested)} 只返回 {len(returned)} 行，缺失："
            f"{missing[:8]}{'…' if len(missing) > 8 else ''}"
        )
    if zero_keys:
        logger.warning(f"{ctx} 全零占位行（无真实报价）：{sorted(zero_keys)[:8]}{'…' if len(zero_keys) > 8 else ''}")


def _page_stall_guard(prev_key, page, key_fn, ctx):
    """翻页停滞守卫（2026-11-05 LOW 批次）：新页首键与上页首键相同 → 服务器对同一
    pos 反复返回同页（状态机卡死），继续翻只会静默重复直到 max_pages——raise 真相。

    正常翻页 pos 单调推进，相邻两页首行键必不同；键取 None（缺字段）时跳过检测。

    :param prev_key: 上一页首行键（None=上页为空/首次）
    :param page: 本页行列表（非空才检测）
    :param key_fn: 行 → 键（bars 用 datetime；ticks 用 (时间, price, vol) 三元组——
                   同分钟多笔合法，单字段撞键不判停滞）
    :param ctx: 日志上下文（门面名）
    :return: 本页首行键（供下一轮传 prev_key；空页原样返回 prev_key）
    """
    if not page:
        return prev_key
    key = key_fn(page[0])
    if key is None:
        return prev_key
    if prev_key is not None and key == prev_key:
        raise RuntimeError(
            f"{ctx} 翻页停滞：服务器对同一 pos 重复返回同页（首行键 {key!r}），"
            "数据源异常——已拉取数据不完整，请检查服务器或稍后重试"
        )
    return key


def _paginate_adaptive(fetch, page_size, *, start=0, hard_limit=None, max_pages=None,
                       stall_key=None, ctx="", max_requests=20000):
    """自适应翻页（2026-11-09）：无论调用方把 page_size 设多大，都不因「哨兵误判」丢数。

    背景：服务器对每类命令有硬上限（2026-11-09 实测：std K 线 800、std 分笔 2000、
    EX 分笔 1800、EX K 线 700、MAC 逐笔 1000、MAC K 线 700），超限表现为
    「静默截断」（分笔/列表/MAC/EX）或「整请求失败」（std K 线，由 `_hq_call` 抛
    `TdxFunctionCallError`，不会走到本函数）。而翻页普遍用
    「返回数 < 请求页大小 ⇒ 已到末页」判断结束——若请求页大于服务器上限，哨兵会
    立即误判末页，静默丢掉后续数据。

    两层防护：
    1. **静态钳制**：page_size 超过该命令已知上限（hard_limit）时直接降到上限，
       零额外请求。
    2. **运行时自适应**：每次「返回数 < 有效页大小」时，把页大小降到实际返回数
       继续翻，由「空页」判定结束。这样可吸收**任意次**欠填（真末页、服务器上限
       低于常量、服务器抖动短页），代价是序列末尾多 1 次空请求。
       （早期实现用一次性 probed 标志，第二次短页会被误判末页 —— 已废弃。）

    :param fetch: (pos, count) -> list | None（None = 该次请求失败或无更多数据）
    :param page_size: 调用方请求的页大小
    :param start: 起始偏移（默认 0）
    :param hard_limit: 该命令服务器硬上限（None=未知，不做静态钳制）
    :param max_pages: 数据页数上限（None=不限）；达到即静默返回已拉到的部分
    :param stall_key: 停滞守卫的取键函数（None=不检测）
    :param ctx: 日志上下文
    :param max_requests: 请求次数熔断（防「服务器恒返回极少条数」把一次查询拖成
        数千次请求；正触发时 raise，不静默返回）
    :return: (rows, effective_page_size, requests)
    """
    eff = min(int(page_size), hard_limit) if hard_limit else int(page_size)
    rows: list = []
    pos = int(start)
    pages = 0
    requests = 0
    prev_key = None

    while max_pages is None or pages < max_pages:
        if requests >= max_requests:
            raise RuntimeError(
                f"{ctx} 翻页请求数超过 {max_requests}（有效页已降到 {eff}）——"
                "疑似服务器异常（恒返回极少条数），已中止以免拖垮调用方")
        page = fetch(pos, eff)
        requests += 1
        if page is None:
            # None = 请求失败，或 std 分笔越界查询的正常末页形态（实测 start 超范围返回 None）。
            # 二者无法区分，保持既有语义：停止并返回已拉部分。
            break
        if not page:
            break
        if stall_key is not None:
            prev_key = _page_stall_guard(prev_key, page, stall_key, ctx=ctx)
        rows.extend(page)
        pos += len(page)
        pages += 1
        if len(page) < eff:
            # 真末页 / 服务器上限低于 hard_limit / 抖动欠填 都可能，统一降档继续
            eff = len(page)
            continue

    return rows, eff, requests


def _rows_to_df(rows):
    # get_finance_info 的 parser 返回单个 OrderedDict（非 list）——直接 list(dict)
    # 只会拿到字段名（值全丢，2026-10-19 tick 全量任务实测）。dict 分支包成单行表。
    if isinstance(rows, dict):
        return pd.DataFrame([rows])
    return pd.DataFrame(list(rows or []))


def _index_board_code(market_id, code):
    """指数代码 → MAC 板块成分码（0x122C；映射移植自 pytdxdata _convert_board_code）。

    market_id 必填（私有函数、生产单调用点）——同码跨市场语义不同
    （sh.000001=指数、sz.000001=个股），不传市场就只能猜，违背 fail-closed。
    000xxx（沪指数）→ 31000+int（000300→31300）；399xxx（深指数）→ int-399000+30000
    （399001→30001）；899xxx（北证）→ int-899000+32000（899050→32050）；
    880/881xxx（通达信板块指数）→ int-880000+20000（881248→21248）。
    888880（新标准券）虽判为 SH_INDEX，但无板块成分码映射，显式拒绝。
    """
    try:
        index_like = is_index_code(market_id, code)
    except NotImplementedError as exc:
        raise ValueError(f"无法判定指数段的市场/代码：market={market_id!r} code={code!r}") from exc
    if not index_like:
        raise ValueError(
            f"非指数代码段: market={market_id!r} code={code!r}"
            "（index_trade_stats 支持 000xxx/399xxx/899xxx/880xxx/881xxx）"
        )
    if code == "888880":
        raise ValueError("888880（新标准券）无 MAC 板块成分码映射，不支持 index_trade_stats")
    if code.startswith("399"):
        return int(code) - 399000 + 30000
    if code.startswith("899"):
        return int(code) - 899000 + 32000
    if code.startswith("000"):
        return 31000 + int(code)
    if code.startswith(("880", "881")):
        return int(code) - 880000 + 20000
    raise ValueError(
        f"指数段但无板块码映射: market={market_id!r} code={code!r}"
        "（支持 000xxx/399xxx/899xxx/880xxx/881xxx）"
    )


def _sorted_df(rows):
    """bars/ticks 行 → DataFrame，按 datetime 升序排序（kline/分笔时间序一致）。"""
    df = pd.DataFrame(list(rows or []))
    if not df.empty and "datetime" in df.columns:
        df = df.sort_values("datetime").reset_index(drop=True)
    return df
