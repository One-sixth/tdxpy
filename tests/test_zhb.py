# cython: language_level=3
"""zhb.zip 盘后配置总包测试。

离线部分：用固定字节样本验证各 parse_* 函数。
在线部分：真实连接服务器拉取 zhb.zip 并验证行数/列名。
"""

import io
import unittest
import zipfile

from tdxpy.zhb import (
    ZHB,
    parse_tdxstat,
    parse_tdxstat2,
    parse_tdxzs,
    parse_tdxbk,
    parse_spblock,
    parse_xgsg,
    parse_tdxbjmore,
    parse_tdxhy,
)


class TestZHBOffline(unittest.TestCase):
    """离线测试：固定字节样本验证解析逻辑。"""

    def test_parse_tdxstat(self):
        raw = (
            "0|000001|-0.3173|5.45|20261120|1|1.50|-1.31|-0.41|5.5624|4.98|"
            "816056.56|||3912400.00|41698||8.14|9.11|9.50|9.60|13.15|61205|31|"
            "41596100.00||0|-0.65|1.24|2.78|3.47||||8000000.00\r\n"
            "1|600519|28.5|12.3|20261120|2|0.85|0.1|0.05|28.1|3.2|"
            "5000000.00|||2000000.00|5000||5.0|6.0|7.0|8.0|9.0|1000|1|"
            "1000000.00||0|0.1|0.2|0.3|0.4||||100.00\r\n"
        ).encode("gbk")
        df = parse_tdxstat(raw)
        self.assertEqual(len(df), 2)
        self.assertEqual(df.iloc[0]["code"], "000001")
        self.assertAlmostEqual(df.iloc[0]["pe_ttm"], 5.45)
        self.assertEqual(df.iloc[0]["trend_days"], 1)
        self.assertAlmostEqual(df.iloc[0]["div_yield"], 4.98)
        self.assertEqual(df.iloc[1]["code"], "600519")
        self.assertAlmostEqual(df.iloc[1]["pe_ttm"], 12.3)

    def test_parse_tdxstat2(self):
        raw = (
            "0|000001|20261120|258156.75||187924.74||166057.32||5717|10980|"
            "4.98|8.72|880609|685.47|1339.56|40.000|12.320|9.740|4.18|5\r\n"
        ).encode("gbk")
        df = parse_tdxstat2(raw)
        self.assertEqual(len(df), 1)
        self.assertEqual(df.iloc[0]["code"], "000001")
        self.assertAlmostEqual(df.iloc[0]["amount_today_wan"], 258156.75)
        self.assertEqual(df.iloc[0]["block_index"], "880609")
        self.assertAlmostEqual(df.iloc[0]["ipo_price"], 40.0)
        self.assertAlmostEqual(df.iloc[0]["high_52w"], 12.32)
        self.assertAlmostEqual(df.iloc[0]["low_52w"], 9.74)

    def test_parse_tdxzs(self):
        raw = (
            "轮动趋势|880081|5|2|0|轮动趋势\r\n"
            "黑龙江|880201|3|1|0|1\r\n"
        ).encode("gbk")
        df = parse_tdxzs(raw)
        self.assertEqual(len(df), 2)
        self.assertEqual(df.iloc[0]["name"], "轮动趋势")
        self.assertEqual(df.iloc[0]["index_code"], "880081")
        self.assertEqual(df.iloc[1]["name"], "黑龙江")
        self.assertEqual(df.iloc[1]["index_code"], "880201")

    def test_parse_tdxbk(self):
        raw = (
            "1|锂电池|锂电池概念|0\r\n"
            "1|碳纤维|碳纤维概念|\r\n"
        ).encode("gbk")
        df = parse_tdxbk(raw)
        self.assertEqual(len(df), 2)
        self.assertEqual(df.iloc[0]["short"], "锂电池")
        self.assertEqual(df.iloc[0]["full"], "锂电池概念")

    def test_parse_spblock(self):
        raw = (
            "#融资融券\r\n"
            "0000001\r\n"
            "0000002\r\n"
            "#中证2000\r\n"
            "1600519\r\n"
            "0000858\r\n"
        ).encode("gbk")
        df = parse_spblock(raw)
        self.assertEqual(len(df), 4)
        self.assertEqual(df.iloc[0]["name"], "融资融券")
        self.assertEqual(df.iloc[0]["code"], "000001")
        self.assertEqual(df.iloc[2]["name"], "中证2000")
        self.assertEqual(df.iloc[2]["code"], "600519")
        self.assertEqual(df.iloc[3]["code"], "000858")

    def test_parse_xgsg(self):
        raw = (
            "2|920067|20261111|23.520|1666.6667|1416.6667|13.880||20261123|"
            "0.02560777|920067|70.8300||13011.6775|华晟智能|23.52|70.83|13.88\r\n"
        ).encode("gbk")
        df = parse_xgsg(raw)
        self.assertEqual(len(df), 1)
        self.assertEqual(df.iloc[0]["code"], "920067")
        self.assertAlmostEqual(df.iloc[0]["issue_price"], 23.52)
        self.assertEqual(df.iloc[0]["name"], "华晟智能")

    def test_parse_tdxbjmore(self):
        raw = (
            "44|920000|2|安徽凤凰|1|\r\n"
            "44|920001|2|纬达光电|2|\r\n"
        ).encode("gbk")
        df = parse_tdxbjmore(raw)
        self.assertEqual(len(df), 2)
        self.assertEqual(df.iloc[0]["code"], "920000")
        self.assertEqual(df.iloc[0]["name"], "安徽凤凰")

    def test_parse_tdxhy(self):
        raw = (
            "0|000001|T1001|||X500102\r\n"
            "1|600519|T110201|||X530101\r\n"
        ).encode("gbk")
        df = parse_tdxhy(raw)
        self.assertEqual(len(df), 2)
        self.assertEqual(df.iloc[0]["code"], "000001")
        self.assertEqual(df.iloc[0]["tdx_hy"], "T1001")
        self.assertEqual(df.iloc[0]["sw_hy"], "X500102")

    def test_zhb_cache(self):
        z = ZHB()
        self.assertFalse(z.loaded)
        # 模拟加载
        z._files = {"tdxstat.cfg": b"test"}
        self.assertTrue(z.loaded)
        self.assertEqual(z._files["tdxstat.cfg"], b"test")
        z.invalidate()
        self.assertFalse(z.loaded)


class TestZHBOnline(unittest.TestCase):
    """在线测试：真实连接服务器拉取 zhb.zip。"""

    @classmethod
    def setUpClass(cls):
        try:
            from tdxpy import TdxClient
            cls.client = TdxClient.auto()
            cls.client.__enter__()
        except Exception as e:
            unittest.skip(f"在线测试跳过：{e}")

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls, "client"):
            cls.client.__exit__(None, None, None)

    def test_zhb_stat(self):
        df = self.client.zhb_stat()
        self.assertGreater(len(df), 7000)
        self.assertIn("pe_ttm", df.columns)
        self.assertIn("div_yield", df.columns)
        # 平安银行 PE 应在合理范围
        row = df[df["code"] == "000001"].iloc[0]
        self.assertGreater(row["pe_ttm"], 0)

    def test_zhb_industry(self):
        df = self.client.zhb_industry()
        self.assertGreater(len(df), 5000)
        self.assertIn("tdx_hy", df.columns)
        self.assertIn("sw_hy", df.columns)

    def test_zhb_block_index(self):
        df = self.client.zhb_block_index()
        # 合并 tdxzs.cfg(604) + tdxzs3.cfg(32730) 后应远超 500
        self.assertGreater(len(df), 500)
        self.assertIn("index_code", df.columns)
        self.assertIn("source", df.columns)
        # 880xxx 是概念/风格/地区，881xxx 是行业
        codes = df["index_code"].tolist()
        self.assertTrue(any(c.startswith("880") for c in codes))
        self.assertTrue(any(c.startswith("881") for c in codes))
        # 验证 tdxzs3.cfg 的板块指数被包含（如 881130 酿酒）
        self.assertIn("881130", codes)

    def test_zhb_sp_block(self):
        df = self.client.zhb_sp_block()
        self.assertGreater(len(df), 10000)
        names = df["name"].unique()
        self.assertIn("中证2000", names)

    def test_zhb_new_stock(self):
        df = self.client.zhb_new_stock()
        self.assertGreater(len(df), 0)
        self.assertIn("issue_price", df.columns)

    def test_zhb_bj_codes(self):
        df = self.client.zhb_bj_codes()
        self.assertGreater(len(df), 200)
        self.assertIn("name", df.columns)

    def test_zhb_stat2(self):
        df = self.client.zhb_stat2()
        self.assertGreater(len(df), 7000)
        self.assertIn("block_index", df.columns)

    def test_zhb_block_alias(self):
        df = self.client.zhb_block_alias()
        self.assertGreater(len(df), 30)
        self.assertIn("short", df.columns)
        self.assertIn("full", df.columns)


if __name__ == "__main__":
    unittest.main()
