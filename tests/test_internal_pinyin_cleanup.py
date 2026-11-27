# -*- coding: utf-8 -*-
"""内部拼音变量英文化「有牙」契约测试（2026-12-03）。

名锁用 AST ``ast.Name`` 提取**真实变量名**——源码注释里有大量「原 xxx」沿革说明，
纯文本 assertNotIn 会恒红（审稿实测）。只锁变量，不碰注释/字符串。
代码未改时本文件名锁全红，证明咬住改名目标；离线数值锁保持绿，证明行为未变。

覆盖：A EX 单只报价 6 变量｜B EX 逐笔×2（zengcang/nature_name）｜C 财务 31 变量
｜D 除权除息 11 拼音 + 4 raw。全部离线合成帧，无网络依赖。
"""
import ast
import struct
import unittest
from pathlib import Path

ROOT = Path(__file__).parent.parent / "tdxpy"


def _parse_names(rel_path):
    """提取文件内所有 parseResponse 方法的 ast.Name 变量名（不含注释/字符串）。"""
    tree = ast.parse((ROOT / rel_path).read_text(encoding="utf-8"))
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "parseResponse":
            for child in ast.walk(node):
                if isinstance(child, ast.Name):
                    names.add(child.id)
    return names


class _FakeClient:
    pass


# ---------------------------------------------------------------- 名锁（红灯来源）
class TestNameLocks(unittest.TestCase):
    """旧拼音变量名必须消失、新英文名必须存在于 ast.Name。"""

    def _lock(self, rel, old, new):
        names = _parse_names(rel)
        self.assertTrue(names, f"{rel} 未提取到变量名——名锁空集假绿，检查路径/解析")
        for n in old:
            self.assertNotIn(n, names, f"{rel} 仍用旧拼音变量 {n}")
        for n in new:
            self.assertIn(n, names, f"{rel} 缺少新英文变量 {n}")

    def test_a_quote_6_vars(self):
        self._lock(
            "parser/ext/ex_get_instrument_quote.py",
            ("kaicang", "zongliang", "xianliang", "neipan", "waipai", "chicang"),
            ("today_open", "total_vol", "cur_vol", "inner_vol", "outer_vol", "open_interest"),
        )

    def test_b_today_ticks_2_vars(self):
        # variant 准则对齐：zengcang→variant_1（语义族别名不重复编号）、
        # 解包原始载荷 direction→variant_2，解码后 ±1/0 仍叫 direction 输出。
        self._lock(
            "parser/ext/ex_get_transaction_data.py",
            ("zengcang", "nature_name", "position_change_raw"),
            ("variant_1", "variant_2", "position_label", "direction"),
        )

    def test_b_history_ticks_2_vars(self):
        self._lock(
            "parser/ext/ex_get_history_transaction_data.py",
            ("zengcang", "nature_name", "position_change_raw"),
            ("variant_1", "variant_2", "position_label", "direction"),
        )

    def test_c_finance_31_vars(self):
        self._lock(
            "parser/std/get_finance_info.py",
            ("liutongguben", "zongguben", "guojiagu", "faqirenfarengu", "farengu",
             "bgu", "hgu", "zhigonggu", "zongzichan", "liudongzichan", "gudingzichan",
             "wuxingzichan", "gudongrenshu", "liudongfuzhai", "changqifuzhai",
             "zibengongjijin", "jingzichan", "zhuyingshouru", "zhuyinglirun",
             "yingshouzhangkuan", "yingyelirun", "touzishouyu", "jingyingxianjinliu",
             "zongxianjinliu", "cunhuo", "lirunzonghe", "shuihoulirun", "jinglirun",
             "weifenlirun", "baoliu1", "baoliu2"),
            ("float_shares", "total_shares", "state_shares", "legal_person_shares",
             "legal_shares", "b_shares", "h_shares", "employee_shares", "total_assets",
             "current_assets", "fixed_assets", "intangible_assets", "shareholders",
             "current_liabilities", "long_term_liabilities", "capital_reserve",
             "net_assets", "main_revenue", "main_profit", "accounts_receivable",
             "operating_profit", "investment_income", "operating_cashflow",
             "total_cashflow", "inventory", "total_profit", "after_tax_profit",
             "net_profit", "undistributed_profit", "net_assets_per_share", "reserved_2"),
        )

    def test_d_xdxr_11_plus_4_raw(self):
        self._lock(
            "parser/std/get_xdxr_info.py",
            ("fenhong", "peigujia", "songzhuangu", "peigu", "suogu", "fenshu",
             "xingquanjia", "panqianliutong", "panhouliutong", "qianzongguben",
             "houzongguben", "panqianliutong_raw", "panhouliutong_raw",
             "qianzongguben_raw", "houzongguben_raw"),
            ("dividend", "allot_price", "bonus_share", "allot_share", "share_lockup",
             "split_ratio", "new_price", "float_shares_before", "float_shares_after",
             "total_shares_before", "total_shares_after", "float_shares_before_raw",
             "float_shares_after_raw", "total_shares_before_raw", "total_shares_after_raw"),
        )


# ---------------------------------------------------------------- 行为锁（保持绿）
class TestBehaviorUnchanged(unittest.TestCase):
    """改名前后数值不变——合成帧，不依赖网络。"""

    def test_a_quote_values(self):
        """A 组：单只报价各列数值不因改名改变。"""
        from tdxpy.parser.ext.ex_get_instrument_quote import GetInstrumentQuote

        body = struct.pack("<B9s", 31, b"00700    ") + b"\x00" * 4
        body += struct.pack("<fffff", 10.0, 11.0, 12.0, 13.0, 14.0)
        # 9 个 u32：kaicang, _, zongliang, xianliang, _, neipan, waipai, _, chicang
        body += struct.pack("<9I", 100, 0, 200, 300, 0, 400, 500, 0, 600)
        body += struct.pack("<5f", 1, 2, 3, 4, 5)
        body += struct.pack("<5I", 10, 20, 30, 40, 50)
        body += struct.pack("<5f", 2, 3, 4, 5, 6)
        body += struct.pack("<5I", 60, 70, 80, 90, 100)

        cmd = GetInstrumentQuote(_FakeClient())
        r = cmd.parseResponse(body)[0]
        self.assertEqual(r["today_open"], 100)
        self.assertEqual(r["vol"], 200)
        self.assertEqual(r["cur_vol"], 300)
        self.assertEqual(r["inner_vol"], 400)
        self.assertEqual(r["outer_vol"], 500)
        self.assertEqual(r["open_interest"], 600)

    @staticmethod
    def _xdxr_frame(items):
        """合成 XDXR 帧：items = [(category, 16-byte payload), ...]。"""
        body = bytearray(11)
        struct.pack_into("<H", body, 9, len(items))
        for category, payload in items:
            body += b"\x00" * 8                       # 7+1 skip
            body += struct.pack("<I", 20261203)       # zip_day (category=9 → <I>)
            body += struct.pack("<B", category)
            assert len(payload) == 16
            body += payload
        return bytes(body)

    def test_d_xdxr_values(self):
        """D 组：4 类 category 数值不因改名改变。"""
        from tdxpy.parser.std.get_xdxr_info import GetXdXrInfo

        items = [
            (1, struct.pack("<ffff", 10.0, 20.0, 30.0, 40.0)),      # 分红/配股价/送转/配股
            (11, struct.pack("<IIfI", 0, 0, 50.0, 0)),              # 锁定期
            (13, struct.pack("<fIfI", 60.0, 0, 0.5, 0)),            # 行权价/拆分比例
            (5, struct.pack("<IIII", 0, 0, 0, 0)),                  # 股本类：raw=0 → 0
        ]
        cmd = GetXdXrInfo(_FakeClient())
        rows = cmd.parseResponse(self._xdxr_frame(items))
        self.assertEqual(len(rows), 4)
        r1, r11, r13, r5 = rows
        self.assertEqual(r1["dividend"], 10.0)
        self.assertEqual(r1["allot_price"], 20.0)
        self.assertEqual(r1["bonus_share"], 30.0)
        self.assertEqual(r1["allot_share"], 40.0)
        self.assertEqual(r11["share_lockup"], 50.0)
        self.assertEqual(r13["new_price"], 60.0)
        self.assertEqual(r13["split_ratio"], 0.5)
        self.assertEqual(r5["float_shares_before"], 0)
        self.assertEqual(r5["total_shares_after"], 0)


if __name__ == "__main__":
    unittest.main()
