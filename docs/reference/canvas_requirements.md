# ADSP 31011 期末项目：Canvas 原文

- 来源：Canvas 上的两个作业页面，Final Project Check-in 和 Final Project Submission（含完整 rubric）
- 存档：2026-11-07，Frank 从 Canvas 复制粘贴
- 下面两段是原文，一字未改，包括页面上的 "In Progress"、"NEXT UP" 这些界面文字。中文整理版在 Linear project 描述的"评分标准"一节。

## 1. Final Project Check-in

```text
Final Project Check-in
Due: Tue Nov 17, 2026 11:59pm
10 Points Possible
In Progress
NEXT UP: Submit Assignment
Unlimited Attempts Allowed
In Week 8, the week before Thanksgiving, you show your work in progress. The check-in has two purposes: to make sure your data model is proper and sufficient for the problem you are solving, and to see what everyone else is building. It is 10 of the project's 220 points.
One person from each team gives a short walkthrough of where the team is, in class on Wednesday, November 18. One upload per team.
Cover four things

* Your data model — the tables or collections, their grain and keys, and how they answer your problem.
* What you have built so far — the pipeline as it stands and the tools it uses.
* What the data has shown you — early EDA and one or two first results.
* What is not working yet, what is left before December 11, and your plan for it.

Graded on: a data model that is proper and sufficient for your problem, and real progress you can show — not slides about plans.
Upload your current slides (PDF or PPTX) by Tuesday, November 17, 11:59 PM CT — the night before class — and come to class on Wednesday, November 18 ready to show them.
Timeline

* Proposal and data sources (10 points) — due Wednesday, October 28, 11:59 PM CT (the night of your Week 5 class)
* Week 8 check-in (10 points) — upload your slides by Tuesday, November 17, 11:59 PM CT (the night before class), and present in class Wednesday, November 18
* Final submission (200 points) — due Friday, December 11, 11:59 PM CT (the last Friday of the quarter)
```

## 2. Final Project Submission

```text
Final Project Submission
Due: Fri Dec 11, 2026 11:59pm
200 Points Possible
Attempt 1
In Progress
NEXT UP: Submit Assignment

Unlimited Attempts Allowed
The final submission is due Friday, December 11, 11:59 PM CT, and has three parts:

A link to your GitHub repository — your code, with a README that states the problem, shows the architecture, and explains how to run the pipeline. Paste the link in the submission comment or the text box.
A zip of all your materials — code, SQL, notebooks, slides and any app. You do not need to include the data; say in the README where it comes from.
Your recorded presentation, as an MP4 file or a Zoom recording — about 15 minutes, and every team member speaks. The time is approximate: enough to go over your slide deck and show your demos.
One submission per team — it counts for everyone in your Canvas group.

The recording is your showcase: walk us through your slides, highlight what you built, run your demos, and finish on your conclusions and findings.

No keys, passwords, tokens or connection strings in the repo, the zip, the slides or the recording.

Grading rubric (200 points)
Criterion	Points	Full marks look like
1. Business problem	20 (10%)	A specific, sound problem with a named audience; clear why it matters and what a good answer changes
2. Data sources and their challenges	20 (10%)	Every source named with size or rate and how it was obtained; meets the big-data rule; the hard parts named and handled
3. EDA	40 (20%)	Shape, distributions, missing values and outliers profiled; findings that shaped the design; clear visuals
4. Queries and technical work	40 (20%)	Complex, correct queries; results checked against the source; performance considered
5. Architecture and pipeline	40 (20%)	A working end-to-end pipeline using three or more class tools, each with a clear job; an architecture diagram; runs from the repo
6. Findings and presentation	40 (20%)	Conclusions that answer the problem, shown visually; a demo (MCP, app, live pipeline); a recording that covers the deck and the demos
Each criterion is scored Excellent (90–100%), Proficient (75–89%), Developing (50–74%) or Insufficient (under 50%). The full rubric is attached to this assignment.

What every final project must have
A compelling business problem — who has it, why it matters, and what a good answer changes.
Identified data sources — where the data comes from, how you get it, your right to use it, and what makes it hard.
Big data — bigger than one computer (it will not fit in a laptop's memory or disk), or real time / streaming (for example Spark Structured Streaming).
Exploratory data analysis (EDA) — shape, distributions, missing values, outliers, and what surprised you.
Complex queries — joins across sources, aggregations, windows, search or pipeline stages, with the numbers checked.
An end-to-end pipeline using at least three tools from class — ingest, store, transform, query and serve, each tool with a clear job.
The findings are the payoff: show them visually (charts, a dashboard or an app), and consider an MCP server, a live demo or an application.

What this course looks for
Cloud-native from end to end — the pipeline runs in the cloud (Google Cloud and Snowflake), not on a laptop: land raw data in Cloud Storage, keep an operational store (Cloud SQL), and load a warehouse.
OLTP to OLAP — a normalized source and a dimensional model built from it: a fact table at a grain you can defend, dimensions (SCD2 where history matters), loads you can re-run.
Prove the numbers — row counts and totals that reconcile between source and warehouse.
Serve it — a Streamlit app or dashboard on the warehouse, and Claude over an MCP server to explore it.
Teamwork — split the pipeline by stage so every member owns a part and presents it.
Example projects
Last year's model: Surviving Chicago (GitHub · LinkedIn post). Adi Singh, Junny Choi, Mike Peng and Wendy Xing ranked Chicago's 77 community areas with a "Survival Index" built from crime, weather, demographics and business licenses: MySQL → a Snowflake star schema → Claude through a Snowflake MCP server → a Streamlit dashboard and a Leaflet map.

Copy its shape — a clear question, a star schema, Claude over MCP, visual findings and a live demo. But it would not pass this year's big-data rule: it used about 195,000 crimes from 2025 and 49,000 business licenses. To pass, it would use the full Crimes — 2001 to Present history and add a live feed such as CTA train arrivals. In 31011 that means a bigger warehouse load, SCD2 history and a reconciled star.

Surviving Chicago at full scale — 25 years of Chicago crimes, NOAA daily weather and the live CTA Train Tracker feed.
Divvy rebalancing — Divvy trip history (monthly files) plus the real-time GBFS station feed: which stations run empty, when, and in what weather.
NYC taxi and rideshare demand — NYC TLC trip records: monthly Parquet files since 2015, far too big for a laptop.
Financial-statement screener — SEC EDGAR APIs: every public filer's XBRL facts, rebuilt nightly, no key needed.
These are starting points — your own question on data you care about is better, as long as it passes the big-data rule.

Timeline
Proposal and data sources (10 points) — due Wednesday, October 28, 11:59 PM CT (the night of your Week 5 class)
Week 8 check-in (10 points) — upload your slides by Tuesday, November 17, 11:59 PM CT (the night before class), and present in class Wednesday, November 18
Final submission (200 points) — due Friday, December 11, 11:59 PM CT (the last Friday of the quarter)
Free tiers: build on free tiers and trial credits, and shut down what you no longer need. DO NOT UPGRADE YOUR ACCOUNT TO A BILLING ACCOUNT.

AI tools: Claude and other AI tools are welcome on every part. You are responsible for every line, query and number you submit.

Tools that count toward the three: Google Cloud (Cloud Storage, Cloud SQL, Cloud Run), Docker, Snowflake, Streamlit, Claude with an MCP server.

Final Project Rubric (200 points)
Criteria	Ratings	Points
1. Business problem
view longer description

Excellent
Full marks: A specific, sound problem with a named audience; clear why it matters and what a good answer changes
20 to >17 pts

Proficient
17 to >14 pts

Developing
14 to >9 pts

Insufficient
9 to >0 pts
/20 pts
2. Data sources and their challenges
view longer description

Excellent
Full marks: Every source named with size or rate and how it was obtained; meets the big-data rule (bigger than one computer, or streaming); challenges named and handled
20 to >17 pts

Proficient
17 to >14 pts

Developing
14 to >9 pts

Insufficient
9 to >0 pts
/20 pts
3. EDA
view longer description

Excellent
Full marks: Shape, distributions, missing values and outliers profiled; findings that shaped the design; clear visuals
40 to >35 pts

Proficient
35 to >29 pts

Developing
29 to >19 pts

Insufficient
19 to >0 pts
/40 pts
4. Queries and technical work
view longer description

Excellent
Full marks: Complex, correct queries (multi-source joins, windows, aggregations, search or pipeline stages); results checked against the source; performance considered
40 to >35 pts

Proficient
35 to >29 pts

Developing
29 to >19 pts

Insufficient
19 to >0 pts
/40 pts
5. Architecture and pipeline
view longer description

Excellent
Full marks: A working end-to-end pipeline using three or more class tools, each with a clear job; an architecture diagram; choices justified; runs from the repo
40 to >35 pts

Proficient
35 to >29 pts

Developing
29 to >19 pts

Insufficient
19 to >0 pts
/40 pts
6. Findings and presentation
view longer description

Excellent
Full marks: Conclusions that answer the problem, shown visually (charts, dashboard, app); a demo (MCP, app, live pipeline); a recording that covers the deck and the demos
40 to >35 pts

Proficient
35 to >29 pts

Developing
29 to >19 pts

Insufficient
19 to >0 pts
/40 pts
```
