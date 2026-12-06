# EDA 索引

我们对每个进信号的数据源都做了 EDA（课程评分项 3：shape、distributions、missing values、outliers、findings that shaped the design，还有 what surprised you）。每份 EDA 都有一节"口径"写清每个数字数的是什么，有图，最后一节写"发现 → 改了什么设计"。数据源本身（大小、怎么拿到、使用权）见 [`docs/data_sources.md`](../data_sources.md)。

## 每份 EDA 一句话

| 数据 | 一句话结论 | 文档 | 图 | 负责人 / issue |
|---|---|---|---|---|
| **Form 4**（高管交易，2006Q1–2026Q3，83 个季度） | 公开市场卖出（S）占 Table I 行数的 36.8%；按工作日算 92.2% 在法定 2 个工作日内申报，所以信号日期一律用申报日；只有 S 和 P 有可用的价格（A 有 63.5% 价格是 0）。 | [`form4/form4_eda.md`](form4/form4_eda.md) | 4 张：[每年份数](form4/1_filings_per_year.png)、[交易代码](form4/2_transaction_codes.png)、[申报延迟](form4/3_filing_delay.png)、[10b5-1 勾选](form4/4_10b5-1_share.png) | Jonathan · CLO-75 |
| **13F**（基金持仓，2013Q2–2026Q2，53 个季度） | 408,326 份申报、123,632,277 行，只有 93.8% 是股票持仓；`VALUE` 的单位 2023-01-03 换过、按申报日切；一个 CUSIP 的持有机构数中位只有 4 家，至少 10 家的只占 42.2%（2026Q2）。数字含 0 股行。 | [`13f/thirteenf_eda.md`](13f/thirteenf_eda.md) | 4 张：[机构数和行数](13f/1_funds_and_holdings.png)、[单位断点](13f/2_value_unit_break.png)、[持有机构数分布](13f/3_holders_per_cusip.png)、[CUSIP 覆盖率](13f/4_cusip_coverage.png) | Xinran · CLO-76 |
| **每日股价**（Snowflake Marketplace，2018-05-01 起） | "我们的公司 × 季度"里入场日有收盘价的占 76.5%；缺口 92.5% 在 5 个交易日以内，所以出场往前找 5 天；有过价格的 7,618 家公司里 42.3% 现在已经没价，主结果必须保留截断的事件。 | [`price/price_eda.md`](price/price_eda.md) | 4 张：[入场日覆盖](price/1_entry_coverage.png)、[缺口长短](price/2_gap_lengths.png)、[截断占比](price/3_truncated_share.png)、[序列结束](price/4_series_end.png) | Tianrun · CLO-78 |
| **id_map**（CUSIP ↔ CIK ↔ ticker，2017Q4–2025Q3，32 个季度） | 至少 10 家持有的股票 CUSIP 里，能对上 CIK 的按年在 92.9%–97.9% 之间，对上 CIK + ticker 的在 81.0%–94.6%。 | [`../id_map_coverage.md`](../id_map_coverage.md) | 无（两张表） | Jonathan · CLO-50 |
| **Form 4 实时 feed** | 12/1 在 Cloud Run 上跑了 65 次，221 份 live 申报，SEC 受理 → Cloud SQL 中位 177.6 秒、p95 384.4 秒。 | [`../data_sources.md`](../data_sources.md) 第 1 节 | 无 | Tianrun · CLO-47 |
| **FSN**（财报） | **还没有 EDA。** 80 个文件已落 GCS，没有进 pipeline；按 12/5 的决定由 Jonathan 做精简版画像（CLO-77，12/8 截止）。 | [`../data_sources.md`](../data_sources.md) 第 3 节 | — | CLO-77 |

## 评分项各小点在哪里

"§" 后面是该文档的节号。

| | Form 4 | 13F | 股价 |
|---|---|---|---|
| shape | §1 每年份数、每个工作日 474 份 | §1 每季机构数和行数 | §1 范围、ticker 数、和 NYSE 日历比 |
| distributions | §2 交易代码、§3 申报延迟、§5 卖出金额 | §3 持有机构数和增长率 | §3 缺口长短、§4 截断占比 |
| missing values | §2 按交易代码的缺价格、缺 shares 表 | §4 CUSIP 空值、FIGI 只有 3.8% | §1 单只股票缺天、§2 入场日缺价按原因拆开 |
| outliers | §5 820 行单行超过 $2B 的 typo、top 10 大额 | §5 隐含价格最高的 10 行 | §3 超过 60 天的缺口 526 个 |
| findings that shaped the design | 最后一节，5 条 | 最后一节，7 条 | 最后一节"对设计的影响" |

## What surprised us

每条写：发现了什么、一个数、出处、改了什么。

1. **有的 13F 申报整份都是 0 股。** 一家券商（CIK 0000752798）从 2018Q3 起每季把 6,100–11,800 只证券列进 13F，股数和金额都填 0；它交不交，80 分位门槛就整体移动。check-in 的 2025Q3 门槛因此从 11.93% 被压到 9.89%，A 组（高管卖 × 基金买）多出 4 家（97 → 101）。全部 54 期里整份 0 股的申报有 4,078 份、1,110 家。
   - 出处：Linear CLO-119（Frank 12/4 评论）；[`data_sources.md`](../data_sources.md) 第 2 节。
   - 改了什么：`config/signals.yaml` v5 起，数持有机构只数 `shares > 0` 的行；`FACT_FUND_HOLDING` 照样保留 0 股行（[`docs/signal_spec.md`](../signal_spec.md) 第 60 行，PR #85）。
2. **13F 的 `VALUE` 单位，按申报日换算以后还是有错，而且两个方向都有。** 中位数在 2023-01-03 前后对上了（13F EDA §2 的图），但逐份看：2023 年以后交、仍按千美元填的约 9,278 份；2023 年以前已经按美元填、换算时又乘了 1000 的约 1,397 份，这批会占 2018Q2–2022Q3 各季 13F 金额合计的 86%–94%。
   - 出处：Linear CLO-118（Frank 12/4 评论）；[`data_sources.md`](../data_sources.md) 第 2 节。
   - 改了什么：定为已知数据问题，不修。信号只数持有机构、不用金额；`value_usd` 不当准确金额展示；按规模加权的稳健性检验用股数（CLO-73）。
3. **"2 天内申报"按日历日和按工作日差了 21 个百分点。** 同样是公开市场卖出（S）、全部年份：按日历日 ≤ 2 是 71.1%，按法定期限的算法（工作日 ≤ 2）是 92.2%。提案里写的 69% 是日历日的估计（按日历日 ≤ 2、2026Q3、全部交易代码实算是 67.1%）。差在周四交易、下周一申报：合规，但日历日是 4 天。
   - 出处：[`form4/form4_eda.md`](form4/form4_eda.md) §3；[`data_sources.md`](../data_sources.md) 第 1 节的口径表。
   - 改了什么：截止一律按工作日和申报日算；信号只数申报日 ≤ 事件日的 Form 4（spec D4）。
4. **13F 里最离谱的 10 个隐含价格，全部来自同一份申报。** 隐含价格最高的 10 行都来自 `0001654954-19-009312`，`SSHPRNAMT` 全是 1、CUSIP 尾号是字母：是把债券按"1 份"报、金额填了整笔面额。
   - 出处：[`13f/thirteenf_eda.md`](13f/thirteenf_eda.md) §5。
   - 改了什么：排查异常值按申报（accession）看，不按行看；持有机构数只数 `SSHPRNAMTTYPE = 'SH'`、非期权的行。
5. **有过股价的公司，四成多今天已经没价了。** 2018Q1–2025Q3 至少一个季度入场日有价的 7,618 家公司里，到 2026-09-01 有 3,222 家（42.3%）的价格已经停了。
   - 出处：[`price/price_eda.md`](price/price_eda.md) §4。
   - 改了什么：主结果保留截断的事件，每组报截断占比（spec 5.2）；只用现在还在交易的公司会有幸存者偏差。

## 怎么重跑

每份 EDA 都是同一个脚本先 `aggregate`（读原始数据，写小 CSV），再 `charts`（读 CSV，写 PNG 和 md）。md 是生成的，改文字要连脚本一起改。

- Form 4：`python -m ingestion.eda.form4_eda aggregate`、`charts`（读 bucket 里 `raw/form345/` 的季度 zip，约 0.9 GB）。
- 13F：`python -m ingestion.eda.thirteenf_eda fetch`、`aggregate`、`charts`（`fetch` 把 `raw/13f/` 的 zip 拷下来，2.8 GiB）。
- 股价：`python -m ingestion.eda.price_eda aggregate --connection <name>`、`charts`（只读 SQL，在 Snowflake 的 X-Small warehouse 上跑）。

EDA 读的是原始数据集，不读 MART，所以 Snowflake 重跑 05 / 06 以后不用重出图。
