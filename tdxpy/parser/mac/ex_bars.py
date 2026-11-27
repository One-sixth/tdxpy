# cython: language_level=3
"""MAC EX 通道命令（0x122D/E/F 帧首字节改写版）：港股/美股/期货/指数扩展行情。

协议探明（2026-10-19 在线实测，116.205.135.205:7727）：
  - 连接后须 login（0x2454 + 80B 载荷），此后请求帧首字节 0x1C→0x01（EX 模式）；
  - 0x122D/0x122E/0x122F 请求与响应**载荷与 A 股 MAC 通道完全同构**（同头/同记录
    布局），仅帧 flag 不同——因此本模块三命令直接继承 A 股 MAC parser，
    只覆写 send_pkg 帧构造器，解析逻辑零重复；
  - 市场段为 ExMarket id（HK_MAIN=31/US_STOCK=74/SHFE=30/CFFEX=47/HK_INDEX=27…），
    代码段 22s gbk（港股 5 位数字/美股字母/期货主力 RBL8 等）。
"""
from tdxpy.parser.mac._frame import repack_ex_frame
from tdxpy.parser.mac.mac_bars import MacBarsCmd
from tdxpy.parser.mac.mac_minute import MacMinuteCmd
from tdxpy.parser.mac.mac_ticks import MacTicksCmd


class ExBarsCmd(MacBarsCmd):
    """MAC EX 通道 K 线（0x122E；市场=ExMarket id，港股 31/美股 74/上期所 30…）。

    继承 A 股 MAC K 线解析（36B 记录/复权/周期表全复用），仅帧构造走 EX 模式
    （flag 0x01，repack_ex_frame 一步改写）。实测深度：美股日线 ~6945 根
    （1999-03 起）、港股 ~3500 根（2012-07 起）、期货主力连续 ~3171 根
    （2013-09 起）。

    ⚠️ 第 5/7 字段按市场分型（2026-11-20 TQ 官方对照）：期货第 5 字段 = 持仓量、
    第 7 字段 = 结算价（CUL8 逐值吻合）；港股/美股第 5 字段 = 成交额、第 7 字段 =
    流通股本（万股，AAPL 14,532,182,500 股与官方股本吻合）；恒指第 5 字段量纲未定性、
    第 7 字段为 0。
    """

    #: EX 通道：市场分型走 ExMarket（期货 vs 权益/指数）
    _EX_CHANNEL = True

    def setParams(self, market, code, category=4, start=0, count=700, adjust=0, times=1):
        super().setParams(market, code, category, start, count, adjust, times)
        self.send_pkg = repack_ex_frame(self.send_pkg)


class ExMinuteCmd(MacMinuteCmd):
    """MAC EX 通道单日分时（0x122D；18B 记录/均价线全复用）。

    港股 330 点/美股 390/恒指/期货 345 点（含夜盘）；响应头与 A 股 MAC 分时同构。
    一天点数随市场而变（A 股 240/港股 330/美股 390/期货 345），不设上限 cap，
    按响应实际条数解析。

    ⚠️ 第 5 个 4 字节字段按品种分型（2026-11-20 TQ 官方对照）：期货 = **u32 持仓量**
    （CUL8 末点 214,551 与当日 VolInStock 精确相等；按 float 读为 denormal 伪 0）；
    A 股/港股恒 0；美股为每只股票恒定的内部 ID（非行情数据，不输出）。
    """

    _MAX_POINTS = None

    #: EX 通道：市场分型走 ExMarket
    _EX_CHANNEL = True

    def setParams(self, market, code, date=0):
        super().setParams(market, code, date)
        self.send_pkg = repack_ex_frame(self.send_pkg)


class ExTicksCmd(MacTicksCmd):
    """MAC EX 通道逐笔成交（0x122F；18B 记录全复用）。

    ⚠️ 市场语义差异（2026-10-19 实测，2026-11-11 bs_flag/trade_count 定案）：
      - 美股/指数为分钟级聚合笔（同分钟多笔、trade_count=0）；
      - 期货逐笔 **bs_flag = 方向码×10000 + 秒**：``% 10000`` = 秒 [0-59]（十进制取模，非位运算）
        （与 std 秒位精确匹配 95.7%），``// 10000`` = 方向码（0=买/1=卖/2=中性，
        与 std direction 交叉纯度 86~94%）——本通道实际秒级精度，秒藏在 bs_flag 低位；
        **trade_count = 逐笔持仓量变化（≡ std zengcang）**，有符号 int32（负值散布全天
        各时段，非仅收盘段；实测 CUL8 2026-11-10 与 std zengcang 逐笔精确匹配 98.99%）；
      - 期货逐笔深度 ~5-7 个月（2026-11-11 复核，滚动保留）；港股逐笔无数据（分时可用）；
      - A 股 MAC tick（std 市场）bs_flag 是小值 {0,1,2,5,8}（8=集合竞价委托），
        不能按秒位解读——同一字段两市场编码不同（A 股是小值空间，没有秒位）。

    解码列（2026-11-20 引入，同日晚间原始列不再输出）：asset_class / bs_label /
    direction / bs_second / time_bs / variant_1_kind / trades / avg_price /
    position_change / unknow_1 / unknow_2。
    期货得到方向、真实秒与持仓变化（外盘 16/17/18/23 逐笔 trade_count 是日级 ΔOI
    错配伪值，0 和非 0 一律不写 position_change，真 ΔOI 走 bars().position；2026-11-30）；
    美股/港股/指数只有小值方向码（港股恒指 {2}=聚合笔），trade_count 恒 0 空转不输出数值列；
    实测期权 4/6/7/8/9/67 已并入 futures 解码，仅无样本期权 5/24/26 原始值落 unknow_1 / unknow_2。
    """

    #: EX 通道：市场分型走 ExMarket，trade_count 仅期货有语义
    _EX_CHANNEL = True

    #: trade_count 有符号 int32（2026-11-11 定案：EX 期货侧 = std zengcang 持仓变化，
    #: 负值散布全天，与 std zengcang 逐笔精确匹配 98.99%；美股/指数恒 0 不受影响）
    _TRADE_COUNT_FMT = "i"

    def setParams(self, market, code, date=0, start=0, count=1000):
        super().setParams(market, code, date, start, count)
        self.send_pkg = repack_ex_frame(self.send_pkg)
