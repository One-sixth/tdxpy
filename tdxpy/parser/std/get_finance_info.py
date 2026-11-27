# cython: language_level=3
import struct
from collections import OrderedDict

from tdxpy.parser.base import BaseParser


class GetFinanceInfo(BaseParser):
    def setParams(self, market, code):
        """

        :param market:
        :param code:
        """
        if type(code) is str:
            code = code.encode("utf-8")

        pkg = bytearray.fromhex("0c 1f 18 76 00 01 0b 00 0b 00 10 00 01 00")
        pkg.extend(struct.pack("<B6s", market, code))

        self.send_pkg = pkg

    def parseResponse(self, body_buf):
        """

        :param body_buf:
        :return:
        """
        pos = 0
        pos += 2  # skip num ,we only query 1 in this case

        market, code = struct.unpack("<B6s", body_buf[pos : pos + 7])

        pos += 7

        (
            float_shares,
            province,
            industry,
            updated_date,
            ipo_date,
            total_shares,
            state_shares,
            legal_person_shares,
            legal_shares,
            b_shares,
            h_shares,
            employee_shares,
            total_assets,
            current_assets,
            fixed_assets,
            intangible_assets,
            shareholders,
            current_liabilities,
            long_term_liabilities,
            capital_reserve,
            net_assets,
            main_revenue,
            main_profit,
            accounts_receivable,
            operating_profit,
            investment_income,
            operating_cashflow,
            total_cashflow,
            inventory,
            total_profit,
            after_tax_profit,
            net_profit,
            undistributed_profit,
            net_assets_per_share,
            reserved_2,
        ) = struct.unpack("<fHHIIffffffffffffffffffffffffffffff", body_buf[pos:])

        def _get_v(v):
            return v

        # 金额字段单位 = 千元（×1000 → 元）。2026-10-19 T0.1 实测门禁裁决：
        # 恒等式「股本raw(万股)×每股净资产 ÷ 净资产raw = 10.0」（600519/000002 双股交叉一致）
        # + 披露量级对照（茅台总资产 3090 亿 / 平安 6.03 万亿 / 万科 9598 亿，×1000 全吻合）。
        # 旧实现 ×10000 放大 10 倍（a-share-tdxdata 结论正确，pytdx 系沿用的误传）。
        # 股本字段单位 = 万股（×10000 → 股），维持不动。
        # ⚠️ 银行股（000001 实测）负债字段返回 0、meigujingzichan 错位（24≠52）——
        #    服务器对金融类股票的 finance 布局不同，银行股本字段的量级结论仍成立。
        # 2026-11-29 拼音字段全改英文（注释=中文语义，便于识别）
        result = OrderedDict(
            [
                ("market", market),
                ("code", code.decode("utf-8")),
                ("float_shares", _get_v(float_shares) * 10000),  # 流通股本（原 liutongguben）
                ("province", province),
                ("industry", industry),
                ("updated_date", updated_date),
                ("ipo_date", ipo_date),
                ("total_shares", _get_v(total_shares) * 10000),  # 总股本（原 zongguben）
                ("state_shares", _get_v(state_shares) * 10000),  # 国家股（原 guojiagu）
                ("legal_person_shares", _get_v(legal_person_shares) * 10000),  # 法人股（原 faqirenfarengu）
                ("legal_shares", _get_v(legal_shares) * 10000),  # 法人股（原 farengu）
                ("b_shares", _get_v(b_shares) * 10000),  # B 股（原 bgu）
                ("h_shares", _get_v(h_shares) * 10000),  # H 股（原 hgu）
                ("employee_shares", _get_v(employee_shares) * 10000),  # 职工股（原 zhigonggu）
                ("total_assets", _get_v(total_assets) * 1000),  # 总资产（原 zongzichan）
                ("current_assets", _get_v(current_assets) * 1000),  # 流动资产（原 liudongzichan）
                ("fixed_assets", _get_v(fixed_assets) * 1000),  # 固定资产（原 gudingzichan）
                ("intangible_assets", _get_v(intangible_assets) * 1000),  # 无形资产（原 wuxingzichan）
                ("shareholders", _get_v(shareholders)),  # 股东人数（原 gudongrenshu）
                ("current_liabilities", _get_v(current_liabilities) * 1000),  # 流动负债（原 liudongfuzhai）
                ("long_term_liabilities", _get_v(long_term_liabilities) * 1000),  # 长期负债（原 changqifuzhai）
                ("capital_reserve", _get_v(capital_reserve) * 1000),  # 资本公积金（原 zibengongjijin）
                ("net_assets", _get_v(net_assets) * 1000),  # 净资产（原 jingzichan）
                ("main_revenue", _get_v(main_revenue) * 1000),  # 主营收入（原 zhuyingshouru）
                ("main_profit", _get_v(main_profit) * 1000),  # 主营利润（原 zhuyinglirun）
                ("accounts_receivable", _get_v(accounts_receivable) * 1000),  # 应收账款（原 yingshouzhangkuan）
                ("operating_profit", _get_v(operating_profit) * 1000),  # 营业利润（原 yingyelirun）
                ("investment_income", _get_v(investment_income) * 1000),  # 投资收益（原 touzishouyu）
                ("operating_cashflow", _get_v(operating_cashflow) * 1000),  # 经营现金流（原 jingyingxianjinliu）
                ("total_cashflow", _get_v(total_cashflow) * 1000),  # 总现金流（原 zongxianjinliu）
                ("inventory", _get_v(inventory) * 1000),  # 存货（原 cunhuo）
                ("total_profit", _get_v(total_profit) * 1000),  # 利润总额（原 lirunzonghe）
                ("after_tax_profit", _get_v(after_tax_profit) * 1000),  # 税后利润（原 shuihoulirun）
                ("net_profit", _get_v(net_profit) * 1000),  # 净利润（原 jinglirun）
                ("undistributed_profit", _get_v(undistributed_profit) * 1000),  # 未分配利润（原 weifenlirun）
                ("net_assets_per_share", _get_v(net_assets_per_share)),  # 每股净资产（原 meigujingzichan/baoliu1）
                ("reserved_2", _get_v(reserved_2)),  # 保留字段2（原 baoliu2）
                # 空壳判定（2026-11-05 MEDIUM③，a-share-tdxdata e064228 判据在线实锤）：
                # 退市/无效票服务器返回全零行——code 全 \x00 且 ipo_date=0
                # （sz.000003 退市 / sz.999999 假票双样本；正常票 000001=19910403 对照）
                ("is_shell", not code.strip(b"\x00") or ipo_date <= 0),
            ]
        )

        return result
