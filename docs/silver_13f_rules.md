# Silver · 13F 清洗规则（CLO-53）

这份文档是 Databricks 上 13F Silver 层的规则书：Bronze 的原始字符串进来，清洗成带类型、带标记的两张表。**规则的唯一出处是这里**，代码在 [`spark/jobs/silver_13f.py`](../spark/jobs/silver_13f.py)，测试在 [`spark/tests/test_silver_13f.py`](../spark/tests/test_silver_13f.py)，notebook 是 [`spark/02_silver_13f.py`](../spark/02_silver_13f.py)。

口径上的硬要求：**和 Snowflake 的 `MART.FACT_FUND_HOLDING` 一致**（`snowflake/05_mart.sql` 第 5 段，CLO-60）。两边算出来的持有机构数必须对得上，否则 CLO-67 对账时会把规则差异当成数据问题查。本文每条规则都写明依据在哪一条 spec、哪一份 EDA。

## 0. 输入和输出

**输入**：CLO-52 的 Bronze 表 `<catalog>.bronze.thirteenf_{submission,coverpage,infotable}`。所有 SEC 列都是 string，按 `_source_period`（GCS 的季度目录名，比如 `01sep2025-30nov2025`）分区。

**输出**（`<catalog>.silver.*`，都按 `quarter` 分区）：

| 表 | 一行是什么 | 行数 |
|---|---|---|
| `thirteenf_filing` | 一份 13F 申报（= Bronze SUBMISSION 的一行），加上更正版规则算出来的角色 | = Bronze SUBMISSION |
| `thirteenf_holding` | 一行持仓（= Bronze INFOTABLE 的一行），清洗过 | = Bronze INFOTABLE |

**Silver 不删行**：期权、PRN、被替换掉的更正版、13F-NT 全都留着，只是打上标记。所以行数必须和 Bronze 逐表相等，这是 notebook 最后一段的检查。要筛行是下游的事，用 `is_effective` 和 `is_stock_holding` 两个列。

**分区为什么是 `quarter` 而不是 `_source_period`**：更正版规则按（机构, 季度）分组，而一个季度的申报会落在好几个数据集文件里（53 个季度里有 52 个这样，CLO-76），所以同一个季度必须一次性看全。正常跑法是不填 `periods`、整表重建。

**填了 `periods` 是什么意思**：它只用来*点名要重建哪些季度*（选中的那些文件里的申报碰到的季度），**不会缩小读取范围**。这些季度照样从整个 Bronze 重建，因为 `replaceWhere quarter IN (...)` 是整季替换，写进去的必须是这个季度的全部行。

> 11/21 Tianrun 在 PR #51 上指出的 bug：之前填了 `periods` 时，只把选中文件里的申报写回去，于是 `01sep2025-30nov2025` 里那几份 2025Q2 的迟交申报会把整个 2025Q2 替换掉，从 `01jun2025-31aug2025` 来的行全被删了。行数检查两边都按选中的 period 算，按构造必然相等，所以照样显示 MATCH，看不出来。现在两边都按重建的季度算。

## 1. VALUE 的单位：2023-01-03 按申报日切

SEC 把 13F 的 `VALUE` 从**千美元**改成了**美元**。

- **断点是 2023-01-03，这一天当天就已经是美元**（`VALUE_UNIT_SWITCH_DATE`）。
- **按申报日（`FILING_DATE`）切，不按季度末切。** 同一个季度末会同时存在两种单位：2022Q3 的持仓，2022-11 交的是千美元，2023 年才补交的那份是美元。
- 清洗后的列叫 `value_usd`（单位写进列名，CLAUDE.md 的约定）：`value_usd = VALUE × 1000`（申报日 < 2023-01-03）或 `VALUE × 1`。
- 原值留在 `value_as_filed`，当时的单位留在 `value_unit_as_filed`（`THOUSANDS_USD` / `USD`），方便对账。
- 申报日读不出来时乘数是 1，**绝不默认乘 1000**。

**"从哪个季度开始"的答案**：这个问题没有单一的季度答案，因为断点按申报日切。按季度末说：**2022Q4（截止日 2023-02-14）是第一个"按时申报的全部用美元"的季度**；2022Q3 及以前按时交的都是千美元，但它们的迟交件和更正版可能是美元。所以换算只能逐份申报看 `FILING_DATE`。

**依据**：`docs/eda/13f/thirteenf_eda.md` 第 2 节——按原样读，2023-01-03 之前申报的中位数隐含价格 $0.050/股，之后 $56.23/股，正好差 1000 倍；把前面乘 1000 以后两段落在同一量级（$50.12 vs $56.23），断点消失。`snowflake/05_mart.sql` 第 5 段用的是同一个常量和同一个判断列。

**测试**：`test_the_unit_break_is_2023_01_03_and_the_day_itself_is_already_dollars`、`test_one_quarter_end_can_hold_both_units_because_the_break_is_by_filing_date`、`test_2022q4_is_the_first_quarter_whose_on_time_filings_are_all_in_dollars`。

## 2. 更正版：base + 追加

这一节和 `docs/signal_spec.md` 3.2、`snowflake/05_mart.sql` 第 5 段逐条对应。实现是 `resolve_amendments()`，按（机构 CIK, 季度）分组，给每份申报算一个 `resolved_role`：

| `resolved_role` | 什么意思 | 进不进持仓 |
|---|---|---|
| `BASE` | 这个（机构, 季度）的底稿 | 进 |
| `ADDITIVE` | 交在 base 之后的 `NEW HOLDINGS`，合进 base | 进 |
| `SUPERSEDED` | 被 base 替换掉的（更早的原件、更早的 RESTATEMENT、交在 base 之前的 `NEW HOLDINGS`） | 不进 |
| `EXCLUDED` | `AMENDMENTTYPE` 为空或是别的值的更正版 | 不进 |
| `NOT_HOLDINGS_REPORT` | 13F-NT，或 `REPORTTYPE` 不在白名单里 | 不进 |
| `NOT_YET_VISIBLE` | 申报日晚于调用方给的 `as_of` | 不进 |

`is_effective = resolved_role IN ('BASE', 'ADDITIVE')`。

**怎么算是更正版**：`SUBMISSIONTYPE = '13F-HR/A'` **或** `COVERPAGE.ISAMENDMENT = Y`，有一个说是就算。`ISAMENDMENT` 在原件上大多是空的，空不代表是原件；反过来，全部 54 个文件里有 41 份类型写着 `13F-HR` 却勾了 `ISAMENDMENT`（CLO-76）。

**base 怎么挑**（和 SQL 的 `ORDER BY is_amend DESC, filing_date DESC, acc DESC` 一致）：

1. 候选 = 原件 + `RESTATEMENT`。有候选时，**RESTATEMENT 优先于原件**（哪怕有份原件交得更晚），同为 RESTATEMENT 取最晚的。
2. 一份候选都没有、只有 `NEW HOLDINGS` 时，**取最早那份当 base**，并且把它的 `is_amendment` 记成 FALSE（`is_orphan_base = true`）。这种其实是勾错了框的整份原件：全历史只有 2 家机构、16 个（机构 × 季度）、7,766 行股票持仓，每季都把整份持仓报成 `NEW HOLDINGS`，而且是该机构该季唯一的一份。整份丢掉会让这家机构从该季度凭空消失（spec 3.2，11/13 Frank 定；CLO-76 实测）。
3. 一份候选都没有、`NEW HOLDINGS` 也没有（只有类型不明的更正版）：这个（机构, 季度）没有 base，全部 `EXCLUDED`。

**哪些 `NEW HOLDINGS` 合进来**：`AMENDMENTTYPE` 正好是 `NEW HOLDINGS`、且**交在 base 之后**的。比最晚那份 RESTATEMENT 早交的不算——RESTATEMENT 是整份重报，已经包含了它，再合进来就重复了（11/12 Frank 定）。孤儿 base 在这一步会和自己比，两边相等、不满足"之后"，所以不会被数两次。

**同一天交的怎么分先后**：`FILING_DATE` 只到天，而这正是多数情况（这条规则影响的 24 个机构 × 季度里 19 个是同一天交的）。按 accession number 比，**编号大的算后交**。

**只看持仓报告**：`SUBMISSIONTYPE IN ('13F-HR', '13F-HR/A')` 且 `COVERPAGE.REPORTTYPE IN ('13F HOLDINGS REPORT', '13F COMBINATION REPORT')`。两个条件都要满足，和 SQL 的 inner join 等价；没有 coverpage 行的申报也落在 `NOT_HOLDINGS_REPORT`。

**`as_of`（时间点）**：`resolve_amendments(filings, as_of=...)` 可以传一个日期或一个 `{季度: 日期}` 的映射，晚于它的申报变成 `NOT_YET_VISIBLE`。

> **Silver 写表时用的是 `as_of=None`，也就是 Bronze 里有的全部申报。** 这不是信号要的口径。spec 3.2 的"基金在买"只能看事件日（季度末 + 45 天，遇周末顺延）当时已经公开的申报，而事件日要用交易日历算，Silver 这层没有。所以 **CLO-54（Gold）必须自己带事件日再调一次 `resolve_amendments`**，不能直接拿 Silver 的 `is_effective` 当信号口径，否则迟交的更正版会漏进来、变成偷看未来。

**给 fact 表的 `is_amendment`**：两列，别混。

| 列 | 粒度 | 什么时候 TRUE |
|---|---|---|
| `holding_is_amendment` | 一个（机构, 季度）一个值 | base 本身是 RESTATEMENT，**或者**这个季度有任何 `ADDITIVE` 合进来 |
| `row_is_amendment` | 一行一个值 | 这一行所属的申报是 `ADDITIVE`，**或者** base 本身是 RESTATEMENT |

**和仓库对得上的是 `row_is_amendment`，不是 `holding_is_amendment`。** `snowflake/05_mart.sql:300-327` 的 `BOOLOR_AGG` 按（机构, CUSIP, 季度）聚合，而且只看 SH、不带 put/call 的行；`used` CTE 里 base 的行取 `base_is_restatement`、`ADDITIVE` 的行取 TRUE——正好是 `row_is_amendment`。

举个例子（11/21 Tianrun 在 PR #51 上提的）：原件 A 报了 Y，后来交的 `NEW HOLDINGS` B 报了 X。仓库里（F, Y）= FALSE、（F, X）= TRUE；Silver 的 `holding_is_amendment` 在 Y 和 X 的行上都是 TRUE，因为它回答的是"这个季度被改过没有"，是另一个问题。要逐行对账（CLO-67）用：

```sql
SELECT fund_cik, cusip, quarter, BOOLOR_AGG(row_is_amendment) AS is_amendment
FROM <catalog>.silver.thirteenf_holding
WHERE is_effective AND is_stock_holding
GROUP BY fund_cik, cusip, quarter
```

> **这段 SQL 照搬会多出一批不是错误的 DIFF**（11/27 Tianrun 在 PR #51 上提的）。两边的**规则**一样，但看到的**申报范围**不一样：写进 Silver 这张表时用的是 `as_of=None`（Bronze 里有的全部申报，见本节上面那段），而仓库的 `sub` 只取申报日 ≤ 事件日的申报（`snowflake/05_mart.sql:289`）。
>
> 所以只要有在事件日之后才交的 `RESTATEMENT` 或 `NEW HOLDINGS`，两边挑的 base、合进来的申报就不同，`is_effective` 和 `row_is_amendment` 都会跟着不同——**这两边都是对的**，只是回答的不是同一个问题。
>
> 要逐行对账，先按事件日重新解析一次，再比，像 Gold 那样（`spark/03_gold_13f.py:223-226`）：
>
> ```python
> resolutions = silver.resolve_amendments(filings, as_of=gold.event_dates(quarters))
> ```
>
> 不想重新解析的话，就只比那些"最晚一份申报也在事件日之前"的（机构, 季度），其余的单独列出来，别当成错误。

**测试**：`test_a_restatement_replaces_the_original`、`test_new_holdings_filed_before_the_restatement_is_not_added_again`、`test_same_day_filings_are_ordered_by_accession_number`、`test_only_new_holdings_and_nothing_else_makes_the_earliest_one_the_base`、`test_a_lone_orphan_new_holdings_is_counted_once_not_twice`、`test_an_amendment_with_a_blank_or_unknown_type_is_neither_base_nor_addition`、`test_as_of_hides_filings_that_were_not_public_yet` 等。

## 3. CUSIP：9 位大写

`cusip` 列按顺序做三步：

1. `TRIM` + `UPPER`；
2. **去掉值内部的空白**（CUSIP 里不会有空格，`037833 100` 和 `037833100` 是同一只证券，留着空格会把一个持仓劈成两个 join key）；
3. 八位纯数字、且补一个前导 0 之后校验位算得对时，**把 0 补回去**（Excel 会把 `037833100` 存成 `37833100`）。校验位算错就不补。

别的脏值一律原样留着，不改写成另一只证券，只通过两个布尔列暴露出来：`cusip_format_ok`（9 位 `[0-9A-Z]`）、`cusip_check_digit_ok`（模 10 校验位，和 `ingestion/id_map/sources.py` 的 `cusip_check_digit_ok` 是同一套算法，CLO-49；测试里逐值比对过两边一致）。补过 0 的行 `cusip_fixed_leading_zero = true`。

**和 Snowflake 的已知差异**：`snowflake/02_staging.sql` 只做 `UPPER(TRIM())`。所以 Silver 多了第 2、3 步，被 Excel 吃掉首位 0 的极少数行，Silver 能并到正确的 CUSIP 上、仓库那边是另一个值（CLO-76 的 EDA 也多了这一步）。为了能对账，Silver 同时存 `cusip_as_filed`（只做 `UPPER(TRIM())`，就是仓库那个值）。按机构数对账不受影响，按（机构, CUSIP）逐行对要知道有这一步差异。

**依据**：EDA 第 4 节——股票持仓行里 CUSIP 为空 0.000%、9 位格式正确 99.91%、校验位正确 99.82%。够干净，可以当连接键；坏的那些按 CLO-49 的规则排除掉就行。

**测试**：`test_cusip_is_upper_case_nine_characters`、`test_a_zero_excel_ate_is_put_back_only_when_the_check_digit_agrees`、`test_dirty_cusips_stay_visible_as_dirty`、`test_check_digit_agrees_with_the_id_map_implementation`。

## 4. 股数（SH）、债券本金（PRN）、put / call

`SSHPRNAMT` 这一列按 `SSHPRNAMTTYPE` 拆成两列，谁也不会被当成另一个用：

| 列 | 什么时候有值 |
|---|---|
| `shares` | `amount_type = 'SH'` |
| `principal_usd` | `amount_type = 'PRN'`（债券面额本金，按申报原值，**不做单位换算**——千美元改美元那条只作用于 `VALUE`） |
| `amount_as_filed` | 一直有值，就是 `SSHPRNAMT` 转成数字 |

`put_call` 是 `PUTCALL` 转大写（`PUT` / `CALL`），空字符串转成 NULL——Bronze 里是 `''`，仓库里是 `NULL`，`05_mart.sql` 用 `PUTCALL IS NULL` 筛股票持仓，这一步是让两边等价的关键。`is_option = put_call IS NOT NULL`。

**股票持仓的定义**（spec 3.2）：`is_stock_holding = (amount_type = 'SH' AND put_call IS NULL)`。**正着筛 SH**，不写成"不是 PRN 也不是期权"：CLO-76 实测这两种写法在现有数据上结果完全相同（既不是 SH 也不是 PRN 的行有 0 行），但将来 SEC 多一种 `SSHPRNAMTTYPE` 时，只有正着筛的那种不会和仓库悄悄分叉。同理，`amount_type` 里出现第三种值时原样保留，不折进 SH 或 PRN。

**依据**：EDA 第 1 节——全部 123,632,277 行里期权占 5.4%、PRN 占 0.83%、两者都不是也不是 SH 的占 0.000%，股票持仓行占 93.8%。

**测试**：`test_shares_and_principal_are_split_by_amount_type`、`test_a_stock_holding_is_sh_without_a_put_or_a_call`、`test_amount_type_and_put_call_are_upper_cased_and_blanks_become_none`。

## 5. 列清单

`thirteenf_filing`（grain：一份申报，主键 `accession_number`）：

`accession_number` · `fund_cik`（补零 10 位）· `filing_date` · `period_of_report` · `quarter`（`2025Q3`）· `submission_type` · `report_type` · `is_holdings_report` · `is_amendment` · `amendment_type` · `amendment_no` · `is_restatement` · `is_new_holdings` · `filing_manager_name` · `value_multiplier`（1 或 1000）· `value_unit_as_filed` · `resolved_role` · `is_effective` · `base_accession` · `base_filing_date` · `base_is_restatement` · `is_orphan_base` · `holding_is_amendment` · `row_is_amendment` · `_source_period`

`thirteenf_holding`（grain：一行 INFOTABLE 原始行；**不是**一只证券一行，同一份申报同一只 CUSIP 可以有多行，不同投资经理 / 不同投资权限）：

`accession_number` · `fund_cik` · `quarter` · `period_of_report` · `filing_date` · `cusip` · `cusip_as_filed` · `cusip_fixed_leading_zero` · `cusip_format_ok` · `cusip_check_digit_ok` · `name_of_issuer` · `title_of_class` · `figi` · `value_usd` · `value_as_filed` · `value_unit_as_filed` · `amount_as_filed` · `amount_type` · `shares` · `principal_usd` · `put_call` · `is_option` · `is_stock_holding` · `investment_discretion` · `other_manager` · `voting_auth_sole` · `voting_auth_shared` · `voting_auth_none` · `resolved_role` · `is_effective` · `base_accession` · `holding_is_amendment` · `row_is_amendment` · `_source_period`

## 6. 下游（CLO-54 Gold）怎么用

```sql
-- 一个季度的股票持仓，按 spec 3.2 的口径
SELECT fund_cik, cusip, SUM(shares) AS shares, SUM(value_usd) AS value_usd
FROM <catalog>.silver.thirteenf_holding
WHERE quarter = '2025Q3' AND is_effective AND is_stock_holding AND cusip_format_ok
GROUP BY fund_cik, cusip
```

三件必须记住的事：

1. **`is_effective` 不是信号口径。** Silver 用的是 `as_of=None`。做"基金在买"的时候要自己算事件日（季度末 + 45 天、遇周末或假日顺延，spec 第 4 节），把 `silver.thirteenf_filing` 读进来、调 `resolve_amendments(filings, as_of={季度: 事件日})` 重算一遍，再按重算的结果筛 `thirteenf_holding`。
2. **持有机构数按 `fund_cik` 去重**，不是数行数：同一只 CUSIP 下一家机构可以有多行。
3. **按 `PERIODOFREPORT`（也就是 `quarter`）分季度**，不是按 `_source_period`。`_source_period` 是文件的申报窗口，一个季度跨好几个文件。
4. **`resolve_amendments` 传 `{季度: 事件日}` 时，映射里必须有每一个要解析的季度。** 缺了会直接报 `KeyError`，不会当成"这个季度没有截止日"。Gold 回头读上一季的时候最容易漏（11/21 Tianrun 在 PR #51 上提的）。

## 7. 已知限制

- **在 Databricks 上全量跑过一次（12/5），之后没有重跑**：Xinran 在她自己的 Free Edition workspace 里跑完 Bronze → Silver（Bronze 1,200 秒、Silver 210 秒；Bronze INFOTABLE 124,012,468 行，216 个（期, 表）对 manifest 0 DIFF，见 [`docs/results/pipeline_runs.md`](results/pipeline_runs.md) 第 5 步）。12/6 的正式版 Gold（RUN_ID `20261206T191043Z`）读的就是这份 Silver，只重跑了 03 + 04（第 6、7 步）。所以 Spark 的读、两次 broadcast join 和 Delta 写都真跑过了；规则本身由 pytest 覆盖每一条。另有一个间接核对：Gold 从这份 Silver 数出来的持有数，和 Snowflake 从 STAGING → MART（`FACT_FUND_HOLDING`）数出来的逐个（季度, CUSIP）都一样，585,197 / 585,197 MATCH（[`docs/results/reconciliation.md`](results/reconciliation.md) 第 5 节）。
- **部分重建（填了 `periods`）省的是写，不是读。** 它点名的季度照样从整个 Bronze 重建——更正版规则必须看全一个季度，而且整季替换要求写进去的是全部行（见第 0 节）。所以它比整表重建快不了太多。
- **`cache()` 在 serverless 上不一定有。** 按 Databricks 的 serverless limitations 文档，要环境版本 5 以上、而且开了 DataFrame caching 的 Public Preview；Free Edition 只有 serverless。notebook 走 `silver.cache_if_supported()`，没有就退回不缓存、打一行提示，不会因此跑挂。真跑过一次之后把结论记在 CLO-53 下。
- `value_usd` 按申报日换了单位，但个别申报换算后仍差 1000 倍（CLO-118，见 `docs/data_sources.md` 第 2 节的已知问题），所以既不保证单位每份都对，也不保证金额合理。EDA 第 5 节那种"1 份债券、金额填了整笔面额"的异常值照样留着（`is_stock_holding = false`，因为它们是 PRN），spec 5.4 要求的"隐含价格和收盘价差 50% 以上人工看"是 CLO-63 拿到股价之后的事。
