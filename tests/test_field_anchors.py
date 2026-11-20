# -*- coding: utf-8 -*-
"""字段语义锚点测试 —— 守护 2026-11 解明的「品种分型 / 逐笔解码 / 字段语义」。

三层锚点（基线 `tests/fixtures/field_anchors.json`，由 `tools/gen_field_anchors.py` 采集）：

1. **decode**（离线，永远跑）：`decode_tick_fields` 的输入→输出黄金样本。
   冻结的是「品种 × 原始码值 → 语义列」的映射；改了码表/分派逻辑就会红。
2. **online**（联网，无网自动 skip）：固定历史日期的真实响应取值——
   债券/ETF 盘后/指数聚合笔/期货持仓变化/EX 权益类空转等。
3. **identities**（联网）：跨源恒等式，不依赖绝对值，抗基本面变化。

环境变量：
  - ``TDXPY_SKIP_FIELD_ANCHORS=1`` 整体跳过联网部分（CI 无网）
  - ``TDXPY_LIVE_ANCHORS=1`` 额外启用盘中实时字段锚点（0x122B 位名/快照 activity），
    仅在交易时段有意义，非交易时段自动 skip

值变了先按「换台复测 → 确认是云端改了 → 重跑 tools/gen_field_anchors.py」处置；
**不要**为了变绿直接改基线。
"""
import json
import os
import pathlib
import unittest

FIXTURE = pathlib.Path(__file__).parent / "fixtures" / "field_anchors.json"
SKIP_ENV = "TDXPY_SKIP_FIELD_ANCHORS"
LIVE_ENV = "TDXPY_LIVE_ANCHORS"


def _load():
    if not FIXTURE.exists():
        raise unittest.SkipTest("字段锚点基线不存在：先跑 tools/gen_field_anchors.py")
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def _assert_value(case, anchor_id, field, want, got):
    msg = "锚点 %s 的字段 %s 变了：基线 %r，实测 %r（云端数据定义或解析逻辑变更？）" % (
        anchor_id, field, want, got)
    if isinstance(want, float) and isinstance(got, (int, float)) and not isinstance(got, bool):
        case.assertAlmostEqual(got, want, places=6, msg=msg)
    else:
        case.assertEqual(got, want, msg=msg)


class TestDecodeAnchors(unittest.TestCase):
    """离线：逐笔解码的黄金样本（品种分型 + 码表 + 秒位还原 + unknow 兜底）。"""

    def test_decode_golden(self):
        from tdxpy.tick_fields import decode_tick_fields

        data = _load()
        self.assertGreater(len(data["decode"]), 0, "基线里没有 decode 锚点")
        for entry in data["decode"]:
            with self.subTest(anchor=entry["id"]):
                row = decode_tick_fields(
                    entry["bs_flag"], entry["trade_count"], entry["asset_class"],
                    ex_channel=entry["ex_channel"], hour=entry["hour"], minute=entry["minute"],
                )
                for field, want in entry["expect"].items():
                    _assert_value(self, entry["id"], field, want, row.get(field))


class _OnlineBase(unittest.TestCase):
    """联网锚点公共前置：无网/环境变量关闭时整体 skip。"""

    client = None

    @classmethod
    def setUpClass(cls):
        if os.environ.get(SKIP_ENV) == "1":
            raise unittest.SkipTest("%s=1，跳过字段锚点联网部分" % SKIP_ENV)
        from tdxpy.client import TdxClient

        cls.client = TdxClient()
        try:
            cls.client.security_count(1)  # 业务探测：能建连但返回垃圾的假活服务器会在这里失败
        except Exception as exc:  # noqa: BLE001
            cls.client.close()
            cls.client = None
            raise unittest.SkipTest("字段锚点联网前置失败：%s" % exc)

    @classmethod
    def tearDownClass(cls):
        if cls.client is not None:
            cls.client.close()


class TestOnlineAnchors(_OnlineBase):
    """联网：固定历史日期的真实响应取值。"""

    def test_online_golden(self):
        data = _load()
        entries = data["online"]
        self.assertGreater(len(entries), 0, "基线里没有 online 锚点")
        for entry in entries:
            with self.subTest(anchor=entry["id"]):
                df = getattr(self.client, entry["call"])(*entry["args"], **entry["kwargs"])
                self.assertIsNotNone(df, "锚点 %s 返回 None" % entry["id"])
                if entry.get("nrows") is not None:
                    self.assertEqual(len(df), entry["nrows"],
                                     "锚点 %s 行数变了：基线 %s，实测 %s"
                                     % (entry["id"], entry["nrows"], len(df)))
                if len(df) == 0:
                    self.fail("锚点 %s 返回 0 行（服务器数据缺口或解析回归）" % entry["id"])
                rec = df.iloc[entry["row"]]
                for field, want in entry["expect"].items():
                    _assert_value(self, entry["id"], field, want, rec[field])
                for field, sub in entry.get("contains", {}).items():
                    self.assertIn(sub, str(rec[field]),
                                  "锚点 %s 的 %s=%r 不再包含 %r（帧内未解析字节布局变了？）"
                                  % (entry["id"], field, rec[field], sub))


class TestIdentityAnchors(_OnlineBase):
    """联网：跨源恒等式（不依赖绝对数值，抗基本面变化）。"""

    @staticmethod
    def _mac_ticks_all(client, symbol, date):
        import pandas as pd

        frames = []
        start = 0
        while start < 40000:
            page = client.mac_ticks(symbol, date=date, start=start, count=1000)
            if page is None or len(page) == 0:
                break
            frames.append(page)
            if len(page) < 1000:
                break
            start += 1000
        return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()

    def test_ex_equity_amount_identity(self):
        """EX 权益类第 5 字段 = 成交额：amount/(close×trade) ≈ 1。"""
        for spec in _load()["identities"]:
            if spec["kind"] != "amount_ratio":
                continue
            with self.subTest(anchor=spec["id"]):
                df = self.client.bars_range(spec["symbol"], spec["date"], spec["date"])
                self.assertGreater(len(df), 0, "锚点 %s 无数据" % spec["id"])
                checked = 0
                for _, row in df.iterrows():
                    if not row["trade"] or not row["close"]:
                        continue
                    ratio = row["amount"] / (row["close"] * row["trade"])
                    self.assertAlmostEqual(
                        ratio, 1.0, delta=spec["tol"],
                        msg="锚点 %s：%s 的 amount/(close×trade)=%.4f，第 5 字段可能不再是成交额"
                            % (spec["id"], row["datetime"], ratio))
                    checked += 1
                self.assertGreater(checked, 0, "锚点 %s 没有可校验的行" % spec["id"])

    def test_delisted_prev_close_chain(self):
        """退市 K 线 0x052B 尾部 4B = 前收盘：prev_close[i] == close[i-1]（近端窗口）。

        注意：除权日的 prev_close 是**除权后**前收盘，与 close[i-1] 天然不等——
        跨除权日的链校验必须豁免除权日，本锚点取的是近端无除权窗口。
        """
        for spec in _load()["identities"]:
            if spec["kind"] != "prev_close_chain":
                continue
            with self.subTest(anchor=spec["id"]):
                df = self.client.delisted_bars(spec["symbol"], count=spec["count"])
                self.assertGreater(len(df), 1, "锚点 %s 数据不足" % spec["id"])
                df = df.sort_values("datetime").reset_index(drop=True)
                self.assertTrue(df["prev_close"].notna().all(),
                                "锚点 %s：该标的本应有前收盘价，却出现 None（哨兵误判？）" % spec["id"])
                for i in range(1, len(df)):
                    prev_close = df.loc[i, "prev_close"]
                    prev_day_close = df.loc[i - 1, "close"]
                    self.assertAlmostEqual(
                        prev_close, prev_day_close, delta=max(0.011, prev_day_close * 0.001),
                        msg="锚点 %s：%s 的 prev_close=%s ≠ 前一日 close=%s"
                            % (spec["id"], df.loc[i, "datetime"], prev_close, prev_day_close))

    def test_delisted_prev_close_states(self):
        """退市 K 线的 prev_close 是三态（真实值 / 哨兵 None / 0 无效）。

        全量翻页下同一标的会混合出现（单页抽样会得出"全哨兵"的假象）：
        断言至少存在 None 行与真实值行，且**绝不出现 0.0 伪价格**。
        """
        for spec in _load()["identities"]:
            if spec["kind"] != "prev_close_states":
                continue
            with self.subTest(anchor=spec["id"]):
                df = self.client.delisted_bars(spec["symbol"], count=spec["count"])
                self.assertGreater(len(df), 0, "锚点 %s 无数据" % spec["id"])
                col = df["prev_close"]
                self.assertFalse((col == 0).any(),
                                 "锚点 %s：出现 prev_close=0.0 伪价格（raw=0 未过滤？）" % spec["id"])
                self.assertGreater(int(col.isna().sum()), 0,
                                   "锚点 %s：预期存在哨兵/空洞导致的 None 行" % spec["id"])
                self.assertGreater(int(col.notna().sum()), 0,
                                   "锚点 %s：预期存在真实前收盘价" % spec["id"])

    def test_std_mac_tick_same_source(self):
        """std 历史分笔与 MAC 逐笔同源：同日同标的行数与总量一致。"""
        for spec in _load()["identities"]:
            if spec["kind"] != "std_mac_vol":
                continue
            with self.subTest(anchor=spec["id"]):
                std = self.client.ticks(spec["symbol"], date=spec["date"], all=True)
                mac = self._mac_ticks_all(self.client, spec["symbol"], spec["date"])
                self.assertGreater(len(std), 0)
                self.assertEqual(len(std), len(mac),
                                 "锚点 %s：std %d 行 vs MAC %d 行（两条通道可能不再同源）"
                                 % (spec["id"], len(std), len(mac)))
                self.assertAlmostEqual(float(std["vol"].sum()), float(mac["vol"].sum()),
                                       delta=max(1.0, float(std["vol"].sum()) * 1e-6),
                                       msg="锚点 %s：两通道总量不一致" % spec["id"])


class TestLiveFieldAnchors(_OnlineBase):
    """盘中实时字段（0x122B 位名 / 快照 activity）——需 TDXPY_LIVE_ANCHORS=1 且处于交易时段。"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if os.environ.get(LIVE_ENV) != "1":
            raise unittest.SkipTest("设 %s=1 才跑盘中实时字段锚点" % LIVE_ENV)
        from datetime import datetime

        now = datetime.now()
        if now.weekday() >= 5 or not ((9, 30) <= (now.hour, now.minute) <= (15, 0)):
            raise unittest.SkipTest("非交易时段（%s），实时字段无报价" % now.strftime("%H:%M"))

    def test_sh_float_shares_via_0x24(self):
        """沪市 0x24 = 流通股本（股）= 0x0B 流通股本（万股）×10000。"""
        df = self.client.mac_quotes(["sh.600000"], bits=[0x0A, 0x0B, 0x24])
        row = df.iloc[0]
        self.assertGreater(row["float_shares"], 0, "0x0B 流通股本为 0，可能读到全零占位行")
        self.assertAlmostEqual(float(row["field_0x24"]), float(row["float_shares"]) * 10000,
                               delta=float(row["float_shares"]) * 10000 * 0.001,
                               msg="沪市 0x24 不再等于流通股本（股）——分型定义可能变了")

    def test_sz_0x24_is_pe(self):
        """深市 0x24 = 市盈率（合理区间 0~5000，且不等于流通股本量级）。"""
        df = self.client.mac_quotes(["sz.000001"], bits=[0x0B, 0x24])
        row = df.iloc[0]
        self.assertGreater(row["field_0x24"], 0, "深市 0x24 为 0，可能读到全零占位行")
        self.assertLess(row["field_0x24"], 5000, "深市 0x24 超出市盈率合理区间")
        if row["float_shares"]:
            self.assertNotAlmostEqual(float(row["field_0x24"]),
                                      float(row["float_shares"]) * 10000, delta=1.0,
                                      msg="深市 0x24 变成了流通股本量级——市场分型可能反了")

    def test_snapshot_activity_positive(self):
        """0x122A activity = 快照笔数（盘中应 > 0）。"""
        row = self.client.mac_snapshot("sh.600000").iloc[0]
        self.assertGreater(row["activity"], 0, "activity 为 0，字段语义或快照解析可能变了")


if __name__ == "__main__":
    unittest.main()
