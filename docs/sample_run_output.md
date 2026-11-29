# Sample execution — full transcript (with the pgAdmin setup)

Real output from a Linux test machine. Everything below was produced by the commands in sections 1
and 2 against a **local PostgreSQL 16.2** server, using the five `DB_*` values from `.env` and the
bundled **synthetic** fixture. It demonstrates the pipeline; it is **not** a report on real cricket
data.

> `Host` shows a Unix socket path because this transcript was produced on Linux. On a normal
> Windows or macOS install of PostgreSQL it is `localhost` (or a socket such as `/tmp` on
> Postgres.app) — you type whatever pgAdmin shows for your own server.

---

## 1. `python scripts/setup_database.py`

```
======================================================================
 1. Connection
======================================================================
  Server is reachable (PostgreSQL 16.2) but the database 'cricket_analytics' does not exist.
    -> Run 'python scripts/setup_database.py' to create it and apply the schema.

======================================================================
 2. Create database
======================================================================
  Created database 'cricket_analytics'.

======================================================================
 1. Connection
======================================================================
  Connected to 'cricket_analytics' as 'postgres' (PostgreSQL 16.2).
  Host            : /tmp/pgdata_final
  Port            : 5432
  Maintenance DB  : postgres
  Database        : cricket_analytics
  Username        : postgres
  Password        : po******  (see .env: DB_PASSWORD)
  Driver config   : {'host': '/tmp/pgdata_final', 'port': 5432, 'dbname': 'cricket_analytics', 'user': 'postgres', 'password': 'po******'}

======================================================================
 3. Apply schema (sql/schema.sql)
======================================================================
2026-11-29 09:42:00 | INFO     | cricket_etl            | Creating schema from schema.sql (31 statements)
  31 statements executed (CREATE TABLE IF NOT EXISTS - safe to re-run).
  Tables now in the database:
    teams                  0 rows
    players                0 rows
    matches                0 rows
    match_innings          0 rows
    batting_performance    0 rows
    bowling_performance    0 rows
    pipeline_runs          0 rows
    load_audit             0 rows

======================================================================
 4. pgAdmin
======================================================================
  Server file : /scratch/work/Cricket-Analytics-ETL/servers.json
  In pgAdmin : File > Import Servers > choose that file > enter the password once.
  Or register manually with the values printed in step 1.

======================================================================
 Next steps
======================================================================
  python -m src.pipeline --source sample --run-queries   # load demo data + run the 12 queries
  python -m src.pipeline                                # live API -> PostgreSQL
  In pgAdmin: Databases > cricket_analytics > Schemas > public > Tables
  Then open sql/business_queries.sql in the Query Tool (F5 to run).
======================================================================

==============================================================================
```

---

## 2. `python -m src.pipeline --source sample --run-queries`

```
PIPELINE SUCCESS  (run 20261129_094204, 4.07s)
======================================================================
  extract        SUCCESS    0.01s  
  save_raw       SUCCESS    0.04s  
  transform      SUCCESS    0.12s  
  validate       SUCCESS    0.09s  
  save_processed SUCCESS    0.02s  
  load           SUCCESS    1.11s  
  queries        SUCCESS    0.16s  
  visualize      SUCCESS    2.51s  

  Extracted : 25 matches, 24 scorecards, 0 API calls
  Quality   : 704 records, 3 invalid, 3 suspicious, 1 duplicates removed
  Loaded    : 673 rows into PostgreSQL
  Charts    : top_batsmen.png, top_bowlers.png, venue_analysis.png
  Quality report : /scratch/work/Cricket-Analytics-ETL/data/processed/quality_report.json
======================================================================
```

Rows upserted:

```
{
  "teams": 4,
  "players": 44,
  "matches": 23,
  "match_innings": 45,
  "batting_performance": 310,
  "bowling_performance": 247
}
```

---

## 3. Data quality report (head)

```
==============================================================================
                             DATA QUALITY REPORT                              
==============================================================================
Generated : 2026-11-29T09:42:13
Source    : sample

SUMMARY
------------------------------------------------------------------------------
  tables_checked        : 6
  total_records         : 704
  valid_records         : 701
  invalid_records       : 3
  suspicious_records    : 3
  duplicates_removed    : 1
  checks_run            : 58
  checks_failed         : 10
  errors                : 6
  warnings              : 4

RECORDS BY TABLE
------------------------------------------------------------------------------
  table        total   valid  invalid  suspicious   dupes
  matches         24      23        1           0       1
  innings         47      47        0           0       0
  batting        327     325        2           3       0
  bowling        258     258        0           0       0
  players         44      44        0           0       0
  teams            4       4        0           0       0

MISSING VALUES BY COLUMN (only columns with gaps)
------------------------------------------------------------------------------
  [matches]
    match_date                      1 rows  (4.2%)
    winner_name                     3 rows  (12.5%)
    margin_runs                    11 rows  (45.8%)
    margin_wickets                 16 rows  (66.7%)
    margin_type                     3 rows  (12.5%)
  [innings]
    bowling_team_address            1 rows  (2.1%)
    bowling_team_name               1 rows  (2.1%)
    chase_target                   47 rows  (100.0%)
  [batting]
    balls_faced                     1 rows  (0.3%)
    strike_rate                     2 rows  (0.6%)
    boundary_pct                    3 rows  (0.9%)
  [bowling]
    bowling_strike_rate            91 rows  (35.3%)
    bowling_average                91 rows  (35.3%)

CHECKS
------------------------------------------------------------------------------
  [PASS] error   matches       match_id present                           0 rows
  [FAIL] error   matches       match_date present                         1 rows
           -> Date is the primary axis of every season and venue analysis.
           -> examples: sample-2026-03-13-australia-v-india
           -> action: row dropped
  [PASS] error   matches       match_date after 1877                      0 rows
  [PASS] warning matches       match_date not in the future               0 rows
  [PASS] error   matches       both teams present                         0 rows
  [PASS] error   matches       two distinct teams                         0 rows
  [PASS] info    matches       venue present                              0 rows
  [PASS] warning matches       winner present for completed matches       0 rows
  [PASS] error   matches       duplicate match_id                         0 rows
  [PASS] error   innings       innings_number valid                       0 rows
  [PASS] error   innings       batting team present                       0 rows
  [PASS] error   innings       total_runs present                         0 rows
  [PASS] error   innings       total_runs not negative                    0 rows
  [PASS] error   innings       total_wickets within 0-10                  0 rows
```

---

## 4. Business query output (excerpt)

```
BUSINESS QUERY RESULTS
==============================================================================

QUERY 1: Top 10 batsmen by total runs
------------------------------------------------------------------------------
  player_name | innings | matches | total_runs | balls_faced | overall_strike_rate
  D Liyanage | 12 | 12 | 298 | 286 | 104.20
  A Rao | 11 | 11 | 261 | 205 | 127.32
  O Chadwick | 12 | 12 | 257 | 213 | 120.66
  K Bandara | 12 | 12 | 246 | 244 | 100.82
  N Jayasooriya | 11 | 11 | 244 | 208 | 117.31
  C Whitlock | 10 | 10 | 242 | 208 | 116.35
  D Mercer | 10 | 10 | 241 | 214 | 112.62
  B Hale | 10 | 10 | 228 | 186 | 122.58
  R Denholm | 12 | 12 | 224 | 197 | 113.71
  E Farrow | 10 | 10 | 222 | 188 | 118.09

QUERY 2: Top wicket-taking bowlers
------------------------------------------------------------------------------
  player_name | innings | balls_bowled | wickets | runs_conceded | economy | bowling_average
  L Paxton | 11 | 246 | 18 | 258 | 6.29 | 14.33
  J Corrigan | 11 | 240 | 18 | 258 | 6.45 | 14.33
  W Ingram | 12 | 246 | 17 | 291 | 7.10 | 17.12
  A Kumarasinghe | 11 | 228 | 16 | 251 | 6.61 | 15.69
  D Sengupta | 11 | 204 | 15 | 236 | 6.94 | 15.73
  L Fernando | 11 | 234 | 13 | 250 | 6.41 | 19.23
  N Tulloch | 11 | 228 | 13 | 252 | 6.63 | 19.38
  M Ridgeway | 11 | 246 | 12 | 270 | 6.59 | 22.50
```

… and the final query:

```
  A Kumarasinghe | 11 | 228 | 38.00 | 251 | 16 | 6.61
  N Tulloch | 11 | 228 | 38.00 | 252 | 13 | 6.63
  G Halstead | 6 | 96 | 16.00 | 107 | 5 | 6.69
  S Wickrama | 5 | 108 | 18.00 | 124 | 6 | 6.89
  F Latham | 12 | 252 | 42.00 | 290 | 4 | 6.90
  D Sengupta | 11 | 204 | 34.00 | 236 | 15 | 6.94

QUERY 11: Toss decision analysis
------------------------------------------------------------------------------
  toss_decision | matches | toss_winner_won | win_pct_after_winning_toss
  bat | 12 | 7 | 63.64
  field | 11 | 3 | 33.33

QUERY 12: Batting first vs chasing
------------------------------------------------------------------------------
  role | matches | wins | win_pct
  batting first | 20 | 13 | 65.00
  chasing | 20 | 7 | 35.00
```

---

## 5. Idempotency check

The same pipeline was run again (`--skip-extract --no-viz`) against the same database:

```
PIPELINE SUCCESS  (run 20261129_094213, 1.35s)
======================================================================
  extract        SKIPPED    0.00s  
  transform      SUCCESS    0.14s  
  validate       SUCCESS    0.11s  
  save_processed SUCCESS    0.03s  
  load           SUCCESS    1.05s  
  queries        SKIPPED    0.00s  
  visualize      SKIPPED    0.00s  

  Extracted : 25 matches, 24 scorecards, 0 API calls
  Quality   : 704 records, 3 invalid, 3 suspicious, 1 duplicates removed
  Loaded    : 673 rows into PostgreSQL
  Quality report : /scratch/work/Cricket-Analytics-ETL/data/processed/quality_report.json
======================================================================
```

The loader reports the row count it saw in the warehouse **after** committing:

```
Rows now in database: {'teams': 4, 'players': 44, 'matches': 23, 'match_innings': 45, 'batting_performance': 310, 'bowling_performance': 247}
Rows now in database: {'teams': 4, 'players': 44, 'matches': 23, 'match_innings': 45, 'batting_performance': 310, 'bowling_performance': 247}
```

Identical counts both times (673 rows) — `INSERT … ON CONFLICT DO UPDATE`
updated the existing rows instead of appending, so "matches played" and every aggregate stay correct
on a rerun.

---

## 6. Where these artefacts live

| Artefact | Path |
| --- | --- |
| Preserved raw payload | `data/raw/raw_cricket_data.json` |
| Per-endpoint API cache | `data/raw/api_cache/` |
| Clean CSVs | `data/processed/*.csv` |
| Quality report (JSON / text) | `data/processed/quality_report.json` · `logs/quality_report.txt` |
| Query results | `logs/business_query_results.txt` |
| Run summaries (JSON) | `logs/pipeline_summary_<run>.json` |
| Setup log | `logs/setup_database.log` |
| pgAdmin server file | `servers.json` |
| Charts | `visualizations/*.png` |
