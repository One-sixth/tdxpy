# cython: language_level=3
import secrets
import warnings

import pandas as pd

from tdxpy.base_socket_client import BaseSocketClient
from tdxpy.base_socket_client import last_ack_time
from tdxpy.constants import HANDSHAKE_MODE
from tdxpy.constants import TDXParams
from tdxpy.helper import time_frame
from tdxpy.parser.setup_commands import NewHandshakeCmd
from tdxpy.parser.setup_commands import SetupCmd1
from tdxpy.parser.setup_commands import SetupCmd2
from tdxpy.parser.setup_commands import SetupCmd3
from tdxpy.parser.std.get_block_info import GetBlockInfo
from tdxpy.parser.std.get_block_info import GetBlockInfoMeta
from tdxpy.parser.std.get_block_info import get_and_parse_block_info
from tdxpy.parser.std.get_company_info_category import GetCompanyInfoCategory
from tdxpy.parser.std.get_company_info_content import GetCompanyInfoContent
from tdxpy.parser.std.get_delisted_bars import GetDelistedBarsCmd
from tdxpy.parser.std.get_finance_info import GetFinanceInfo
from tdxpy.parser.std.get_history_minute_time_data import GetHistoryMinuteTimeData
from tdxpy.parser.std.get_history_transaction_data import GetHistoryTransactionData
from tdxpy.parser.std.get_index_bars import GetIndexBarsCmd
from tdxpy.parser.std.get_minute_time_data import GetMinuteTimeData
from tdxpy.parser.std.get_report_file import GetReportFile
from tdxpy.parser.std.get_security_bars import GetSecurityBarsCmd
from tdxpy.parser.std.get_security_count import GetSecurityCountCmd
from tdxpy.parser.std.get_security_list import GetSecurityList
from tdxpy.parser.std.get_security_quotes import GetSecurityQuotesCmd
from tdxpy.parser.std.refresh_stream import RefreshSeqExhaustedError
from tdxpy.parser.std.refresh_stream import RefreshStreamCmd
from tdxpy.parser.std.refresh_stream import SEQ_LIMIT


from tdxpy.parser.std.get_transaction_data import GetTransactionData
from tdxpy.parser.std.get_xdxr_info import GetXdXrInfo


class TdxHq_API(BaseSocketClient):  # noqa
    def setup(self):
        if HANDSHAKE_MODE == "legacy":
            self._cmd(SetupCmd1).call_api()
            self._cmd(SetupCmd2).call_api()
            self._cmd(SetupCmd3).call_api()
        else:
            # 2026+ 现代服务器实测：老三条 SETUP 会话下 K 线命令(0x052D)返回空，
            # 必须换新式握手（cmd 0x000D 单条）；分时/历史分时/分笔等老构包命令不受影响。
            self._cmd(NewHandshakeCmd).call_api()

    @last_ack_time
    def get_security_bars(self, category, market, code, start, count, *, adjust=0):
        """
        # Notice：，如果一个股票当天停牌，那天的K线还是能取到，成交量为0
        :param category:
        :param market:
        :param code:
        :param start:
        :param count:
        :param adjust: 服务端复权模式（2026+ 新协议 42 字节 payload 支持）：0=不复权 1=前复权 2=后复权。
                       仅 HANDSHAKE_MODE="new" 时生效，legacy 模式下忽略（老 26 字节 payload 无此字段）。
        :return:
        """
        cmd = self._cmd(GetSecurityBarsCmd)
        cmd.setParams(category, market, code, start, count, adjust=adjust)

        return cmd.call_api()

    @last_ack_time
    def get_index_bars(self, category, market, code, start, count, *, adjust=0):
        """
        指数时间线
        :param category:
        :param market:
        :param code:
        :param start:
        :param count:
        :param adjust: 服务端复权模式，语义同 get_security_bars
        :return:
        """
        cmd = self._cmd(GetIndexBarsCmd)
        cmd.setParams(category, market, code, start, count, adjust=adjust)

        return cmd.call_api()

    @last_ack_time
    def get_delisted_bars(self, market, code, start=0, count=800):
        """
        退市股不复权日线（0x052B，2026-10 自 eltdx 移植）

        :param market: 市场（0=SZ 1=SH 2=BJ）
        :param code: 6 位数字代码
        :param start: 起始偏移（0=最新一根，向前翻页递增，语义同 get_security_bars）
        :param count: 条数（≤800）
        :return: OrderedDict 列表，布局同 get_security_bars（hour/minute 恒 0）
        """
        cmd = self._cmd(GetDelistedBarsCmd)
        cmd.setParams(market, code, start, count)

        return cmd.call_api()

    @last_ack_time
    def get_security_quotes(self, all_stock=None, code=None):
        """
        支持三种形式的参数
        get_security_quotes(market, code )
        get_security_quotes((market, code))
        get_security_quotes([(market1, code1), (market2, code2)] )

        :rtype: object
        :param all_stock （market, code) 的数组
        :param code{optional} code to query
        :return:
        """

        # if not all_stock:
        #     raise ValidationException('参数错误')

        if isinstance(all_stock, list) and TDXParams.MARKET_BJ in [x[0] for x in all_stock]:
            warnings.warn("此接口暂时不支持北证A股", DeprecationWarning, stacklevel=2)
            return None

        if all_stock == TDXParams.MARKET_BJ:
            warnings.warn("此接口暂时不支持北证A股", DeprecationWarning, stacklevel=2)
            return None

        if code:
            all_stock = [(all_stock, code)]
        elif (
            (isinstance(all_stock, list) or isinstance(all_stock, tuple))
            and len(all_stock) == 2
            and type(all_stock[0]) is int
        ):
            all_stock = [all_stock]

        cmd = self._cmd(GetSecurityQuotesCmd)
        cmd.setParams(all_stock)

        return cmd.call_api()

    def next_refresh_seq(self):
        """0x0547 刷新请求序号（连接槽级配额，1 起连续递增，65535 耗尽须重建连接）。

        服务端按序号路由 0x0547 响应与主动推送：请求 msg_id = ``0x0029_0000 | seq``，
        ``0x00290000`` 保留给服务端主动推送，seq 不可为 0、不可重号。
        配额计数非线程安全（无锁）——订阅模型下单线程调用；勿跨线程并发
        ``refresh_quotes``（重号会令响应路由错乱）。
        """
        seq = getattr(self, "_refresh_seq", 0) + 1
        if seq > SEQ_LIMIT:
            raise RefreshSeqExhaustedError(
                "0x0547 刷新序号配额耗尽（65535 次）——请重建连接（disconnect 后 connect）"
            )
        self._refresh_seq = seq
        return seq

    @last_ack_time
    def refresh_quotes(self, items):
        """0x0547 行情增量刷新（单次一问一答）。

        :param items: [(market, code, cursor), ...]，≤100 只；cursor 首刷传 0，
            续期传该代码最近一次返回的 update_time_raw
        :return: list[OrderedDict] 刷新记录（无效代码被服务端静默跳过，条数可能
            少于请求）；持续订阅请用 :meth:`subscribe`

        2026-11-10 实测：A 股三板（含北交所）/ETF/转债/B股/逆回购/指数全品种可用，
        价格与官方 get_security_quotes 逐位一致；扩展市场（EX 7727）不支持本命令。
        """
        cmd = self._cmd(RefreshStreamCmd)
        cmd.setParams(items)

        return cmd.call_api()

    def subscribe(
        self,
        codes,
        callback,
        *,
        timeout=0.5,
        reactivate_interval=7.0,
        on_error=None,
        filter_codes=True,
    ):
        """订阅式实时行情推送（独占本连接直到 close）。

        :param codes: ["sh600000", "sz000001"] 或 [(1, "600000"), ...]，去重后 ≤100 只
        :param callback: 每条刷新记录回调一次（参数为 OrderedDict）
        :param timeout: 单次推送轮询超时（秒）
        :param reactivate_interval: 游标续期间隔（秒），默认 7；None 禁用
        :param on_error: 轮询/续期/回调异常兜底
        :param filter_codes: 只派发订阅清单内的记录
        :return: :class:`~tdxpy.subscription.QuoteSubscription` 句柄；
            ``activate()`` 首刷 → ``run()`` 阻塞接收 / 循环 ``run_once()``；
            退出后调用 ``close()`` 释放连接

        用法::

            sub = api.subscribe(["sh600000"], on_quote)
            sub.activate()   # 首刷基线（可选）
            sub.run()        # 阻塞接收；sub.stop() / Ctrl+C 退出

        约束：订阅期间本连接独占（勿再发起其他查询）；heartbeat 必须 False。
        """
        from tdxpy.subscription import QuoteSubscription

        return QuoteSubscription(
            self,
            codes,
            callback,
            timeout=timeout,
            reactivate_interval=reactivate_interval,
            on_error=on_error,
            filter_codes=filter_codes,
        )

    @last_ack_time
    def get_security_count(self, market=1):
        """
        获取证券数量
        :param market:
        :return:
        """
        cmd = self._cmd(GetSecurityCountCmd)
        cmd.setParams(market)

        return cmd.call_api()

    @last_ack_time
    def get_security_list(self, market, start):
        """
        获取证券列表
        :param market:
        :param start:
        :return:
        """
        if market == TDXParams.MARKET_BJ:
            # 2026-09-27 实测：GetSecurityList(market=2) 会被现代服务器直接断连
            # （BrokenPipe 10058，count 接口正常返回 385）——pytdx 遗留挡板保留。
            # 北交所标的清单请走：get_security_count(2) + get_finance_info(2, code) 逐标的，
            # 或品种表（instrument）已有全量 BSE 标的。
            warnings.warn(
                "北交所（market=2）列表接口被服务器断连（2026-09-27 实锤，非客户端问题）——"
                "请用 get_security_count(2) + get_finance_info(2, code) 逐标的获取，或查品种表",
                UserWarning,
                stacklevel=2,
            )
            return None

        cmd = self._cmd(GetSecurityList)
        cmd.setParams(market, start)

        return cmd.call_api()

    @last_ack_time
    def get_minute_time_data(self, market, code):
        """
        获取当日分时数据（240 条）。

        2026-10-19：0x051D 新格式已破解并落地 parser（勘误：旧笔记的"0x0523"
        是笔误，当日分时命令字实为 0x051D）。新式握手会话下响应为
        [num u16][变长头部 58~75B（market+code ASCII+varint 摘要含 close 锚点）]
        + 与 0x0FB4 同构的差分记录流；parser 用"扫描记录起点+close 锚点自检"
        自适应定位，兼容 legacy 旧 6B 头格式。实测 13 品种（A股/ETF/BJ 股/BJ
        固收）锚点自检全过，价格与 0x0FB4 基准一致。
        :param market:
        :param code:
        :return:
        """
        cmd = self._cmd(GetMinuteTimeData)
        cmd.setParams(market, code)

        return cmd.call_api()

    @last_ack_time
    def get_history_minute_time_data(self, market, code, date):
        """
        获取分钟线历史数据
        :param market:
        :param code:
        :param date:
        :return:
        """
        cmd = self._cmd(GetHistoryMinuteTimeData)
        cmd.setParams(market, code, date)

        return cmd.call_api()

    @last_ack_time
    def get_transaction_data(self, market, code, start, count):
        """
        获取分笔数据
        :param market:
        :param code:
        :param start:
        :param count:
        :return:
        """
        if not time_frame():
            warnings.warn("目前不是交易时间段, 此接口必须在交易时间才能使用", DeprecationWarning, stacklevel=2)
            return None

        cmd = self._cmd(GetTransactionData)
        cmd.setParams(market, code, start, count)

        return cmd.call_api()

    @last_ack_time
    def get_history_transaction_data(self, market, code, start, count, date):
        """
        分笔历史数据
        :param market:
        :param code:
        :param start:
        :param count:
        :param date:
        :return:
        """
        cmd = self._cmd(GetHistoryTransactionData)
        cmd.setParams(market, code, start, count, date)

        return cmd.call_api()

    @last_ack_time
    def get_company_info_category(self, market, code):
        """
        公司信息类别（F10 分类列表）。推荐走门面 `TdxClient.f10_categories`
        （带分类缓存与 filename_raw 原样回传）。

        :param market: 市场（0=SZ / 1=SH；BJ 不支持）
        :param code: 代码
        :return: 条目列表 [{name, filename, filename_raw, start, length}, ...]
        """
        if market == TDXParams.MARKET_BJ:
            warnings.warn("此接口暂时不支持北证A股", DeprecationWarning, stacklevel=2)
            return None

        cmd = self._cmd(GetCompanyInfoCategory)
        cmd.setParams(market, code)

        return cmd.call_api()

    @last_ack_time
    def get_company_info_content(self, market, code, filename, start, length):
        """
        公司信息内容（F10 分类正文）。推荐走门面 `TdxClient.f10_content`。

        :param market: 市场（0=SZ / 1=SH；BJ 不支持）
        :param code: 代码
        :param filename: 数据文件名——**推荐传分类响应的 `filename_raw`
            （GBK 原始 bytes 原样回传）**；str 按 GBK 编码
        :param start: 数据起始偏移
        :param length: 数据长度
        :return: GBK 解码正文（replace，生僻字可见）
        """
        if market == TDXParams.MARKET_BJ:
            warnings.warn("此接口暂时不支持北证A股", DeprecationWarning, stacklevel=2)
            return None

        cmd = self._cmd(GetCompanyInfoContent)
        cmd.setParams(market, code, filename, start, length)

        return cmd.call_api()

    @last_ack_time
    def get_xdxr_info(self, market, code):
        """
        除息除权信息
        :param market:
        :param code:
        :return:
        """
        cmd = self._cmd(GetXdXrInfo)
        cmd.setParams(market, code)

        return cmd.call_api()

    @last_ack_time
    def get_finance_info(self, market, code):
        """
        财务信息
        :param market:
        :param code:
        :return:
        """
        cmd = self._cmd(GetFinanceInfo)
        cmd.setParams(market, code)

        return cmd.call_api()

    @last_ack_time
    def get_block_info_meta(self, block_file):
        """
        板块元信息
        :param block_file:
        :return:
        """
        cmd = self._cmd(GetBlockInfoMeta)
        cmd.setParams(block_file)

        return cmd.call_api()

    @last_ack_time
    def get_block_info(self, block_file, start, size):
        """
        板块内容
        :param block_file:
        :param start:
        :param size:
        :return:
        """
        cmd = self._cmd(GetBlockInfo)
        cmd.setParams(block_file, start, size)

        return cmd.call_api()

    def get_and_parse_block_info(self, block_file):
        """
        下载并解析板块
        :param block_file:
        :return:
        """
        return get_and_parse_block_info(self, block_file)

    @last_ack_time
    def get_report_file(self, filename, offset):
        """
        下载财务报表文件
        :param filename:
        :param offset:
        :return:
        """
        cmd = self._cmd(GetReportFile)
        cmd.setParams(filename, offset)

        return cmd.call_api()

    def get_report_file_by_size(self, filename, filesize=0, reporthook=None):
        """
        Download file from proxy server
        :param reporthook:
        :param filename the filename to download
        :param filesize the file_size to download , if you do not know the actually file_size, leave this value 0
        """
        file_content = bytearray(filesize)
        get_zero_length_package_times = 0
        current_downloaded_size = 0

        while current_downloaded_size < filesize or filesize == 0:
            response = self.get_report_file(filename, current_downloaded_size)

            if response["chunksize"] > 0:
                current_downloaded_size = current_downloaded_size + response["chunksize"]
                file_content.extend(response["chunkdata"])

                reporthook and reporthook(current_downloaded_size, filesize)
            else:
                get_zero_length_package_times = get_zero_length_package_times + 1

                if filesize == 0 or get_zero_length_package_times > 2:
                    break

        return file_content

    def do_heartbeat(self):
        self.get_security_count(secrets.randbelow(1))

    def get_k_data(self, code, start_date, end_date):
        """
        【已废弃】旧式便捷 K 线拉取（upstream pytdx 遗留）。

        内部自带一套市场归属判定（"5"/"6"/"9" 前缀），与门面点分式规则不一致、
        对指数/北交所/扩展市场不支持；且一次最多拼 10 段 × 800 根（约 21 个月）。
        请改用统一门面：``TdxClient.auto().bars("sh.601919", period="day", all_pages=True)``
        （点分式 symbol 自包含市场，指数自动路由，std/ex 通吃）。

        :param code: 6 位代码（裸代码，市场按前缀猜）
        :param start_date: 起始日期
        :param end_date: 结束日期
        :return:
        """

        # 具体详情参见 https://github.com/rainx/pytdx/issues/5
        # 具体详情参见 https://github.com/rainx/pytdx/issues/21
        def __select_market_code(symbol):
            symbol = str(symbol)

            if symbol[0] in ["5", "6", "9"] or symbol[:3] in ["009", "126", "110", "201", "202", "203", "204"]:
                return 1

            return 0

        # 新版一劳永逸偷懒写法zzz
        # market_code = 1 if str(code)[0] == '6' else 0

        # https://github.com/rainx/pytdx/issues/33
        # 0 - 深圳， 1 - 上海

        result = pd.concat(
            [
                self.to_df(self.get_security_bars(9, __select_market_code(code), code, (9 - i) * 800, 800))
                for i in range(10)
            ],
            axis=0,
        )
        result = (
            result.assign(date=result["datetime"].apply(lambda x: str(x)[0:10]))
            .assign(code=str(code))
            .set_index("date", drop=False, inplace=False)
            .drop(["year", "month", "day", "hour", "minute", "datetime"], axis=1)[start_date:end_date]
        )

        result = result.assign(date=result["date"].apply(lambda x: str(x)[0:10]))

        return result
