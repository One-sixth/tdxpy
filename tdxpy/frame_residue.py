# cython: language_level=3
"""帧内「未解析字节」提取（2026-11-20）。

目的：解析器只消费自己认识的字段，剩下的字节按原始 hex 原样输出，便于以后回头
调查（例如帧头里的日期/时间、0x122A 尾部 68B）。

约定：输出片段格式 ``"offset:length=hex"``，多段用 ``;`` 分隔，偏移为帧内绝对偏移
（十进制）。未被任何已知字段覆盖的连续区间各成一段。
"""


def residue_segments(total_len, spans):
    """返回未被 ``spans`` 覆盖的区间列表 ``[(start, end), ...]``（按偏移升序）。

    :param total_len: 帧总长度
    :param spans: 已解析字段占据的 ``(start, end)`` 列表（左闭右开）
    """
    segments = []
    cursor = 0
    for start, end in sorted(
        (min(max(0, s), total_len), min(max(0, e), total_len)) for s, e in spans
    ):
        if end <= start:
            # 空区间 / 反向区间（start > end）直接忽略，避免产出重叠段
            continue
        if start > cursor:
            segments.append((cursor, start))
        cursor = max(cursor, end)
    if cursor < total_len:
        segments.append((cursor, total_len))
    return segments


def residue_hex(body, spans):
    """把未被 ``spans`` 覆盖的字节编码成 ``"offset:length=hex"`` 片段串。

    :param body: 完整帧字节
    :param spans: 已解析字段占据的 ``(start, end)`` 列表（左闭右开）
    :return: 片段串；无剩余字节时返回空字符串
    """
    body = bytes(body)
    parts = []
    for start, end in residue_segments(len(body), spans):
        parts.append("%d:%d=%s" % (start, end - start, body[start:end].hex()))
    return ";".join(parts)
