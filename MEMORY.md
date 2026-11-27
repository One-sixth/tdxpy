# tdxpy 项目记忆

> 只记**当前有效**的架构决策、协议结论与运维约束，按主题组织。API 用法与协议帧/字段表以 `QUICK_REFERENCE.md` 为准；本文记决策、结论与坑。

## 项目记忆整理规则

**固定章节**（缺任何一章都算结构破损；新知识先归位再动笔）：

项目记忆整理规则 · 定位 · 架构与通道 · 字段与语义 · 数据可得性与服务器 · 行情订阅 0x0547 · 单位与系数 · 实用捷径 · 测试与锚点 · 工程约定 · 已知边界 · 待定工作 · 约定

**三类内容分流**：

- **知识**（当前有效的结论、参数、坑）→ 对应主题章节。这是唯一"可被依赖"的部分：读完主题章节就能干活。
- **待办**（未完成的研究/实现）→ 「待定工作」，一条一项，写清「要解决什么 + 入口线索」。
- **流水**（什么时候做了什么、为什么改）→ 只进 `untrack/改进历史.md`（整目录 gitignore、不跟踪）；其他章节不出现"某月某日改了 X"。**协议分析、改进文档、改进历史等过程性文档一律放 `untrack/`（报告与数据进 `untrack/investigation/`），不进版本跟踪。**

**流动规则**：

- 待定工作完成 → **从「待定工作」删除**，结论写进对应主题章节，并在 `untrack/改进历史.md` 留一行（日期 + 做了什么 + 结论落在哪一章）。
- `untrack/改进历史.md` 只记指针，不复制知识正文；同一件事不写第二遍。按日期倒序、一行一条；超过 ~30 条或跨月时压缩成阶段摘要。
- 每次整理后自查：① 固定章节齐全 ② 待定工作里没有已完成项 ③ `untrack/改进历史.md` 没有正文级细节 ④ 主题章节没有日期流水 ⑤ 章节间无重复表述。

**日期纪律**：日期只允许出现在三处——`untrack/改进历史.md` 条目前缀、会漂移数据或具体样本的出处说明（如服务器普查、`600000@2026-11-06`）、夹具/基线抓取时间。其余一律不写。

**历史 → 知识的消化**：整理时把 `untrack/改进历史.md` 里已完成条目的结论蒸馏进主题章节（缺的补、旧的改、作废的删），再压成摘要；**主题章节是知识，历史文件是索引**。

## 定位

pytdx 的延续/修复版，editable 安装到 normal 环境，供量化项目读取通达信数据（在线行情 + 离线 vipdoc 读写 + 财务文件解析）。

## 架构与通道

- **协议层**：现代服务器 new 握手（0x000D）+ 42B K 线 payload；legacy 老三条会话保留作回退（`TDXPY_HANDSHAKE_MODE=legacy`）——业务命令可用，但 **K 线 0x052D 返回空**（静默失败，别据此判断服务器死）。老 26B payload + 老 SETUP 被现代服务器全面拒收。K 线支持服务端复权 adjust=0/1/2。
- **四通道**：std(7709) / EX(7727) / MAC / MAC EX，各自独立连接与服务器池，全部懒加载。
  - **std**：`TdxHq_API`，个股/基金/转债/指数/北交所。
  - **EX**：`TdxExHq_API` + login(0x2454, 80B 冻结载荷)；19 台 login + 2 台 setup92（92B 帧，`EX_SETUP_SERVERS` 清单自动选，其中 103.221.142.82 独有 60 市场清单，含英股 75 / 港债 22）。**不 login 第一条命令即被踢**。
  - **MAC**：老三条 SETUP 会话 + 10B MAC 帧（flag 0x1C）+ 专用 3 台池。**只活在「老 SETUP 会话 × MAC 服务器」组合**——标准池服务器对 MAC 帧无响应，新握手会话下超时。
  - **MAC EX**：7727 + login + 帧首 0x1C→0x01；0x122D/E/F 载荷与 A 股 MAC 完全同构（parser 三子类只重写帧构造）。
- **命令矩阵**：std K 线/分笔/分时/五档/quotes/xdxr/finance/F10；EX 0x23FF K 线（28B 记录）+ 0x0B24/0x0C24/0x0D24 分时与日期区间（跨日 day_offset）+ 批量报价 0x122B（EX 帧）+ quote_list；MAC 0x122E K 线（≤700/页）/ 0x122D 分时 / 0x122F 逐笔 / 0x1231 板块 / 0x122C 成分 / 0x123D 竞价 / 0x1237 异动 / 0x122A 快照 / 0x1218 所属板块与资金流 / 0x122B 批量报价；**report file 0x06B9**：zhb.zip 盘后配置总包（8 个 parse 方法）+ tdxhy.cfg 单独拉取。各命令的字段语义见下文「字段与语义」。
- **MAC 周期编码**：0–6 与 std 同值；**7=固定 1min（times 被服务器忽略）、8=参数化 1min（times=2~240 实测全通）、9=day、10=季、11=年**。门面 `resolve_mac_period` 把 std "1min" 映射到 8（直传 7 会静默丢 times），未知周期/冲突 raise。分时点数随市场：A 股 240 / 港股 330 / 期货 345。
- **门面 `TdxClient`**（`client.py`）：唯一推荐入口；四连接懒加载 + 断线自动重建；symbol 点分式 `{市场别名}.{代码}`（sh.601919 / us.AAPL / hk.01398 / qd.AL8 / 上期所.cu2510），旧语法教学式 raise；返回统一 DataFrame。公开方法 45 个（含 8 个 zhb_* 盘后配置方法）。**顶部常量与纯工具已"剥叶子"到独立模块**（2026-12-01，client.py 2071→1489 行）：`servers.py`（四通道服务器池）、`facade_params.py`（周期/复权映射 + normalize/resolve）、`symbols.py`（点分式解析）、`pagination.py`（翻页/校验/守卫工具箱）、`probe.py`（三段业务探测）；client.py 保留同名再导出，`from tdxpy.client import X` 旧引用不变。
- **服务器池 `ServerPool`**（`pool.py`）：多连接并发批量下载用；轮转 + 健康分跳过 + 时段自适应限流（基准 15 / 分时 10 req/s，交易时段 ×1、盘前盘后 ×2·1.5、周末 ×4·3，封顶 200）。连接对象是轻量 `TdxHq_API` 实例而非 N 个门面；锁粒度=池锁只包「选服务器 + 轮转指针 + 取引用」三步，限流 `wait` 在 per-server 锁内。
- **健康分 `health.py`**：纯函数状态机（零依赖可离线单测）——成功 +0.2（上限 1.0）、失败 ×0.5（下限 0.05）、连续失败 ≥3 进入 120s 冷却、EWMA α=0.3 平滑延迟；选路键 `effective_latency = EWMA / score`；`_pick` 与 `_ensure_mac/mac_ex` 接入，类级 `_health` 跨 `auto()` 调用保持。
- **F10**：0x9B0F 取分类 + 0x9C07 取正文（GBK 拼包；`filename_raw` 必须原样回传，禁 str 往返）；门面 3 方法，分类列表按实例 TTL 1h 缓存；仅 sh/sz。
- **错误码**：`exceptions.py` 三段式——1000 通用/参数、2000 连接（池或选优全灭 2050）、2100 协议；异常带 `.code` / `.server`。
- **vipdoc 离线**：reader（日线/分钟线，股票/期货双模式）+ writer 对称写回；未登记代码段 raise 而非猜系数。
- **并发安全**：`BaseSocketClient._cmd()` 工厂统一注入锁、RLock 可重入、retry 下沉 call_api、心跳 daemon 化；管道超时须绕锁强关底层 socket，不可走 `close()`（内部锁被卡死任务持有会死锁）。
- **惰性导出**：`import tdxpy` 不加载 pandas（PEP 562）。

## 字段与语义

### 逐笔（MAC 0x122F / std 0x0FB5·0x0C17 统一语义列；EX 0x0FC6 保持 nature 口径）

- **动机**：`bs_flag` / `trade_count` 是原始码值且语义随品种变化（个股/债券=笔数、指数/ETF=均价×1000、期货=持仓变化），同名不同义，下游容易误用。
- **实现**：`tdxpy/tick_fields.py` —— `classify_std_asset`（代码段 → stock/fund/index/bond/preferred）、`classify_ex_asset`（ExMarket id → futures/option/index/stock）、`decode_tick_fields`（固定语义列，不适用处 None）、`build_std_tick_row`（std 两个分笔 parser 共用行组装，含"哪些品种的 num 视为成交笔数"的唯一判据）。
- **输出列**：`mac_ticks` / `mac_ex_ticks` / `ticks()`（std）三通道统一输出 `asset_class / bs_label / direction / bs_second / time_bs / variant_1_kind / trades / avg_price / position_change / unknow_1 / unknow_2 / unknow_bytes`，**原始 `bs_flag` / `trade_count` / `buyorsell` 不再输出**。
- **bs_flag 编码空间（按品种分派，禁止跨市场套表）**
  - 小值 `{0买, 1卖, 2中性, 5盘后段(15:05–15:29), 8竞价委托}`：个股 / ETF 基金 / **债券** / 北交所 / 美股 / 港股。
  - 指数 `{2聚合笔, 3开盘竞价}`：无单笔方向语义，`direction` 为 None。
  - 期货 `方向码×10000+秒`：`//10000` 0=买/1=卖/2=中性，`%10000`=秒 [0-59]（**十进制取模，不是位运算**；越界视为缺值），`time_bs` 还原 `HH:MM:SS`。与 std 秒位精确匹配 95.7%、方向纯度 86~94%。
  - 债券并入小值空间的依据：`sh.019547`（国债）45 行、`sh.113692` / `sz.123107`（转债）各 3000+ 行，`bs_flag ∈ {0,1,2}`；方向偏置与个股同构（0 后跌 66.9% / 1 后涨 66.9%，个股为 买→后跌 39.8% / 卖→后涨 43.8%）。
- **trade_count 语义分型**
  - 个股 / 债券 = **成交笔数**（有符号 int32；北交所 MAC 通道恒 0 属数据缺失；债券实测 0~92 小整数、中位 1~4，远非 price×1000≈121000；600000 当日 MAC 合计 56,437 笔 ≈ 真逐笔数）。
  - 指数 = 均价×1000；ETF/基金连续竞价段 = 均价×1000（`sh.510300` avg/price 均值 1.0000、std 0.0003）。
  - **ETF/基金盘后固定价格段（`bs_flag=5`，15:05–15:29）与竞价委托（8）转为成交笔数**（510300 1~77 笔、159915 同型）→ 解码器对 fund 的 5/8 走 `trades`，不输出伪均价。
  - 期货 = 逐笔持仓量变化（≡ std position_change，有符号 int32，逐笔精确匹配 98.99%）。
  - 美股 / 港股 / 恒指 = 恒 0（字段空转，已知无意义，不输出数值列）。
  - 优先股 / 无样本期权（5/24/26）= 逐笔 0 行 → 落 unknow 列；实测期权 4/6/7/8/9/67 与外盘 16/17/18/23 已并入 futures（2026-11-29，编码同构）。
- **命名**：成交笔数列叫 `trades`（不用 `trade_num`，避免与原始字段 `trade_count` 混淆）。
- **`amount` 列 + 指数 vol 特化（2026-11-27 方案 A）**：指数逐笔那唯一的 4B 量字段装成交额/100（百元）、**无成交量语义 → `vol=None`、真值在 `amount`=vol_raw×100（元）**；个股/基金/债券 vol 是真手数（保留）、amount=None；**EX 指数仅 HK_INDEX(27) 已特化（vol=None、amount=vol_raw×1000 元），非 27 EX 指数未实测不动**。帧级证据：0x122F 18B = time/price/vol/tc/bs 五字段占满、无独立 amount 字段（0x122A 快照才有 vol+amount 两字段）。列结构不变（vol 列仍在、值可 None），下游按列访问不 KeyError。见「单位与系数」。
- **未知值兜底（自增编号）**：`unknow_1` = 方向字段原值（原 `bs_flag`/`buyorsell`），`unknow_2` = 计数字段原值（原 `trade_count`）。判为未知：品种未实测（无样本期权 5/24/26/优先股/黄金46/套利65）或编码空间已知但取值不在表内（未登记代码段现为 fail-closed 直接抛 `NotImplementedError`，不再落 unknow）；「已知空转」不算未知，不写 unknow 列。逐笔记录位宽与类型已全部解明（定长 18B：time u32 / price f32 / vol u32 / trade_count i32 / bs_flag u16），故未知只保留整数原值，**不需要字节流兜底**。
- **整帧未解析字节 `unknow_bytes`**（`tdxpy/frame_residue.py`）：格式 `offset:length=hex`，多段 `;` 分隔，偏移为帧内绝对偏移。覆盖 MAC 逐笔（`0:29` + `31:8` + 尾）、std 历史（`2:4` + 尾）、std 实时（尾）、EX 历史 0x0FC6（`10:4` + 尾）、0x122A 快照（`0:8` + `76:20` + `148:68`，尾部 68B 即长期未解那段）。
- **std 接入**：历史分笔（`get_history_transaction_data`）用 `buyorsell` 走同一解码，价格按品种系数换算；实时分笔（`get_transaction_data`）与历史分笔价格均走 **`get_tick_coefficient`**（2026-11-30 债券 10× 修复：分笔帧 0.0001 档按 ×1000 存、quote/分时帧按 ×10000，故 4 类 [SH_BOND/SZ_BOND/BJ_BOND/BJ_PREFERRED] 分笔系数 ×10=0.001；此前误用 quote 尺度的 `get_security_coefficient` 致分笔债券低 10×；更早硬编码 /100 曾让 ETF 虚高 10 倍、转债 100 倍）。`num` 字段按品种分派——个股/债券 = 成交笔数（`trades`），**指数/ETF 基金 = 均价×1000（`avg_price`，盘后段同样）**，优先股/未登记段落 `unknow_2`；越界 `start` 的 2B 空帧按空结果返回（不按巨值 num 循环）。
- **内部消费点**：竞价委托过滤按 `bs_label == "竞价委托"`（`mac_ticks` 与 `index_trade_stats` 两处；未解码品种按原始码值 8 兜底——`_is_auction_order`，期货/指数不适用）；`index_trade_stats` 的笔数累加用 `trades`。
- **易回归点（改这块先看这几条）**：① `self.code` 必须存编码前 str，存 bytes 会让 `classify_std_asset` fail-closed 抛 `NotImplementedError`（不再静默全空）；② 解码类模块里用 `logger` 必须 import；③ `frame_residue` 遇 `start>end` 要过滤反向区间；④ EX 已知空转的 `trade_count` 非 0 时落 `unknow_2` 而非丢弃；⑤ `classify_std_asset` 不得放进记录循环；⑥ **std 实时 `num` 语义随品种**（个股/债券=笔数、指数/ETF=均价×1000），别一律当笔数；⑦ **std 实时/历史分笔价格必须走 `get_tick_coefficient`**（不是 quote 尺度的 `get_security_coefficient`！）——硬编码 /100 会让 ETF/转债虚高，误用 `get_security_coefficient` 会让债券分笔低 10×（2026-11-30 修复）；quote/分时/refresh 等非分笔通道才走 `get_security_coefficient`。
- **std ↔ MAC 同源**：600000@2026-11-06 两通道均 4094 笔 / 总 vol 642750，245 个分钟桶的笔数·量·金额·方向量零差异；差异只在时间精度（std `HH:MM` / MAC `HH:MM:SS`）与价格表示（std ÷100 两位小数 / MAC 浮点原值）。**`get_transaction_data`（0x0FC5 当日分笔）现代服务器已废弃（恒 0 笔）**——当日 tick 走历史分笔接口传今天，或 MAC `date=0`；`ticks()` 对当日返回 0 行，历史日期正常。
- **期货 tick 选通道**：MAC EX 侧有秒级精度但无开平性质/持仓字段；**首选 std `ticks()`（EX 路由）**——direction {-1,0,1}、position_label 中文开平、position_change 每笔持仓变化、price 定点 ÷1000、time 直接秒级，当天笔数与 MAC 同源相同（CUL8 20384 笔）。symbol 须交易所前缀（`上期所.CUL8`），`main.` 前缀空。
- **字段命名统一（2026-12-03，全库 breaking change）**：成交量唯一列名 `vol`（EX K 线原 `trade`、vipdoc reader/writer 与 EX 分时/逐笔原 `volume` 全改；reader×writer 往返两侧同步）；笔数唯一列名 `trades`（EX 行情列表 / index_trade_stats 输出原 `trade_count`，累计 `cum_trades` 保留）；分型列 `trade_count_kind`→`variant_1_kind`（对外列，含夹具/列常量同步）；盘口嵌套档位键 `bid_price`/`bid_vol`/`ask_price`/`ask_vol`（原通用名 `price`/`volume`，顶层 `vol`/`cur_vol` 不动）。协议原始多义载荷一律改中立名 **`variant_1`~`variant_7`**（按语义族：1=计数字段/2=方向字段/3=量载荷/4=K线第5字段/5=第7字段/6=盘口一档量/7=0x1237触发量），落点=各 parser 的解包变量 + `decode_tick_fields` 参数；**中立化只动原始载荷变量名、不预设语义**，解码仍按品种走 `decode_tick_fields`，对外语义列（`trades`/`avg_price`/`position_change`/`amount`/`vol` 等）与解码逻辑不变。**别名不重复编号**：EX `zengcang`=variant_1 别名、`nature`/`bs_flag`/`buyorsell`=variant_2 别名，按准则不另分配编号。102 CNI EX K 线第 6 字段开真成交量（万手），27/62/68/69/70 维持 None 待 oracle。有牙契约测试 `tests/test_field_rename_contract.py` 锁定"新名存在+旧名不存在+数值不变"。
- **内部拼音变量英文化（2026-12-03，纯内部改名对外零变化）**：struct 解包局部变量按输出列名英文化（EX 报价 `kaicang/zongliang/xianliang/neipan/waipai/chicang`→`today_open/total_vol/cur_vol/inner_vol/outer_vol/open_interest`、EX 逐笔 `zengcang`→`variant_1`、`nature_name`→`position_label`、财务 F10 与 XDXR 同理）。**variant 对齐（作者拍板）**：解包处 `direction` 装原始多义载荷却被同名覆写成解码方向 ±1/0（同名两义），故读载荷的 5 处改 `variant_2`，`nature` 保留兼容别名；输出列不动。对外列名/注释沿革/`unknow_*`/`reversed_bytes*`/`b1`/`b2`/`reserved_2` 不碰。**方法**：token-aware 替换（只改 `tokenize.NAME`）+ AST `ast.Name` 名锁（纯文本 `inspect` 会被沿革注释干扰恒红）+ 离线数值锚；行为锁对口财务/逐笔/XDXR 测试。


### MAC K 线 0x122E

- **第 7 字段三分型**：个股/基金 = 流通股本（万股/万份，600000=3,330,583.75 与官方 ActiveCapital 逐位相同；000002=971,511.31 用流通股本而非总股本；AAPL=1,459,418 万股）；A 股指数 = u16 上涨家数 | u16 下跌家数（上证 360/1963、深成 287/2631、沪深300 118/173 与官方 UpHome/DownHome 逐值相等）；期货（MAC EX）= 结算价。输出 `asset_class / position / float_shares / up_count / down_count / settlement`。
- **MAC EX 期货第 5 字段 = 持仓量**（不是成交额）：CUL8 2026-11-19 = 214,551 与 std EX bars `position` 精确相同；`amount` 置 0；第 6 字段 = 成交量。HK/US 第 5 字段 = 成交额、第 7 = 流通股本；恒指第 5 字段（≈22.9 万）量纲仍未定性、第 7=0。
- **00:00 收尾 bar**：分钟分支必须无条件解析时间（`time_num=0` 是 00:00 的合法值，当 falsy 缺值会错标 15:00，跨日夜盘品种每天丢一根 00:00）；MAC EX 的 `ExBarsCmd` 继承同一解析，一并生效；日线分支仍按 15:00 惯例。

### MAC 分时 0x122D

- **第 4 字段 vol**：个股/ETF = 真成交量（手），**指数 = 成交额/100（百元）、无成交量语义**（2026-11-27 实测：上证分时首点 244,638,050 vs 个股 15,377）——与逐笔帧同源坑，指数在分钟级以下服务端不给成交量、塞金额；下游勿把指数分时 vol 当手数。
- **第 5 字段**：期货与**期权** = u32 持仓量（按 float 读是 denormal 伪 0——必须 `unpack('<I', pack('<f', v))`；CUL8 末点 214,551 = 当日 VolInStock；50ETF 购 2800 = 30,608、HO 期权 = 21）；A 股恒 0；美股为每股恒定的内部 ID（非行情数据，不输出）。输出 `asset_class`、`position`（仅 futures/option）。

### MAC 快照 0x122A

- `activity` = 快照笔数（官方 ItemNum，10 只股票逐值相等，600000=4249 等）。
- `unknow_snap_f6`（原 `momentum`，2026-11-29 改名）：个股/ETF 恒 0，指数模板部分有值（上证 0.3191 等，数值随快照变动）；语义未知非动量（疑盘后交易/交易日口径，待盘中 oracle），与 0x122B 位 0x0E 恒等 20/20；MAC EX 报价无此字段。所谓"真动量在 0x122D 分时"是第三方参考实现（pytdxdata）的命名——该通道每条 18B，第 5 个 4 字节被它叫 momentum；tdxpy 同样解析该字段，但实测定性按品种分型：期货/期权=u32 持仓量（CUL8 末点 214,551 与官方 VolInStock 精确相等，按 float 读是 denormal 伪 0≈3e-40），A 股恒 0、美股为内部 ID→输出 position 或 None，**不是丢列、也非动量**。
- 尾部 `@148` 起 68B 未解，按原样进 `unknow_bytes`。

### 0x122B / 0x122C 位图

- **0x122B 请求位图 20B，0x122C 是 16B**——曾误用 16B 导致请求错位 4B，服务器回乱码列表（78/80 行垃圾跟随、行尺寸 104/108 漂移），一度误判"服务器忽略请求"。响应两者同构（位图 + `<IH` + 68B/行 + 字段流），共享 `_parse_members_response`。
- **位名（0x08-0x2D，与官方逐值对照定案）**：0x08 内盘、0x09 外盘、0x0A 总股本(万股)、0x0B 流通股本、0x0C 每股收益、0x0D 每股净资产、0x0E J_HalfYearFlag、0x0F 总市值(元)、0x10 动态市盈率、0x11 买一价、0x12 卖一价、0x13 日期、0x14 时间、0x17 涨速、0x18 买一量、0x19 卖一量、0x1A 现手、0x1B 换手率、0x1D 板块涨跌幅、0x20 涨停价、0x21 跌停价、0x24 见下分型、0x25 5 分钟涨速、0x26 均价、0x27 见下分型、0x29 净利润(万元)、0x2A 营业收入(万元)、0x2D 自由流通股本。
- **0x0A / 0x0B 是 float 而非 u32**（按 u32 读会得 1.24e9 量级垃圾；`_field_fmt` 已按 float 解析）。
- **0x1C / 0x1E / 0x1F / 0x22 / 0x23 / 0x2B / 0x2C / 0x2E / 0x2F 全市场零命中**（沪深约 7978 只有效证券稀疏扫描）——标准市场不填。
- **同一 bit 语义按「市场 + 品种模板」填充，不可全局套表**（0x0E 在指数模板下是活值；0x24/0x27 沪深分型不同，见下）。

### 位图分型字段（0x1D / 0x24 / 0x27 / 0x0C / 0x0E）

- **0x1D = 所属行业板块涨跌幅（%）**：600000 采样 -0.7412 与板块 881386 实时涨跌幅 -0.7412 逐位相同；同板块成员完全同值（四大行 −0.6061/−0.73；券商 600030 与 300059 跨沪深同 −0.9996；白酒 000858 与 002304 同 −2.4302）；**同交易所同板块严格同值，跨沪深有 0.06~0.08 差异**（两条行情源节奏不同，早期"跨所恒等"举例是瞬间巧合）。指数/ETF 该位为 0；全市场只出现在 00/30 段个股。
- **0x24 分型**：沪市个股 = 流通股本（**股**）（600519 1,250,081,664、601398 269,612,220,416，与 0x27×10000 精确对位）；深市个股 = **市盈率**（近官方 MorePE：000858 31.06/31.82、300059 24.04/24.05、301236 164.74/165.64，亏损股归零）；板块/指数 = 点位值（881386=2122.65）。
- **0x27 分型**：沪市个股 = 流通股本（万股）；深市恒 0；ETF = 单位净值（510300 3.9713、159915 2.2415）。
- **0x0C = 每股收益（报告期累计）**：600519 51.53 ≈ 净利 644.67亿 / 总股本 12.5亿股 = 51.57；亏损股 000002 = -2.01；ETF=0；只有个股有值。
- **0x0E = 官方 J_HalfYearFlag**（个股 9、ETF 12），但指数模板下是活值（0.061→0.2421）。

### 涨速与资金流字段（0x25 / 0x28 / flow5d）

- **0x25 = 5 分钟涨速（%）**：用 27 分钟 / 507 个 3 秒样本拟合，300 秒窗口平均偏差 +0.0058、绝对偏差 0.0643（15s/60s/120s/180s/240s/600s 均不如 300s），残差来自采样时刻与服务端计算时刻错位；与官方 `Zangsu` 逐值相等（5/5：0.6481 vs 0.65、0.2300 vs 0.23、0.0690 vs 0.07、−0.1085 vs −0.10、−0.0818 vs −0.07）。
- **0x28 = 净额类当日累计（元），含非成交信息，未解码**（保持原始列 `field_0x28`）：与 `main_net` 符号常相反（**不是主力净额**）；约 15:02 定格后恒定、竞价中途大幅跳动（**盘中/竞价中间值不可用于定性**）。6 种 bits 组合与批量/单只请求取值一致 → 解析未错位。绝对值可超全口径净额（多数标的在 1.4~1.6 倍，个别净额近 0 者比值畸大）→ 必含挂单/撤单/第三方分类信息。按单笔金额与手数逐档重建净额无一档对上，横截面相关性与内外盘方向均无法解释。定性须用终态全量数据，勿用中间值。
- **`mac_capital_flow`（0x1218 + 报表名 Stock_ZJLX）**：当日四值（主力/散户 流入流出 → main_net/retail_net 派生）+ 5 日六值；`flow5d_0/1` = 5 日流入/流出总额，`flow5d_2..5` 四值相加恒 ≈0（浮点残差）= 四档净额分解；**2026-11-29 四路调查定性六槽位全映射**：flow5d_0/1=5日主动买/卖总额（之和=5日成交额）、2=超大单净额、3=大单净额、4=中单净额、5=小单净额（5日累计元，与东财分档阈值不同、非逐值等价）；东财双接口互证 + 40只24排列唯一最优 + 三恒等式。eltdx 的 [3]=large/[4]=mid 猜测证实正确（旧质疑 [2]≠[0]-[1] 是口径混淆）。2026-11-29 用户拍板 A 已落地改名（buy_amount_5d/sell_amount_5d/xlarge_net_5d/large_net_5d/mid_net_5d/small_net_5d）。旧 std 资金流 0x0FFC / category=22 已下线（两种会话 + 6 台主机全 0 行）。
- **指数 `momentum` 取证结论**（即上条 `unknow_snap_f6`，列名与真动量辨析见「MAC 快照」条）：正面语义未定，但与 0x122B `field_0x0e` 精确恒等；排除涨速、笔涨跌、报告期月份及全部 TQ 字段/技术指标拟合。**推翻旧前提**：收盘后恒 0 不成立（收盘后非零稳定，"只有指数非零"改为"指数模板部分标的有值"）。`_MEMBER_FIELD_NAMES` 未登记 0x0E（输出通用 `field_0x0e`，无误标）；TQ 把它定义为 J_HalfYearFlag（指数12/个股9）对指数模板不适用。正面语义仍缺盘中 oracle（≥5 指数×多时点同刻三元组）。
- **0x1218 所属板块**（报表名 Stock_GLHQ）：27B 头 + GBK JSON，每行 9 列（类别/market/板块码/板块名/板块指数 close/pre_close + 3 个小整数 flag 未定）；板块码 880/881 段混合，可直接喂 `mac_members()`；头 @23 u16 = JSON 字节数；帧头 flag 0x1C/0x01 等价。

### EX 通道字段

- **K 线第 5 字段**：权益类 = float 成交额（`_AMOUNT_MARKETS` 覆盖 31/48/49/44/74 + 73 德股 / 78 新交所 / 75 英股 / 43 B转H / 22 港债——`amount/(close×trade)` 实测 0.99~1.02；改判前这些市场按期货分支读出 1.3e9 量级垃圾 `position`）；期货 = 持仓量。**HK_INDEX 27（2026-11-27 定案）**：第 5 字段 = 百万元成交额（f32），K线 amount=field5×1e6（元）、vol/trade=None；逐笔/分时 vol=元/1000 → vol=None、amount=vol×1000；不并入 `_AMOUNT_MARKETS`（27 走专用分支）。
- **历史分笔 `nature`**：0x0FC6 输出 `nature_mark`（//10000=方向码）与 `nature_value`（%10000=秒），与实时 0x0FC4 对齐；**港股系 31/48/49 独立编码 0=B/256=S/512=中性（方向码×256+秒）**，两列置 None（2026-11-29 补 49 修复误读）。秒位越界默认 raise、`ignore_invalid_second=True` 置 None（ticks() 透传），列结构另含 `second`/`position_change`/`position_label`（原拼音全改英文）。**EX 非27指数逐笔 volume（2026-11-30 取证）**：有数据的 42/62/68/69/70/102 全是真成交量、现有默认值正确（疑点不成立），12/105 无数据。
- **单只报价 `today_open` = 今开仓量**（原 kaicang）：恒等式 `today_open − vol = 当日持仓变化`（CUL8 106,956−109,180=−2,224=ΔOI；CU2612 36,286−38,281=−1,995；IF2612 88,500−84,087=+4,413）；`open_interest` = 持仓量（原 chicang，=官方 VolInStock）；港股/美股 today_open=0。其余报价列 `vol/cur_vol/inner_vol/outer_vol`（原 zongliang/xianliang/neipan/waipai，2026-11-29 全改英文）。
- **quote_list 期货块**：`extract_futures` 返回游标（曾误写 `return datalist`，第二块起抛 `can only concatenate list (not int)`）；现含块长校验（`len < 2 + num*300` → ValueError），解析异常不再静默吞。28/30/47 市场正常（2B 头 + N×300B）。
- **EX 主力连续（市场 60）数据面为空**；加权合约（L9）可用；商品期权 EX 通道无数据（换 tq-local/QMT/vipdoc 源）。

### std 报价与分时

- **0x053E 未命名字段**：`reversed_bytes9/100` = 涨速（=官方 Zangsu 逐值）；`active1`=`active2` = 当日成交笔数（=ItemNum）；`reversed_bytes3` = 开盘金额/100（OpenAmo 34,091,600 → 340,916）；`s_vol`/`b_vol` = 内盘/外盘；`reversed_bytes1` = −现价×100（主板个股；创业板/科创板为 0，ETF 另有含义）；`reversed_bytes4` 仍未定。
- **0x051D 分时头部 varint 摘要流**：已对上现价×100、−现价×100、总成交量（手）、内盘、外盘、开盘金额/100、现手；剩 1 个 ~11.2M 量级字段未定（600000/600519/300750 同量级，510300 大 10 倍）。
- **指数分时**：0x051D 指数帧头**有** close 锚点，但与累积末值差 1~9 raw（跨通道舍入噪声），严格相等自检失败 → 放宽自检（精确对齐 + vol≥0 + 价格序列最平滑候选）；指数判定统一走 `helper.is_index_code`（权威号段表 + market，含 SH881/SZ395）；平滑度只算相邻差分、不计首笔绝对价位 cum[0]（否则错选切进首 varint 的起点，末价 3606→159）；正确起点 sh.000001=90 / sz.399001=86 / bj.899050=71。股票仍走严格锚点。
- **0x1237 异动**：`idx` = 记录序号，`p1`/`p2`/`z`/尾 3B 在竞价样本恒 0；**`b1` = 涨跌方向（0=高于昨收 / 1=低于昨收，124/124）**，`b2` ∈ {1,2} 未定；请求尾部 5 参数（1,200,30,40,50,200）语义待探；码表外类型 0x15/0x16/0x1D/0x1E 待盘中样本。

### 退市 K 线 0x052B

- **接口定位纠正（2026-11-30）**：0x052B 是**不复权日线**通道，两方向不对称——① 在市股票也能查（实测 sh.600372 2026-11-27 仍日成交 2700 万股、收盘 10.65），故**非退市股专属**；② 但**退市股只有 0x052B 能查**——标准 `bars` 对 sz.000038/sh.600001/sh.600005/sh.600205/sz.000024 全部返回 **0 行**（0x052B 分别 5072/2752/4063/1764/5211 行）。所以工具名 `delisted_bars` 虽易误导（在市股也能查），但"退市股唯一通道"的定位是真的：查退市股必须用它，查在市股两个接口都行。
- 记录尾部 4B = **前收盘价×100**（u32，等于 `close_milli/10`），输出 `prev_close` 列（raw/100）。
- **无效值两种，都判 `None`**：`0x00010000`（65536 = 2^16，服务器未填的占位）与 `0`（1992–1997 老数据段、2008-12 的服务器空洞）。不判则输出 655.36 / 0.0 伪价格。
  - **占位实证（2026-11-30，原始帧实抓）**：65536 首次出现——sz.000038@2020-02-07（共 2024 条）、sh.600372@2023-08-08（3875 条）、sh.600005@2013-06-17（1430 条），均为连续占位段。**用户去通达信查 sz.000038/600005 当天 K 线看不到任何异常**（界面不显示昨收字段）——占位只影响隐藏的 prev_close 字段，OHLC/量完全正常。
  - **标准接口交叉验证（2026-11-30）**：sh.600372 的 2023-08 上旬，标准 `bars`(不复权) 与 0x052B 的 OHLC 完全一致（08-08 开15.12/高15.16/低14.82/收15.01）；标准 bars 无 prev_close 列、0x052B 该段 prev_close 全 NaN。真实昨收可从标准 close 序列反推（08-08 真实昨收=08-07 的 15.15），与占位 655.36 差 43 倍 → 坐实"占位=字段未提供，非数据错乱"，判 None 正确。
  - **655.36 真实价格风险排除（2026-11-30）**：退市股侧——20 只全量 0x052B 真实 prev_close 最高仅 **99.99 元**（sz.000024 2007-11-01），>=600 元行数 0。全市场侧——655.36 是合法价位（茅台/宁德/寒武纪/长春高新/石头科技都到过 650~660 区间，13/11/8/5/2 天），但精确查 5 只高价股**无一收盘恰好 655.36**（最近茅台 2018-04-18=655.64 差 0.28、宁德 2021-12-16=655.06 差 0.30）；且这些在市高价股的 0x052B prev_close 本就是占位 NaN（600372 2023-08 段全 NaN 同现象），撞车前提"填了真实 65536"不成立 → 双重保险，实际风险为零，无需消歧改造。
- **同一标的会三态混合**（真实值 / None / raw=0）：12 只退市股**全量翻页**统计——2 只全真实（sh.600001 2752 行、sh.600205 1764 行），10 只混合（sz.000038 5072 行中 None 2024 / 0 344 / 真实 2704；sh.600372 5656 行中 None 3870）。**单页抽样会得出"全哨兵"或"全真实"的假象**——`count=40` 与 `count=800` 的结论不同，必须 `all_pages=True`。
- **链校验必须豁免除权日**：`prev_close` 是**除权后**的前收盘，除权日 `prev_close ≠ close[i-1]` 属定义使然（sh.600001 的 11 个断点中 10 个命中 xdxr category=1 且数值精确吻合，如 10.54 vs 期望 10.536；sh.600005 12/12，含 10 转 10 的 3.76）。
- **深市 1996–1998 老数据的 `prev_close` 不可当"前收盘"**（2026-11-29 四路调查定案）：000013/000003/000038/000024/000511 全量断点是 **129~169 条**（旧记 46~87 条过期/口径不同，以全量实测为准），82~91% 集中在 1997；`prev_close` 实为服务端从本地 vipdoc `.day` 老数据 `rsv` 低16位忠实搬运（12,936 行 100% 匹配），系统性 1 分钱级噪声（中位 −0.01），少数大差值是 xdxr 除权后前收调整 → 该段 `prev_close` **不可当精确前收用于涨跌幅计算**，改用 close 序列差分。处置待拍板 A 标注禁用。
- 年份校验下限 1990（000038 有 1994 年数据，start=800 处出现 1998-12-28，设 2000 会误杀在线翻页）。

## 数据可得性与服务器

### 池与规模（普查快照，会漂移）

- 245 个 endpoint（tdxpy 四池 + TDX研究 五库清单去重），存活 121 台：std 101 / MAC 45 / EX 19 / MAC EX 3；124 台为已下线旧 IP。
- **STD_SERVERS 43 台**（业务探针双验证，`security_count` 全员一致）；**TCP ping 不代表业务可用**（有"握手正常 K 线空"反例），扩池依据以业务探针为准。
- **EX_SERVERS 19 台**（原 5 台扩到 19）：剩余 14 台逐一实测 connect 全通（85~213ms）+ RBL8 逐笔满页；抽 106.52.170.195 翻页全天 27,690 笔与内置池精确同源。新增按 connect 延迟升序排在尾部（多 worker 按序取台 = 前 N 台自动是低延迟台）。116.205.135.205 同时在 MAC_EX_SERVERS（两池连接独立）。
- **多 worker 消费纪律**：worker_id = 池索引一一对应，超池拒绝启动，换机重试只回绑自己的台（防同机并发触发限流/ban）。
- 产物与脚本分离：报告/逐台 JSON/清单/日志落 `untrack/`（整目录 gitignore）；流程 `tools/server_census.py` → `server_survey.py --workers 16` → `survey_report.py`。

### 深度（600000 样本，101 台高度一致）

- 日线 6423 根至 1999-11-10；5 分钟 ~23800 根（2024-10 起）；1 分钟 ~22770 根（2026-06 起）；tick/分时 2000 年起有数据、2001 起全覆盖（9 台更浅：2003/2007/2018/2020 起）；**std 历史分笔 2006 年起、MAC 逐笔 2000 年起、EX 仅数月级**（更早的分钟级走 `minute_history` 按日合成）；xdxr 1999-11 起、F10 16 类。MAC 逐笔时间戳 3 秒节奏为主（3s 占 94%），2015 前老数据 `trade_count` 恒 0、秒粒度退化为分钟（14:59:00 群聚）。EX：港股 00700 起 2004-06、美股 AAPL 起 1980-12-12、上期 RBL8 起 2013-08；期货 tick 深度 ~5-7 个月滚动保留（旧记 ~1 个月不准）。
- 品种数：std 深 24628 / 沪 27845（或 27668）/ 京 393；北交所仅 K 线 + finance 可用（quotes 空、security_list 断连）。EX 51–60 市场覆盖港美英德新、国内五所期货、外盘商品、外汇、国际指数、宏观。
- **早期 tick 数据稀疏有空洞**（非周末），按「有/无」二分会得错误边界，须用年度密度扫描；样例代码格式错会误判板块无数据（英股用 AZN、港债用五位如 04286）。

### 分页硬上限与自适应翻页

- **服务器契约**：std K 线 800（超限抛 `TdxFunctionCallError`）、std 分笔 2000（超限静默截断）、std 列表 1000、五档 80 代码、EX 分笔 1800、EX K 线 700、MAC 逐笔 1000、MAC K 线 700（均静默截断）；count 字段 u16，>65535 客户端打包即错。
- **`_paginate_adaptive`**：静态钳制（`hard_limit`）+ 运行时自适应（每次「返回数 < 有效页」都降到实际返回数继续，空页结束，可吸收任意次欠填）+ `max_requests=20000` 熔断。已接入 `bars(all_pages)` / `delisted_bars` / `ticks(std)` / `ticks(ex)`。
- **别用一次性 probed 标志**：连续两次短页会丢数（6000 条丢 1500）；「None 降档重试」是死代码（`eff ≤ hard_limit` 恒成立，std K 线超限走抛错路径）。

### 服务器行为与坑

- 历史分时（0x0FB4）可拉任意历史日 240 点；当日分时同接口，交易时段也可能返回空（时间敏感用例须守卫）。
- **MAC 池首连偶发失败 + `_ensure_mac` 不自动换台**：绑定 `mac_host` 连不上时只记健康分、不试池内其他台（多 worker 侧须清 `client._mac_host=None` 触发重选）；139.9.52.158 老三条 SETUP 首连偶发 `other errors`。
- SH 证券列表深分页被限速（每页 10s+ 直至超时），定位转债别扫深列表；BJ 列表命令直接断连（挡板警告是正确防御）。
- 行情协议下载通道对 tdxfin/.zip 财务包已死（全 0 字节），财务只能走 HTTP 站；最新季度财务包可能是空壳占位（md5 通过但 parse 报错），取数用上一季。
- 期货退市合约（cu2610/cu2510）tick/日线/分钟线全空，仅主连 L8/加权 L9 可查；绝对持仓量只能从 bars 的 VolInStock 拿。
- 外盘期货日线深度千根级；首尾「未来 bar」是服务端**交易日/时区口径**（按交易日返回下一交易日 bar，`start=0,count=1` 即有真实数值，跨 4 台 + 0x0D24 第二协议一致），客户端翻页正确、非错乱（2026-11-29 定性）。

## 行情订阅 0x0547

- **协议**：std 7709 通道，0x000D 新握手会话直发 0x0547（msg_id=`0x0029_0000|seq`），响应 XOR 0x93 解码；价格/五档与官方 `get_security_quotes` 逐位一致。单连接 seq 上限 65535。
- **游标 = `update_time_raw`**（服务端日内时刻，非单调序号，次日早盘变小也须跟随）；携带游标续期返回增量，紧随再续期 count=0；续期不影响推送流。7s 续期节奏。
- **推送**：服务端主动推 msg_id=0x290000，单只 ≈3s 一推（ETF≈2s、转债/回购≈3s、BJ 较稀）；无效代码服务端静默跳过（100 只请求回 70 条，缺的 30 只全为退市码）——**消费方必须按返回记录 code 对齐，不能按请求顺序对位**。
- **品种覆盖（21 品种矩阵）**：股/科创/创业、ETF、沪B、转债、逆回购、指数（盘口字段无效）、**北交所 market=2** 全部可订阅+推送。⭐ 官方五档命令对 BJ 返回 None，0x0547 却有 BJ 完整五档+推送（920002 实时价与当日实时日线 bar 逐位一致）。价格精度规律 = eltdx security_decimal（divisor 2/3/4 位 → 1/10/100，tdxpy 系数×100 即 divisor）。
- **实现**：`parser/std/refresh_stream.py`（帧构造 / XOR / marker 分割 / `price = delta_raw × coefficient` 全精度还原）、`subscription.py`（QuoteSubscription：7s 续期 + 推送派发 + stop/close + 断连自停 + `__del__` 兜底）、`hq.py`（`refresh_quotes` / `subscribe` / `next_refresh_seq`）、`client.py` 门面 `subscribe`（独立连接不占四池、`_pick` 移锁外、失败重选服务器）。仅标准市场（EX 协议级无此命令）。
- **易回归点**：推送多记录帧要按 2/3 元组分割（单帧一推的服务器行为会掩盖解包崩溃）；`raise_exception=False` 时 None 要防进 `_remember/_dispatch`；timeout=0 会触发 BlockingIOError；门面 subscribe 不得持锁做网络 I/O。

## 单位与系数

- 系数表按代码段登记（helper.py / reader 同步维护）：A 股 0.01、ETF 0.001、转债 0.0001、**BJ 固收（810 定转 / 82 优先股）0.0001**、**SH 75 债券发行/配号（754163/756163，dp=4）0.0001**、**SZ 140 优先股 0.01（号段特例）/ 其余 14 段 ABS+公司债 0.0001**——缺登记 raise，不许静默回退。
- **finance 金额字段单位 = 千元**：恒等式「股本raw(万股)×每股净资产 ÷ 净资产raw = 10.0」（600519/000002 双股一致）+ 披露量级对照双路裁决（pytdx 系沿用万元假设，20 字段全放大 10 倍）；股本字段 = 万股（×10000）不动；银行股 finance 布局特殊（负债字段 0、meigujingzichan 错位）。
- **逐笔 vol 按品种分型**（2026-11-27 方案 A）：个股/ETF/债券逐笔 vol=手（真成交量）；**指数逐笔量字段是成交额/100（百元）、无成交量语义 → `vol=None`，真值在 `amount`=vol_raw×100（元）**；EX 仅 HK_INDEX(27) 已特化（×1000 元），非 27 EX 未实测不动。这是服务端精确写入（20 组跨日期 Σamount/日线amount=1.0000±2e-6，std↔MAC 同源；帧级 0x122F 18B 单量字段）。旧记「指数成分股总手数」作废（数值近似巧合）。⚠️ `index_trade_stats` 的「手」是成分股逐笔聚合口径，与指数自身 tick 无关。
- **日线 bar vol = 股（指数与个股同口径，无分型）**：TQ 官方 oracle 定案（`get_market_data` 出参 `Volume|成交量(股)`、`Amount|成交额(万元)`，2025-11-24 TQ 与 tdxpy 日线 vol/amount 逐值相同）。曾误记"指数 vol=手（成分股总手数）"——那是 `amount/(vol×100)=14.18` 的循环论证巧合，作废；`get_index_bars` 与 `get_security_bars` 同走 `get_volume()` 路径。指数点位是加权价、非成分股均价，用逐笔 amount+点位反算成交量误差 +1%~+65%（数学不成立）。
- **方案 A 推广到所有分钟级接口（2026-11-27，#2–#7）**：指数在分钟级及以下数据面不给成交量、量字段位塞成交额；日/周/月、快照/报价给真成交量。改造 6 处：std K线 `bars()` 指数分钟、MAC K线 `mac_bars()` 指数分钟（vol=None、已有 amount 保持）、MAC 分时 `mac_minute()`（vol=None + amount=vol×100）、std 当日分时 `minute()` 与历史分时 `minute_history()`（vol=None + amount=vol×10000）、vipdoc `lc_min_bar_reader` 指数分钟（volume=None、amount 保持）。**倍率**：K线/vipdoc/MAC 分时/逐笔 ×100（百元→元），std 分时 ×10000（万元→元）；统一输出元。周期仅分钟（category 0/1/2/3/7/8），日/周/月 vol 真量不动。指数判定统一走 helper.get_security_type/is_index_code（号段表+market 维度，2026-11-28 起 bars 路由同口径、未知段 raise）；个股/ETF/债券/期货/期权不动。**std 快照 vol/amount（0x122A/0x122B）是真量真额不动**（TQ oracle 逐值 1:1 确证）；EX 27 快照 vol 是金额型，已在「EX 全市场 vol 定义收口」条清空；**0x053E/0x0547 盘口错标字段已另案清空（见下条）**。`min_bar_reader.py`（OHLC 缺陷另案）不动。有牙测试 `tests/test_index_vol_amount_columns.py` 24 条（3 项复审补丁各有专门测试钳住并经反驳注入验证）
- **EX 指数 #8 改造（2026-11-27 已落地）**：按 market=27 特化（不按 asset_class 一刀切）——HK_INDEX 逐笔/分时 vol=元/1000 → vol=None、amount=vol×1000；K线 vol/trade=元/1e7、field5=百万元 → vol/trade=None、amount=field5×1e6（元，f32 相对精度 ~1e-7）。覆盖 MAC 三通道 + EX std 四通道（0x23FF/0x0B24/0x0C24/0x0FC6/0x23FC）+ client.EX_TICK_COLS 空帧列。跨 4 日逐笔(≈2万笔)/分时(330点)/日线对 0x122B oracle 恒等式全 1.000000。**CSI(62)/CNI(102)/GLOBAL(12) 是真量禁改**；hk.01398/us.AAPL 未误改。vipdoc EX 日线 reader、0x122B 快照的遗留问题已在「EX 全市场 vol 定义收口」条处置
- **EX 全市场 vol 定义收口（方案 A，27 市场 × TQ oracle 全谱交叉）**：**量字段(vol/trade)是金额型**的市场**只有 market=27**（38/38 标的 vol×1000=amount、无第二个固定倍率）→ #8 按 market id 特化、禁按 asset_class 一刀切。注意"量字段金额型只有 27"与"b20-23 装 f32 成交额的市场有 27/62/68/69/70/102"是两件事——前者指 vol 位塞金额（仅 HK27），后者指 K 线记录第 5 字段是成交额（多个指数市场），勿混淆。四项已落地：① 快照 0x122B `_parse_members_response` 行内 `market==27` 且 amount 位同在时 `vol=None`（默认 8 位；自定义 bits 只请求 vol 则保留不丢数）；② vipdoc EX 日线 `exhq_daily_bar_reader` 从 `{market}#{code}.day` 提取 market（非格式 raise fail-closed），27/62/68/69/70/102 的 b20-23 按 f32 重解为末尾 `amount` 列并 **×1e6 转元**（原 f32 单位是百万元；旧注释标"元"是循环论证误标）——**68/69/70 已由 oracle 确证同形态（2026-11-29：17 标的误差 4.5e-8、1803/1803 跨市场字节同一性）纳入分型，旧的"无 oracle 不改造、u32 垃圾透传"结论作废**；`vol_in_stock=None`；writer 对称 ÷1e6 保往返无损；③ 27 的 `settlement=None`（金额型、倍率未闭环）；④ `classify_ex_asset(25)=futures`（25 入 `_EX_FUTURES`，mac_bars 走期货分支 amount=0.0/position=field5/settlement=field7，消除持仓量误标 amount）。reader→writer 往返无损：writer `_encode_row` 对 vol_in_stock=None 由 amount 反算 f32 位、jiesuan=None 写 0.0。**68 镜像子集例外（2026-11-30 取证）**：TX0001/0002/0004 的 tail(20:32) 是 62 对应指数字节镜像（1803/1803 全等、OHLC 0/1803），amount 非自身成交额——仅对该镜像子集降级/标注，不一刀切。对应测试 `tests/test_ex_vol_full_spectrum.py`。
- **盘口指数错标字段（2026-11-27 已落地，错误语义不传递）**：0x053E/0x0547 指数行 `bid_vol1`/`ask_vol1` 实为涨跌家数 → 清空原列 + 末尾新增 `up_count`/`down_count`（对齐 mac_bars，逐值精确 5/5 含 SH881）；`bid_vol2/3`/`ask_vol2/3`、各档价格、`cur_vol` 无效 → 清空 None；0x0547 嵌套 buy_levels/sell_levels 整体 None；个股全字段保留。判定用 `classify_std_asset`（权威含 SH881；`_is_index_code` 2026-11-28 起已改为 `is_index_code` 薄包装、同为权威口径含 881）。vol/amount/s_vol/b_vol 真量真额不动
- 服务器 bar 标签 = 结束时刻制；无成交分钟用前收盘价填充 vol=0；分笔是 3 秒快照口径，同分钟内笔序依赖服务器返回顺序。
- **bj 81/82 段定性**：810 = 定向可转债（BJ_BOND）、820/82 = 优先股（BJ_PREFERRED），价格 raw×10000；80/811+ 为政府债券不登记（raise 防御）。
- **42B payload vol/amount 量级**：000001 日线 vol 1.27 亿股、vol×close/amount=1.007 自洽（a-share 26B f32 的 vol 结论不适用于 42B 布局）。

## 实用捷径

- 交易日历：`bars(symbol, period="day", all_pages=True)` 的日期列表即该标的全部交易日。
- QMT 代码转换：`510050.SH` → `rsplit('.', 1)` 拆后 swap+lower → `sh.510050`。
- 指数 tick 无数据日返回无列空 DataFrame，下游按列访问前必判 `len(df)`。
- **字段定性用官方客户端做 oracle**：通达信运行后 tqcenter HTTP（`127.0.0.1:17709`）可取 `get_market_snapshot` / `get_stock_info` / `get_more_info` / `get_market_data`，与原始帧逐值比对是最省事的定性手段（0x122B 位名、0x122A activity、0x24/0x25 都是这样钉死的）。探针脚本在 `untrack/`（`tq_query.py` / `probe_bits_*.py` / `probe_mac_raw_fields.py`）。
- 探针与一次性脚本放 `untrack/`（gitignore），长期复用的进 `tools/`。

## 测试与锚点

- **两层锚点**（都靠生成器采集、勿手改夹具）：
  - **历史 K 线矩阵**（`test_anchor_matrix.py` + `fixtures/anchor_matrix.json`，生成器 `tools/gen_anchor_matrix.py`）：覆盖 std/EX/MAC 各通道 K 线、分笔、分时、xdxr、财务，1999→2026（含 998 点 / 2007 顶 / 2008 底 / 熔断 / 疫情）。**双服务器交叉验证**，只写两台一致值；tick 笔数带容差（000001@2021-01-04 两台差 1 笔）；一律 adjust=0。选日期前须确认当日有 bar（600000@2015-06-12 停牌；RSL8 2020-01-06 换月断档）；采集端与测试端翻页窗口一致（MAC 4×700）。`std_tick` 的 `first_time/last_time` 是**返回序列首/末笔**，服务器分笔非时间序（有 last<first 样本），勿读作当日最早/最晚。
  - **字段语义矩阵**（`test_field_anchors.py` + `fixtures/field_anchors.json`）：三层——decode 黄金样本（`decode_tick_fields` 输入→输出冻结，离线永远跑）、online 固定历史日期取值（债券/ETF 盘后/指数聚合笔/期货持仓变化/EX 权益空转）、identities 跨源恒等式（EX `amount/(close×trade)≈1`、退市 prev_close 链、退市哨兵全 None、std↔MAC 同源）。生成器 `tools/gen_field_anchors.py`（`--check` 只比对不覆盖）。
- **红了怎么办**：换台复测 → 确认云端真改 → 重采基线 → 同步本文与 `QUICK_REFERENCE.md`；解析回归则修 parser。盘中实时字段（0x122B 位名 / 快照 activity）需 `TDXPY_LIVE_ANCHORS=1` 且交易时段；无网设 `TDXPY_SKIP_FIELD_ANCHORS=1` / `TDXPY_SKIP_ANCHOR_MATRIX=1`。
- **覆盖范围**：离线重点 `routing_and_coefficient` / `pagination` / `ex_quote_list` / `minute_time_data` / `tick_fields` / `frame_residue` / `mac_field_decode` / `refresh_stream`；在线重点 `facade_smoke` / `server_guard` / `anchor_matrix` / `field_anchors`。联网方法体错误分支、`subscription` 实时派发、`min_bar_reader`（遗留 OHLC 缺陷）不测。
- **夹具都是真实响应存档**（抓取日期见文件）：`minute_*.bin`、`delisted_052b_sz000038.bin`、`mac_122e/122d/122f_sh600000.bin`、`mac_ex_122e_usAAPL / 122d_hk01398 / 122f_hkHSI.bin`；0x052B 差分累积与 eltdx 期望值逐字节对齐。换值须在线重抓核实，勿凭记忆改数。MAC 归一化断言写法：`code.rstrip(b"\x00")` 后再比（22s 字段零填充）。

## 工程约定

- **静态检查**：`ruff check tdxpy tests tools`（`ruff.toml`：`select = ["F","E9","B"]`，`tests/*` 忽略 B904）。核心代码零告警是常态。
- **异常与告警**：核心 `raise ... from e/None` 保留异常链；`warnings.warn(..., stacklevel=2)` 让告警指向调用方。
- **列常量**：`STD_TICK_COLS` / `EX_TICK_COLS` / `_MAC_TICK_COLS` 均为模块级（在 `tdxpy/client.py`，空结果补列用），不要在函数里造局部别名。
- **行尾**：工作树统一 CRLF（`.gitattributes` `* text=auto`，提交时归一为 LF）。
- **不许重复实现分笔行组装**：std 实时/历史两个 parser 共用 `build_std_tick_row`（复制过一次就漏了债券的 `trades`）。
- **内部名称零泄露**：项目目录内一切文件（代码/文档/注释/夹具）不出现真实人名与助手名，一律写"作者"；提交前跑 `tools/scan_repo_names.py <repo>`（工作区工具，扫工作树 + git 历史 + 提交身份），期望全 0 命中。

## 已知边界

客观限制，不是待办（待办见「待定工作」）：

- MAC EX 期货逐笔只有持仓变化（`position_change`），**没有绝对持仓量**——绝对量走 bars 的 `position`。
- 港股逐笔无数据（分时可用）；商品期权 EX 通道无数据（换 tq-local / QMT / vipdoc 源）；EX 主力连续（市场 60）数据面为空，加权合约（L9）可用。
- 北交所仅 K 线 + finance 可用：quotes 返回空、security_list 直接断连。
- std 当日分笔 0x0FC5 已废弃（恒 0 笔）；`ticks()` 对当日返回 0 行，历史日期正常。
- **`client.INDEX_CODE_PREFIXES` 是废弃别名（v0.2.8 保留一期），不是实际路由依据**：常量内容仍是旧三位表（000/880/999、399、899），但 `_is_index_code` 已是 `is_index_code` 的薄包装、`bars()` 已改用品种类型分支（`get_security_type`），二者均为两位前缀权威口径（SH 00/88/99、SZ 39、BJ 89 全段，含 881/395/890）。2026-11-28 抽验：881/882/395/390/890 判定全 True、`bars('sh.881121')` 正确返回指数 K线。⚠️ 勿据该废弃常量的三位内容判断"881 仍走错命令"——这是历史别名，不影响实际行为；新代码引用权威 `is_index_code`/`classify_std_asset`。

- 财务包：协议下载通道已死（全 0 字节），只能走 HTTP 站；最新季度可能是空壳占位，取数用上一季。
- 退市合约（cu2610/cu2510）tick/日线/分钟线全空，仅主连 L8/加权 L9 可查。

## 待定工作

未完成的研究与实现。完成一条就删一条，结论写进对应主题章节，并在 `untrack/改进历史.md` 留一行。

> **未解列的实验数据台账**：`untrack/investigation/语义列实验数据台账.md`——取证数据（标的/市场/时间/数据源/数值/反例）供续研直接复用；下文标"详台账"即指此文。定性结论写本章与「字段与语义」章，台账只作出处锚。

- **0x1218 unknow_a/b/c 正面语义**（旧名 flag_a/b/c，已改名）：unknow_a=板块级属性（跨247板块0不一致、值域0~24，旧"上界207"证伪）；unknow_b=恒0（1016/1016）；unknow_c=每股恰一个=1（指向板块中行业仅38.7%，无官方主板块字段，选块规则未定）。入口：TQ `get_relation`（POST 17709，参数 `stock_code`，**返回 UTF-8 非 GBK**）按 BlockCode join；反例 sh.600000→880829 低市净率、sz.000858→880857 证金汇金持股、600030→880671 中特估。详台账。
- **27 vipdoc `settlement` BIG 段正面口径**（SMALL 段已定案=前收，见「字段与语义」）：BIG 555 行（2024-03~2026-06）jz/TQ_Amount 中位 7.44e7、CV 27.92%、按月 1.16→0.6 分段缓变，无固定倍率。已排除：期货名义敞口说、固定倍率现货成交额说；jz 与恒指现货成交额相关（corr≈0.8474，同源）但非固定倍率。入口：需港交所期货 ClearPrice/VolInStock 外部数据（TQ 拿不到——HSIL8.OT stock_code error、HSI.HI IsQH=0）。当前 reader 清 None（安全）。详台账第3章。
- **0x28 真实口径**：标准行情复现不了，需 L2 委托/撤单数据；在拿到之前保持原始列 `field_0x28`。
- **0x1237 异动盘中段与码表外类型**：b1/b2 已在竞价 type=20 定性（b2={2,4}=|unmatched|、{1,5}=委托总量，详台账第4章）；剩请求尾部5参数（1,200,30,40,50,200）、码表外类型 0x15/0x16/0x1D/0x1E、盘中段（09:30+）分型（外推无同刻 oracle，约39%无样本）、b1 方向位反例，待盘中样本。
- **0x1231 板块 `board_type`**：除 0/1 未探（`rise_speed` 恒0已定性；涨速改走 TQ `Zangsu` / MAC 0x122A 位 0x17/0x25）。
- **逐笔编码未实测品种**：剩上海黄金 46、广州套利 65（挂牌空壳）、优先股（逐笔稀疏无在线锚点）。已并入 futures：期权 4/6/7/8/9/67 + 外盘 16/17/18/23（持仓变化为日级 ΔOI 错配伪值，一律清 None，详台账第8章）；25 已归类 futures；5/24/26 期权无样本落 unknow。
- **std 秒级周期（"5s"，category=13）**：数据可返回但 `get_datetime` 不适配其时间编码（读成乱日期 72296-25-80），传秒周期现明确 raise；要做须先解秒级时间字段布局。
- **std 实时分笔在线锚点**：实时接口（0x0C17）仅交易时段有数据，`field_anchors.json` 目前只覆盖历史分笔；盘中补 index/ETF 的 `avg_price` 与个股/债券 `trades` 锚点。
- **错误码 3000/4000 段**：目前无抛出点（限流是等待、解析失败返回空表），等行为变化再分配。
- **0x052B 哨兵与真实价歧义**：前收盘恰为 655.36 元（raw=0x10000）会被判 None。风险极低（退市股无此价），若要彻底消歧可用「与链上 `last_close_milli` 是否一致」二次判定。

## 约定

- **文档不写序号**：章节与条目一律不编号（不用 `## 1.`、「批次五」「MEDIUM①」「第三连接」），按标题检索；新增小节不做全篇重编号。
- 修改不自动 commit，由作者决定提交时机；API 变更同步 `QUICK_REFERENCE.md`。
- README 不修改；变更史只写在 `untrack/改进历史.md`，不散落到其他章节；不写文档级时间戳。
- **字段定性三原则**：① 用定格/收盘值（累计类字段会被竞价改写）② 全量翻页（只取首页会造符号翻转假象）③ 同刻配对。数值结论必须用终态全量数据复算后才能入库。
- **样本必须覆盖哨兵/空值分支**：只挑数据齐全的标的验证等于自证（0x052B `prev_close` 的哨兵就是这样漏掉的）。
- **同一字段按「市场 + 品种模板」分派，禁止跨市场套表**：落地前至少做「沪×深、股×基×指数×板块」四点交叉。
- **技术实锤 ≠ 处置权**：发现与既有设定冲突时，实锤是输入，改契约要作者拍板。
