# -*- coding: utf-8 -*-
"""有牙测试：0x1218 所属板块 flag_a/b/c → unknow_a/b/c 改名（语义未定列降级）。

背景：flag_a 是板块级属性（非个股属性）、flag_b 恒0、flag_c "主板块(=行业)"
说法证伪（38.7% 风格/概念）。三列正面语义均未定，旧名误导→彻底改名
unknow_a/b/c（项目 unknow_ 惯例），不保留旧别名。
"""
import struct
import unittest

from tdxpy.parser.mac.mac_ext import MacBelongBoardCmd


class _FakeClient:
    pass


def _make_body(rows):
    """构造 0x1218 响应：27B 头 + GBK JSON 数组；头 @23 u16 = JSON 字节数。"""
    import json
    js = json.dumps(rows, ensure_ascii=False).encode("gbk")
    head = bytearray(27)
    head[2:12] = b"Stock_GLHQ"[:10]
    struct.pack_into("<H", head, 23, len(js))
    return bytes(head) + js


class TestBelongBoardUnknowCols(unittest.TestCase):
    def test_new_cols_present_old_absent(self):
        """新列名 unknow_a/b/c 存在；旧名 flag_a/b/c 彻底消失。"""
        rows = [["3", 0, "880829", "低市净率", 100.0, 99.0, "0", "0", "1"]]
        out = MacBelongBoardCmd(_FakeClient()).parseResponse(_make_body(rows))
        self.assertEqual(len(out), 1)
        for new in ("unknow_a", "unknow_b", "unknow_c"):
            self.assertIn(new, out[0], f"缺新列 {new}")
        for old in ("flag_a", "flag_b", "flag_c"):
            self.assertNotIn(old, out[0], f"旧列 {old} 应彻底移除")

    def test_values_preserved(self):
        """改名不改值：第 6/7/8 列原值进入 unknow_a/b/c。"""
        rows = [["3", 0, "880829", "低市净率", 100.0, 99.0, "12", "0", "1"]]
        out = MacBelongBoardCmd(_FakeClient()).parseResponse(_make_body(rows))
        self.assertEqual(out[0]["unknow_a"], "12")
        self.assertEqual(out[0]["unknow_b"], "0")
        self.assertEqual(out[0]["unknow_c"], "1")

    def test_missing_tail_cols_empty(self):
        """JSON 行不足 9 列时，新列置空串（与旧行为一致，不崩）。"""
        rows = [["3", 0, "880829", "低市净率", 100.0, 99.0]]
        out = MacBelongBoardCmd(_FakeClient()).parseResponse(_make_body(rows))
        self.assertEqual(out[0]["unknow_a"], "")
        self.assertEqual(out[0]["unknow_b"], "")
        self.assertEqual(out[0]["unknow_c"], "")


if __name__ == "__main__":
    unittest.main()
