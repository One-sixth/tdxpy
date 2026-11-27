# -*- coding: utf-8 -*-
"""有牙测试：quote_list（0x0B24）拼音列名统一改英文（2026-11-30）。

改名前本测试全红（新列名不存在 / 旧拼音名仍在）；改名后全绿。
- 语义明确的列 → 英文名（对齐单只报价 ex_get_instrument_quote.py 惯例）
- 语义未定的列 → 标 unknow（Nei→unknow_nei、Wai→unknow_wai），不猜测
- 已定性的拼音列（MaiRuJia=现价快照→price2、MaiChu=最新价→price、BiShu=总笔数→trade_count）改英文
- 彻底切除：输出 row 中不得残留任何已改名的旧拼音键
"""
import pathlib
import unittest

from tdxpy.parser.ext.ex_get_instrument_quote_list import GetInstrumentQuoteList

FIXTURES = pathlib.Path(__file__).parent / "fixtures"


class _FakeClient:
    pass


def parse(market, category):
    p = GetInstrumentQuoteList(_FakeClient())
    p.setParams(market, category, 0, 5)
    return p.parseResponse((FIXTURES / f"ex_quote_list_{market}_c5.bin").read_bytes())


# 期货分支：语义明确列的 拼音→英文 映射（BiShu/MaiChu 已定性，见下方单独断言）
FUTURES_MAP = {
    "ZuoJie": "pre_settlement", "JinKai": "open", "ZuiGao": "high", "ZuiDi": "low",
    "KaiCang": "today_open", "ZongLiang": "vol", "XianLiang": "cur_vol",
    "ZongJinE": "amount", "NeiPan": "inner_vol", "WaiPan": "outer_vol",
    "ChiCangLiang": "open_interest", "MaiRuJia": "bid1", "MaiRuLiang": "bid_vol1",
    "MaiChuJia": "ask1", "MaiChuLiang": "ask_vol1",
}
# 港股分支（未定性 MaiRuJia/Nei/Wai 保留）
HK_MAP = {
    "HuoYueDu": "activity", "ZuoShou": "pre_close", "JinKai": "open",
    "ZuiGao": "high", "ZuiDi": "low", "XianJia": "price",
    "ZongLiang": "vol", "XianLiang": "cur_vol", "ZongJinE": "amount",
    **{f"MaiRuJia{i}": f"bid{i}" for i in range(1, 6)},
    **{f"MaiRuLiang{i}": f"bid_vol{i}" for i in range(1, 6)},
    **{f"MaiChuJia{i}": f"ask{i}" for i in range(1, 6)},
    **{f"MaiChuLiang{i}": f"ask_vol{i}" for i in range(1, 6)},
}
# 2026-11-30 二次定性后，仅剩 unknow 列（Nei/Wai 均无语义，标 unknow）
FUTURES_UNRESOLVED = []
HK_UNRESOLVED = []  # Nei→unknow_nei、Wai→unknow_wai，均标 unknow 不保留拼音

# 已定性的拼音列 → 英文（用户 11-30 拍板命名；2026-12-03 笔数 trade_count→trades）
FUTURES_RENAMED = {"BiShu": "trades", "MaiChu": "price"}            # 期货：日内总笔数 / 最新价
HK_RENAMED = {"MaiRuJia": "price2"}                                  # 港股：现价快照（已有 price 列故 price2）
UNKNOWN_COLS = {"Nei": "unknow_nei", "Wai": "unknow_wai"}           # 语义未定 → unknow


class TestFuturesEnglishColumns(unittest.TestCase):
    def test_english_keys_present_old_pinyin_absent(self):
        row = parse(30, 3)[0]
        for old, new in FUTURES_MAP.items():
            self.assertIn(new, row, f"期货新列名 {new}（原 {old}）应存在")
            self.assertNotIn(old, row, f"期货旧拼音键 {old} 应彻底切除")
        # 已定性列 BiShu→trade_count / MaiChu→price
        for old, new in FUTURES_RENAMED.items():
            self.assertIn(new, row, f"期货 {old} 应改名为 {new}")
            self.assertNotIn(old, row, f"期货旧拼音键 {old} 应切除")
        for k in FUTURES_UNRESOLVED:
            self.assertIn(k, row, f"未定性列 {k} 应保留拼音原名")


class TestHongkongEnglishColumns(unittest.TestCase):
    def test_english_keys_present_old_pinyin_absent(self):
        row = parse(31, 2)[0]
        for old, new in HK_MAP.items():
            self.assertIn(new, row, f"港股新列名 {new}（原 {old}）应存在")
            self.assertNotIn(old, row, f"港股旧拼音键 {old} 应彻底切除")
        # 已定性列 MaiRuJia→price2（现价快照，已有 price 列）
        for old, new in HK_RENAMED.items():
            self.assertIn(new, row, f"港股 {old} 应改名为 {new}")
            self.assertNotIn(old, row, f"港股旧拼音键 {old} 应切除")
        for k in HK_UNRESOLVED:
            self.assertIn(k, row, f"未定性列 {k} 应保留拼音原名")

    def test_unknown_cols_renamed(self):
        """Nei/Wai 语义未定（用户 11-30 拍板标 unknow）：改名 unknow_*、旧键切除。"""
        row = parse(31, 2)[0]
        for old, new in UNKNOWN_COLS.items():
            self.assertIn(new, row, f"{old} 应改名为 {new}")
            self.assertNotIn(old, row, f"旧拼音键 {old} 应彻底切除")


if __name__ == "__main__":
    unittest.main()
