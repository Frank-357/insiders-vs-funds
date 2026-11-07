# 数据源

每个数据源写清楚：从哪来、多大、怎么拿到、有什么坑。大小是 10/26 实测的（见 proposal）。新发现先写进对应 spike issue 的评论，再把结论更新到这里。

| 数据 | 来源 | 大小 | 更新 |
|---|---|---|---|
| Form 3/4/5（高管交易），2006 年至今 | [SEC Insider Transactions Data Sets](https://www.sec.gov/data-research/sec-markets-data/insider-transactions-data-sets) + 实时 EDGAR | 压缩 0.93 GB，解压 5.67 GB | 每个工作日新增 Form 4 的中位数是 464 份（2026Q3）；69% 在交易后 2 天内申报 |
| 13F（基金持仓），2013 年至今 | [SEC Form 13F Data Sets](https://www.sec.gov/data-research/sec-markets-data/form-13f-data-sets) | 压缩 3.05 GB，解压 12.62 GB（估计约 1.2 亿行） | 每季度；季度结束后 45 天内申报 |
| Financial Statement & Notes（FSN） | SEC Financial Statement and Notes Data Sets | 解压 178.61 GB | 见 SEC 页面；P0-1（CLO-20）定为核心范围 |
| companyfacts（XBRL） | [SEC EDGAR APIs](https://www.sec.gov/edgar/sec-api-documentation) | 压缩 1.41 GB，解压 19.33 GB | 每晚重建；用来抽查 FSN（P0-2，CLO-21） |
| 每日股价 | Snowflake Marketplace：Snowflake Public Data (Free) | 直接共享到 Snowflake | 每日；覆盖范围见 CLO-63 |
| CUSIP → ticker | OpenFIGI API | 按需查询 | 用法和覆盖率见 CLO-48 |

## 访问规则

- SEC fair access：每个请求的 `User-Agent` 要带名字和邮箱（用环境变量 `SEC_USER_AGENT`）；每秒最多 10 个请求，超了会被临时封 IP。
- 全部是公开数据。股价是 Marketplace 的免费 listing，只在 Snowflake 里用。

## 已知的坑

- 三个 SEC 数据源标识股票的方式不一样：Form 4 和财报用 CIK，13F 用 CUSIP，股价用 ticker，要靠 ID 对照表连起来（P5，见 CLO-48）。
- 公司会回头修改财报数字，回测只能用当时已经公开的值（point-in-time，见 CLO-21）。
- 大部分高管卖出是例行的（10b5-1 预设计划、交税扣股、赠送），信号要排除（规则见 CLO-24）。Form 4 上的 10b5-1 勾选框 2023 年 4 月才有。
- 13F 在季度结束后 45 天内才交，不能当成季度末就知道（事件日期规则见 CLO-24）。
