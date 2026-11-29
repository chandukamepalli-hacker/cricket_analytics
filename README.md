# Cricket Match & Player Performance Analytics — ETL Pipeline

An end-to-end **Extract → Transform → Validate → Load → Analyse** pipeline that turns raw
cricket JSON from a documented REST API into a clean, normalised PostgreSQL warehouse and
answers twelve business questions in SQL.

Python 3.10+ · pandas · SQLAlchemy · PostgreSQL · pytest · Matplotlib

> **What has actually been run (no over-claiming)**
>
> * The full pipeline (extract → transform → validate → load → 12 SQL queries → 3 charts) has
>   been executed end-to-end against **PostgreSQL 16.2** using the bundled **synthetic** sample
>   fixture, twice in a row, to prove the load is idempotent (identical row counts on rerun).
> * The **144 unit tests pass** (`pytest`).
> * The pgAdmin connection flow was exercised for real: `scripts/setup_database.py` created a
>   database from scratch, applied the schema, wrote `servers.json`, and the pipeline then loaded
>   673 rows and ran all 12 queries against it using only the five `DB_*` values in `.env`.
> * The **live API was not called** while building this repository, because no API key was
>   available. The extraction module is written against the provider's published documentation
>   (endpoints, parameters and response fields are quoted from it in
>   [`docs/API_RESEARCH.md`](docs/API_RESEARCH.md)) and is fully covered by offline tests with a
>   scripted fake HTTP session. Get a free key, put it in `.env`, and the same code path runs
>   against the real API.
> * The sample fixture is **invented data** (see §7). No number from it is a real cricket result.

### Quick start (three commands)

```bash
cp .env.example .env                  # add CRICKET_API_KEY + your pgAdmin DB_PASSWORD
python scripts/setup_database.py      # creates the database, applies the schema, writes servers.json
python -m src.pipeline --run-queries  # extract -> transform -> validate -> load -> 12 SQL queries
```

Offline demo without an API key: `python -m src.pipeline --source sample --run-queries`.

---

## Contents

1. [Business problem](#1-business-problem)
2. [Project objectives](#2-project-objectives)
3. [ETL architecture](#3-etl-architecture)
4. [Technology stack](#4-technology-stack)
5. [API and data source](#5-api-and-data-source)
6. [Dataset scope](#6-dataset-scope)
7. [The bundled sample fixture](#7-the-bundled-sample-fixture)
8. [Project folder structure](#8-project-folder-structure)
9. [Installation](#9-installation)
10. [API key setup](#10-api-key-setup)
11. [PostgreSQL setup](#11-postgresql-setup)
12. [Environment setup](#12-environment-setup)
13. [Pipeline execution](#13-pipeline-execution)
14. [Transformation logic](#14-transformation-logic)
15. [Data quality checks](#15-data-quality-checks)
16. [Database schema](#16-database-schema)
17. [SQL business questions](#17-sql-business-questions)
18. [Visualisation outputs](#18-visualisation-outputs)
19. [Testing](#19-testing)
20. [Sample pipeline execution output](#20-sample-pipeline-execution-output)
21. [Limitations](#21-limitations)
22. [Future improvements](#22-future-improvements)
23. [Documentation index](#23-documentation-index)

---

## 1. Business problem

Raw cricket data arrives as semi-structured JSON: one match is a list row, another endpoint
holds the innings totals, a third holds each batter's and bowler's line. The same side is
written `sri-lanka`, `Srilanka` or `Sri Lanka`; a player's name carries a stray period in one
scorecard and not in the next; fours and sixes are simply absent when they are zero; overs are
strings like `4.5` that mean 4 overs **and 5 balls**, not 4.5 overs.

That data cannot be queried directly, and it cannot be trusted:

* **Aggregates break** — a duplicated match row doubles "matches played"; a duplicated
  performance row doubles a player's runs.
* **Names fragment** — three spellings of one side become three teams with a third of the wins each.
* **Metrics go wrong** — `runs / 4.5 * 6` silently overstates a bowler's economy.
* **Impossible values pass through** — negative runs, 12 wickets in an innings, boundary runs
  larger than the batter's total.

An analyst who wants to compare players, evaluate teams, or understand a venue needs a
**single, standardised, validated** source. This project builds the pipeline that produces it:
the raw payload is preserved, cleaned by documented rules, quality-checked with an explicit
report, and loaded into a relational schema designed for the questions being asked.

Why each dataset matters:

| Dataset | What it makes answerable |
| --- | --- |
| Matches (teams, date, venue, toss, result) | win %, season trends, venue and toss effects |
| Innings totals | scoring patterns, batting-first vs chasing, run rates |
| Batting lines | run-scorer rankings, strike rate, boundary share, consistency |
| Bowling lines | wicket rankings, economy, bowling average and strike rate |
| Players / teams dimensions | correct joins, one identity per person and per side |

---

## 2. Project objectives

1. Extract authentic cricket data from a documented REST API with retries, timeouts, rate-limit
   handling, a call budget, response caching and no secrets in code.
2. Preserve the raw payload untouched before any transformation.
3. Flatten the nested JSON into six analysis-ready tables.
4. Clean with **reasoned** operations only: duplicates, missing values, types, name
   standardisation, invalid records, outliers — each with a stated reason and a validation result.
5. Compute cricket-correct derived metrics from balls bowled, with zero-denominator safety.
6. Validate completeness, uniqueness, validity, consistency, referential integrity and
   cricket-specific rules, and produce a data-quality report with raw-versus-clean counts.
7. Load into a normalised PostgreSQL schema with primary keys, foreign keys, unique, NOT NULL,
   CHECK constraints and indexes — idempotently.
8. Answer at least ten business questions in SQL using SELECT/WHERE/JOIN/GROUP BY/HAVING/
   ORDER BY/aggregates/CASE/subqueries/CTEs/window functions/RANK/ROW_NUMBER/PARTITION BY.
9. Orchestrate everything behind one command with stage-level logging, clear failure reporting
   and a non-zero exit code when anything fails.
10. Test the transformation and validation logic without touching the network or a database.

---

## 3. ETL architecture

```
                  ┌──────────────────────────────────────────────────────────┐
                  │  Cricket Database API  (https://api.cricketdatabase.com)  │
                  │  GET /v1/matches                                          │
                  │  GET /v1/matches/{match}                                  │
                  │  GET /v1/matches/{match}/scorecard                        │
                  └───────────────────────────┬──────────────────────────────┘
                                              │  Bearer key from .env
                                              │  retries · backoff · throttle · call budget
                    ┌─────────────────────────▼───────────────────────────┐
   EXTRACT          │ src/extract.py                                       │
   (3 marks)        │  → data/raw/api_cache/*.json   (per-endpoint cache)   │
                    │  → data/raw/raw_cricket_data.json  (untouched payload)│
                    └─────────────────────────┬───────────────────────────┘
                                              │
                    ┌─────────────────────────▼───────────────────────────┐
   TRANSFORM        │ src/transform.py                                     │
   (7 marks)        │  flatten → 6 DataFrames                              │
                    │  trim · dedupe · standardise names · convert types   │
                    │  fill justified nulls · derive SR / economy / bounds  │
                    │  → data/processed/*.csv                              │
                    └─────────────────────────┬───────────────────────────┘
                                              │
                    ┌─────────────────────────▼───────────────────────────┐
   VALIDATE         │ src/validate.py                                      │
   (7 marks)        │  58 checks: completeness · uniqueness · validity      │
                    │  consistency · relationships · cricket rules          │
                    │  error → row dropped   warning → kept + flagged       │
                    │  → data/processed/quality_report.json                │
                    │  → logs/quality_report.txt                           │
                    └─────────────────────────┬───────────────────────────┘
                                              │
                    ┌─────────────────────────▼───────────────────────────┐
   LOAD             │ src/load.py  +  sql/schema.sql                       │
   (5 marks)        │  create schema → upsert in FK order in ONE transaction│
                    │  → PostgreSQL: 6 tables + 2 audit tables             │
                    └─────────────────────────┬───────────────────────────┘
                                              │
              ┌───────────────────────────────┼───────────────────────────────┐
              ▼                               ▼                               ▼
   sql/business_queries.sql        src/visualize.py                 notebooks/
   12 business queries            3 Matplotlib charts              cricket_analysis.ipynb
   (5 marks)                      visualizations/*.png
```

Everything is driven by `src/pipeline.py`:

```
python -m src.pipeline --source sample --run-queries
```

---

## 4. Technology stack

| Layer | Choice | Why |
| --- | --- | --- |
| Language | Python 3.10+ | required by the brief |
| Extraction | `requests`, REST, JSON | thin, explicit HTTP control for retries and headers |
| Processing | `pandas`, `numpy` | the standard for tabular cleaning |
| Database | PostgreSQL 15/16 | relational integrity, `FILTER`, window functions, `ON CONFLICT` |
| Connectivity | SQLAlchemy 2.x + `psycopg2-binary` | dialect-aware upserts and engine pooling |
| DB client | pgAdmin 4 (optional) | browse tables, run `sql/business_queries.sql` in the Query Tool, ERD view |
| Configuration | `python-dotenv` | secrets live in `.env`, never in code |
| Charts | Matplotlib (Agg) | headless-safe PNG output |
| Tests | `pytest` | fast, fixture-driven, no network |
| Version control | Git / GitHub | `.gitignore` keeps `.env`, logs and generated files out |

No MongoDB, no frontend, no dashboard, no Streamlit — as instructed.

---

## 5. API and data source

**Selected: Cricket Database API — `https://cricketdatabase.com/documentation`**

| Item | Value (from the published documentation) |
| --- | --- |
| Base address | `https://api.cricketdatabase.com/v1` |
| Authentication | `Authorization: Bearer cdb_live_…` (or `X-API-Key`); a key in the URL is refused |
| Envelope | every answer is `{"data": …, "meta": {…}}`; errors are `{"error": {"code", "message", "docs"}}` |
| Endpoints used | `GET /matches`, `GET /matches/{match}`, `GET /matches/{match}/scorecard` |
| `/matches` filters | `date`, `from`, `to`, `year`, `month`, `format`, `gender`, `team`, `venue`, `competition`, `coverage`, `page`, `limit` |
| Pagination | `meta.page`, `meta.total_pages`, `meta.next_page`, `meta.next_cursor` |
| Free plan | 50 calls/day, 10 calls/minute, the **last 30 days** in full, samples of older matches |
| Paid plans | Match Week $49 · Archive $69 · Pro $99 · Analyst Pro $149 per month |
| Coverage | ball-by-ball since December 2001; every men's/women's Test, ODI and T20I back to 1877 |

**Why this API**

* It is documented field-by-field (every response key is published), so nothing in
  `extract.py` is guessed — that was an explicit requirement.
* One endpoint pair gives exactly what the project needs: match metadata (date, teams, toss,
  venue, result, innings totals) plus a full scorecard (batting and bowling lines per innings).
* Predictable auth (one bearer key), documented error codes (`unauthorized`, `rate_limited`,
  `quota_exceeded`, `upgrade_required`, `not_found`) and a documented pagination contract, so the
  client can handle each case honestly instead of guessing.
* A free key needs no card, which suits an academic project.

**Alternatives considered and why they are not the default**

| Source | Verdict |
| --- | --- |
| OpenCricket API (`opencricketapi.com`) | Real and well documented, but the free Starter key covers matches, scorecards and standings for the last 12 months; ball-by-ball **deliveries need the paid Developer plan ($14/month)**. Kept as a drop-in alternative: `extract.py` isolates HTTP from parsing, so a new adapter is a small change. |
| Cricsheet (`cricsheet.org`) | Excellent open data (ODC-By), but it is a **bulk download** of JSON/CSV archives, not a REST API — it would not exercise authentication, pagination or HTTP error handling, which the marking scheme asks for. Recommended as a *volume* fallback if you need several full seasons without paying. |

The full investigation — endpoint tables, response examples, rate limits, and the exact
response fields the transform relies on — is in [`docs/API_RESEARCH.md`](docs/API_RESEARCH.md).

**Key handling.** The key is read from `CRICKET_API_KEY` in `.env` only. It is never logged
(`Settings.describe()` masks it), never placed in a URL (the API rejects that), and `.env` is in
`.gitignore`.

---

## 6. Dataset scope

Configured through `.env` (or CLI flags) so you can widen or narrow the run without editing code:

| Setting | Default | Meaning |
| --- | --- | --- |
| `MATCH_FORMAT` | `t20i,odi,t20` | one `/matches` call per format (the API takes one at a time) |
| `LOOKBACK_DAYS` | `30` | rolling window — exactly what the free key can see |
| `DATE_FROM` / `DATE_TO` | empty | explicit window, overrides the lookback |
| `COMPETITION` | empty | competition address filter (e.g. `indian-premier-league`) |
| `COVERAGE` | `scorecard` | only matches that carry a real scorecard |
| `MAX_MATCHES` | `12` | matches to extract per run |
| `MAX_API_CALLS` | `40` | hard budget: list + detail + scorecard per match |

**Scope reality with the free plan.** Two calls per match (detail + scorecard) plus one list
call means a 12-match run costs ~25 calls, leaving room inside the 50/day limit. That is why the
extractor ships with:

* a **call budget** that stops cleanly before the quota is exhausted, and
* a **per-endpoint disk cache** (`data/raw/api_cache/`), so a rerun costs 1 call instead of 25.

A student who wants 2–3 full seasons of IPL has two honest options: take a paid plan (Archive
or above reaches historical matches), or point the pipeline at Cricsheet archives. Both are
described in the limitations section; nothing in this repository pretends the free tier reaches
historic seasons.

---

## 7. The bundled sample fixture

`data/raw/sample/raw_cricket_data.json` is a **synthetic** payload, generated reproducibly by
`scripts/generate_sample_data.py` (seed `20261129`):

* **Structurally identical** to the real API: same keys, same nesting, same types
  (`matches`, `match_details`, `scorecards`), so the transform code is identical for both sources.
* **24 matches** across two seasons and four sides, 47 innings, ~310 batting lines, ~247 bowling
  lines — enough for every SQL query to return meaningful rows.
* **Labelled**: `"synthetic": true`, competition named "Sample T20I Series", every match key
  prefixed `sample-`, and invented player names.

It also contains **ten deliberate defects**, each documented in the fixture's own
`provenance.injected_defects` list and in `data/raw/sample/README.md`, so the cleaning and
validation stages can be shown doing real work rather than being described.

---

## 8. Project folder structure

```
Cricket-Analytics-ETL/
├── data/
│   ├── raw/
│   │   ├── raw_cricket_data.json          # untouched payload (written by the pipeline)
│   │   ├── api_cache/                     # per-endpoint response cache (git-ignored)
│   │   └── sample/
│   │       ├── raw_cricket_data.json      # synthetic fixture (committed)
│   │       └── README.md                  # what is synthetic, which defects are injected
│   └── processed/
│       ├── matches_clean.csv
│       ├── players_clean.csv
│       ├── batting_clean.csv
│       ├── bowling_clean.csv
│       ├── innings_clean.csv
│       ├── teams_clean.csv                # added: the teams dimension needs its own file
│       └── quality_report.json            # data-quality report (machine readable)
├── notebooks/
│   └── cricket_analysis.ipynb             # reads the artefacts, mirrors the SQL in pandas
├── src/
│   ├── __init__.py                        # (the brief's "init.py" - Python needs __init__.py)
│   ├── config.py                          # added: .env-driven settings, secret masking
│   ├── logging_config.py                  # added: one log file per run
│   ├── extract.py
│   ├── transform.py
│   ├── validate.py
│   ├── load.py
│   ├── analytics.py                       # added: runs sql/business_queries.sql
│   ├── visualize.py                       # added: the three charts
│   ├── db_setup.py                        # added: pgAdmin/PostgreSQL connection helpers
│   └── pipeline.py
├── sql/
│   ├── schema.sql
│   └── business_queries.sql
├── visualizations/
│   ├── top_batsmen.png
│   ├── top_bowlers.png
│   └── venue_analysis.png
├── logs/                                  # one .log + quality report + query results per run
├── tests/
│   ├── __init__.py
│   ├── conftest.py                        # fixtures (in-memory payload, sample payload)
│   ├── test_transform.py
│   ├── test_validate.py
│   ├── test_extract.py
│   ├── test_load.py
│   ├── test_config.py                     # added: connection URL / credential masking
│   └── test_db_setup.py                   # added: pgAdmin + connection checks
├── scripts/
│   ├── generate_sample_data.py            # added: reproducible synthetic fixture
│   └── setup_database.py                  # added: create DB + schema + pgAdmin servers.json
├── docs/
│   ├── API_RESEARCH.md
│   ├── ACADEMIC_GUIDE.md
│   ├── PGADMIN_SETUP.md                   # added: pgAdmin connection walkthrough
│   ├── DATA_DICTIONARY.md
│   └── sample_run_output.md
├── servers.json                           # added: import into pgAdmin (File > Import Servers)
├── .env.example
├── .gitignore
├── requirements.txt
├── pytest.ini
└── README.md
```

**Structure changes and why** (the brief allows adjustments when justified):

* `src/init.py` → `src/__init__.py`. `init.py` is not a package marker in Python; imports such as
  `from src.transform import ...` need `__init__.py`.
* `config.py`, `logging_config.py`, `visualize.py`, `analytics.py` split out of `pipeline.py` so
  each module has one job and can be unit-tested on its own.
* `teams_clean.csv` added: the schema has a `teams` dimension, so the loader needs its rows too.
* `data/raw/sample/` and `scripts/generate_sample_data.py` added so the project runs (and can be
  marked) without an API key.
* `docs/` added for the API investigation, the pgAdmin walkthrough, the data dictionary and the
  five-minute explanation.
* `src/db_setup.py`, `scripts/setup_database.py` and `servers.json` added for the pgAdmin
  connection: credentials live in `.env` (editable by hand, never hard-coded), the script creates
  the database and schema, and `servers.json` registers the server in pgAdmin in one click.

---

## 9. Installation

```bash
git clone <your-repo-url> Cricket-Analytics-ETL
cd Cricket-Analytics-ETL

python -m venv .venv
# Windows
.venv\Scripts\activate
# macOS / Linux
source .venv/bin/activate

pip install -r requirements.txt
```

Python 3.10 or newer is required (the code uses `X | None` type hints).

---

## 10. API key setup

1. Open <https://cricketdatabase.com/> and create a free key (no card needed). It starts with
   `cdb_live_` and is shown **once** — copy it immediately.
2. Put it in `.env` (next step). Never paste it into a Python file, a notebook cell, a commit or
   a screenshot.
3. Check it works:

```bash
curl -H "Authorization: Bearer $CRICKET_API_KEY" \
     "https://api.cricketdatabase.com/v1/usage"
```

---

## 11. PostgreSQL setup (pgAdmin)

The pipeline uses an ordinary local PostgreSQL server - the same one pgAdmin connects to. You do
**not** have to create tables by hand, and credentials are never hard-coded: they live in `.env`
and you can edit them at any time.

### 11.1 Put your pgAdmin credentials in `.env`

```ini
DB_HOST=localhost          # or a socket path such as /tmp (macOS/Linux installs)
DB_PORT=5432
DB_NAME=cricket_analytics  # created for you if it does not exist
DB_USER=postgres           # the username you use in pgAdmin
DB_PASSWORD=your-pgadmin-password
DB_SSLMODE=               # blank unless your server requires TLS
```

Same five values as pgAdmin's **Register → Server** dialog. Prefer not to hand-edit? The wizard
asks for each one and writes `.env` for you, leaving your API key untouched:

```bash
python scripts/setup_database.py --ask
```

### 11.2 Create the database and the schema

```bash
python scripts/setup_database.py           # check → create database → apply sql/schema.sql → write servers.json
python scripts/setup_database.py --check   # connection test only, changes nothing
```

The script prints the connection it used (password masked), creates `cricket_analytics` if it is
missing, applies all 31 schema statements (`CREATE TABLE IF NOT EXISTS`, so it is safe to re-run),
and lists the eight tables with their row counts.

### 11.3 Register the server in pgAdmin

`servers.json` is written in the project folder. In pgAdmin: **File → Import Servers →** choose
that file. The server appears as *Cricket Analytics (localhost)*; pgAdmin asks for the password
once and then stores it encrypted. The file deliberately contains **no password**, so it is safe to
commit.

Or register manually with the values the script printed. Then browse
**Databases → cricket_analytics → Schemas → public → Tables**, or open `sql/business_queries.sql`
in the **Query Tool** and press **F5**.

### 11.4 Changing credentials later

Edit the `DB_*` lines in `.env`, then run `python scripts/setup_database.py --check`. For a hosted
database (Neon, Supabase, Railway…) set one line instead — it wins over the five fields:

```
DATABASE_URL=postgresql+psycopg2://user:password@host:5432/database
```

Full walkthrough, including a troubleshooting table for every connection error:
**[`docs/PGADMIN_SETUP.md`](docs/PGADMIN_SETUP.md)**.

### 11.5 Manual SQL (optional)

```bash
psql -h localhost -U postgres -d cricket_analytics -f sql/schema.sql
```

To start over:

```sql
DROP TABLE IF EXISTS load_audit, pipeline_runs, bowling_performance,
    batting_performance, match_innings, matches, players, teams CASCADE;
```

---

## 12. Environment setup

```bash
cp .env.example .env
# then edit .env: CRICKET_API_KEY, the five DB_* values, and the extraction scope you want
```

`.env` is git-ignored. `.env.example` contains placeholders only and is safe to commit.
`Settings.describe()` (logged at the start of every run) masks the API key, the database password and
the connection URL, so a log file never contains a credential.

---

## 13. Pipeline execution

```bash
# 0. one-time database setup (creates the DB, applies the schema, prepares pgAdmin)
python scripts/setup_database.py

# 1. offline demo: bundled fixture -> CSVs -> quality report -> charts (no key, no database)
python -m src.pipeline --source sample --skip-load

# 2. the real thing: live API -> PostgreSQL -> charts
python -m src.pipeline

# 3. full run including the twelve SQL business queries
python -m src.pipeline --run-queries

# 4. transform-only rerun from the preserved payload (no API calls)
python -m src.pipeline --skip-extract --skip-load

# 5. what would be loaded, without writing anything
python -m src.pipeline --dry-run
```

| Flag | Effect |
| --- | --- |
| `--source api\|sample` | override `DATA_SOURCE` |
| `--limit N` | matches to extract this run |
| `--format t20i,odi` | override the format filter |
| `--from-date` / `--to-date` | explicit date window (`YYYY-MM-DD`) |
| `--competition` | competition address filter |
| `--skip-extract` | reuse `data/raw/raw_cricket_data.json` |
| `--refresh-cache` | ignore `data/raw/api_cache/` and call the API again |
| `--skip-load` | never touch PostgreSQL |
| `--dry-run` | report planned row counts, write nothing to the database |
| `--run-queries` | execute `sql/business_queries.sql` after the load |
| `--no-viz` | skip the charts |
| `--log-level` | `DEBUG` / `INFO` / `WARNING` / `ERROR` |

**Stage behaviour.** Each stage is timed and logged. A failing stage is reported as `FAILED`
with its error, the run continues only with stages that do not depend on it, the console prints
`PIPELINE FAILED`, a summary JSON is written to `logs/`, and the process exits with code `1`.
Silent failures are not possible: there is no bare `except: pass` anywhere in `src/`.

---

## 14. Transformation logic

Every operation below exists for a stated reason and is followed by the check that proves it
worked. `src/transform.py` records each action in `TransformStats`, which the report prints
under "CLEANING ACTIONS PERFORMED".

| # | Issue in the raw data | Why it must be handled | Implementation | Validation that proves it |
| --- | --- | --- | --- | --- |
| 1 | One match can appear twice (list endpoint, multiple format filters) | doubles matches played, wins and averages | `_iter_matches()` yields each `match` address once; `drop_duplicates` on `match_key` | `duplicate match_id` check; report shows `duplicates_removed` |
| 2 | Duplicate performance rows | doubles a player's runs/wickets | `drop_duplicates` on `(match_key, innings_number, player_address)` | `duplicate performance row` check |
| 3 | Team written as `srilanka`, `Srilanka`, `Sri Lanka ` | fragments one side into three | `slugify` → `TEAM_ADDRESS_ALIASES` → `TEAM_DISPLAY_NAMES` | `team_name unique`, `matches.team1/team2 resolves` |
| 4 | Player names with stray periods or double spaces | two identities for one player | `standardize_player_name` (strip dots, collapse spaces, fix ALL CAPS) + documented `PLAYER_ALIASES`; one canonical name per API address | `batting.player resolves`, unique `player_address` |
| 5 | Blank `fours`/`sixes`/`wickets` | blank means **zero**, not unknown | fill `0` for boundary counts, wickets, maidens, extras — and only those | `boundary runs do not exceed total runs` |
| 6 | Missing `balls_faced` on a scoring batter | strike rate cannot be computed; inventing balls would be a lie | kept as `NULL` (metric `NULL`); `0` is inferred **only** when runs, fours and sixes are all zero | `balls_faced present` (warning) |
| 7 | Dates as strings, numbers as strings | sorting and arithmetic need real types | `pd.to_datetime` (unparseable → `NaT`), `pd.to_numeric(errors="coerce")` | `match_date after 1877`, `runs not negative` |
| 8 | Overs as `"4.5"` strings | `4.5 * 6 = 27` balls is **wrong** (it is 29) | `overs_to_balls()`: whole×6 + fraction, fraction > 5 rejected | `overs converted correctly`; economy recomputed from balls |
| 9 | Negative runs, boundary runs > total, 12 wickets | impossible values poison every aggregate | rejected in validation (not silently "fixed") | 6 error checks with failing row ids |
| 10 | Result text `"England won by 6 wickets"` | string-matching in every query is error-prone | `parse_result()` → winner, status, margin runs/wickets/innings; ties, draws, no-results and abandonments get their own status | `winner present for completed matches` |
| 11 | Toss text `"England, chose to field"` | needed for toss analysis | `parse_toss()` → `(toss_winner, bat\|field)` | stored as a CHECK-constrained column |
| 12 | Venue/competition missing | a NULL venue breaks the venue query's GROUP BY readability | labelled `Unknown Venue` / `Unknown competition`, counted as an `info` check | `venue present` (info) |
| 13 | 4s and 6s stored but no boundary share | the analysis wants boundary contribution | `boundary_runs = 4*fours + 6*sixes`, `boundary_pct` (NULL when runs = 0) | `boundary_pct` never exceeds 100 |
| 14 | Overs/batsman "batting position" not published | needed for the "top 3 per team" style analysis | derived from the scorecard's batting order | `batting_position valid` |
| 15 | Super overs mixed with the match | would distort totals and averages | `is_super_over` flag carried into the warehouse; every query filters it | stored column, used in SQL |

Derived metrics (cricket-correct, all zero-denominator safe):

```
batting.strike_rate        = runs / balls_faced * 100
batting.boundary_runs      = 4 * fours + 6 * sixes
batting.boundary_pct       = boundary_runs / runs * 100
bowling.economy            = runs_conceded * 6 / balls_bowled
bowling.bowling_strike_rate= balls_bowled / wickets
bowling.bowling_average    = runs_conceded / wickets
innings.run_rate           = total_runs * 6 / total_balls
```

`balls_bowled` is always the real ball count: `"4.5"` overs → 29 balls.

---

## 15. Data quality checks

`src/validate.py` runs **58 checks** across six tables and the relationships between them.
Each check records: what it looks for, how many rows failed, up to ten example keys, the severity
and the action taken.

| Group | Examples of checks |
| --- | --- |
| Completeness | match id, date, both teams, player, team, runs, balls bowled, innings total present |
| Uniqueness | duplicate match id, duplicate performance row, duplicate player id, duplicate team name |
| Validity | negative runs/balls/extras, wickets outside 0–10, dates before 1877, future dates, boundary runs > total runs |
| Consistency | strike rate, economy and run rate recomputed and compared with the stored values; boundary count vs balls faced |
| Relationships | every team, player and match reference resolves; batting rows belong to a real innings; `sum(batting) + extras ≈ innings total` |
| Cricket-specific | boundary needs ≥1 ball, runs without a legal ball (no-ball), balls bowled within the format's over limit, ≤10 wickets |

**Records are classified, not deleted blindly:**

| Severity | Meaning | Action |
| --- | --- | --- |
| `error` | impossible in cricket (negative runs, 12 wickets, unparseable date) | row dropped, drop reported with examples |
| `warning` | legal but unusual (runs off a no-ball with 0 balls faced, missing balls, total mismatch) | row **kept**, flagged `is_suspicious` |
| `info` | a note about the dataset (missing venue) | nothing changed |

Outputs: `data/processed/quality_report.json` (machine readable) and `logs/quality_report.txt`
(human readable) — totals, valid/invalid/suspicious/duplicate counts, missing values per column,
every check with its failures, the cleaning actions performed, and a raw-versus-clean comparison.

---

## 16. Database schema

Six tables plus two audit tables. Full DDL with comments: [`sql/schema.sql`](sql/schema.sql).

```
teams ──┬──< matches (team1_id, team2_id, toss_winner_id, winner_team_id)
        ├──< match_innings (batting_team_id, bowling_team_id)
        └──< batting_performance / bowling_performance (team_id)

players ──< batting_performance / bowling_performance (player_id)

matches ──< match_innings ──< batting_performance
                          └──< bowling_performance
```

| Table | Grain | Key columns | Constraints |
| --- | --- | --- | --- |
| `teams` | one side | `team_id` PK, `team_address` UNIQUE, `team_name` UNIQUE | NOT NULL on both natural keys |
| `players` | one player | `player_id` PK, `player_address` UNIQUE | `batting_style`/`bowling_style` nullable (not published by these endpoints) |
| `matches` | one match | `match_id` PK, `match_key` UNIQUE, date, season, format, venue, 4 FKs to teams | CHECK distinct teams, status enum, `margin_wickets BETWEEN 0 AND 10` |
| `match_innings` | one innings | `innings_id` PK, `(match_id, innings_number)` UNIQUE | `total_wickets BETWEEN 0 AND 10`, `total_runs >= 0`, cascade delete |
| `batting_performance` | batter × innings | `performance_id` PK, `(match_id, innings_number, player_id)` UNIQUE | `runs >= 0`, `4*fours + 6*sixes <= runs`, composite FK to `match_innings` |
| `bowling_performance` | bowler × innings | `performance_id` PK, same unique key | `balls_bowled >= 0`, `wickets BETWEEN 0 AND 10`, `balls_bowled <= 600` |
| `pipeline_runs` / `load_audit` | one row per run / per table | `run_id` PK | makes reruns auditable |

Indexes on every foreign key, plus `match_date`, `format`, `season`, `venue`.

**Why the load is idempotent.** Each table has a natural key (the API address, or
`match_id + innings_number (+ player_id)`), and the loader runs
`INSERT … ON CONFLICT (natural key) DO UPDATE`. Running the pipeline twice updates the same rows;
it never appends. The loader also writes the row counts it saw *after* the transaction
(`verify_load`) and records them in `load_audit`. Everything happens inside **one transaction**:
if any table fails, nothing is committed.

---

## 17. SQL business questions

[`sql/business_queries.sql`](sql/business_queries.sql) contains twelve documented queries. Each
block states the business question, the SQL concepts demonstrated, the expected output columns,
how to read the result, and the business insight.

| # | Question | SQL concepts |
| --- | --- | --- |
| 1 | Top 10 batsmen by total runs | JOIN, GROUP BY, SUM, COUNT(DISTINCT), ORDER BY, LIMIT |
| 2 | Top wicket-taking bowlers, with economy and average | JOIN, GROUP BY, SUM, NULLIF |
| 3 | Team win percentage (ties and no-results handled) | CTE, UNION ALL, JOIN, CASE, COUNT FILTER |
| 4 | Highest batting strike rates with a workload filter | HAVING, aggregates |
| 5 | Player ranking by total runs | CTE, RANK(), subquery filter |
| 6 | Top 3 batsmen per team | window functions, PARTITION BY, RANK() |
| 7 | Venue scoring analysis (average, highest, bat-first vs chasing) | CTE, JOIN, AVG, MAX, CASE |
| 8 | Team performance by season | GROUP BY, CASE, COUNT FILTER, NULLIF |
| 9 | Batting consistency (average vs variation) | AVG, STDDEV_POP, HAVING |
| 10 | Bowling economy ranking, zero-over safe | NULLIF, HAVING, aggregates |
| 11 | Toss decision analysis | CASE, COUNT FILTER, GROUP BY |
| 12 | Batting first vs chasing | CTE, UNION ALL, CASE |

Run them all and capture the output:

```bash
python -m src.pipeline --run-queries --skip-extract --skip-load   # needs a loaded database
# or open sql/business_queries.sql in DBeaver / psql and run block by block
```

`src/analytics.py` parses that same file, so the queries you submit and the queries the pipeline
runs can never drift apart. Results are written to `logs/business_query_results.txt`.

---

## 18. Visualisation outputs

Three charts, generated by `src/visualize.py` from the transformed data (never hand-typed):

| File | What it shows | Why it is useful |
| --- | --- | --- |
| `visualizations/top_batsmen.png` | top 10 run-scorers | the headline answer to "who is scoring runs", instantly readable |
| `visualizations/top_bowlers.png` | top 10 wicket-takers, economy annotated | shows whether a leading wicket-taker is also economical |
| `visualizations/venue_analysis.png` | average and highest innings score per ground | exposes bat-first grounds and high-scoring venues |

They are optional for the grade and are skipped with `--no-viz`.

---

## 19. Testing

```bash
pytest            # 144 tests, no network, no database
pytest -q tests/test_transform.py
```

| File | What it covers |
| --- | --- |
| `tests/test_transform.py` | overs↔balls (`4.5` → 29, `4.6` → rejected), duplicate removal, team/player standardisation, date and numeric conversion, strike rate, boundary runs and %, economy from balls, zero denominators, result/toss parsing, empty payload, sample-fixture smoke test |
| `tests/test_validate.py` | missing match id, duplicate match id, negative runs, boundary > runs, invalid wickets, future date (warning not error), no-ball runs (kept + flagged), inconsistent strike rate, orphan batting rows, innings total mismatch, report structure |
| `tests/test_extract.py` | pagination, per-format requests, 500/timeout retries, 429 with `Retry-After`, 401/404 not retried, budget exhaustion, malformed JSON, cache round-trip, sample source, secret masking |
| `tests/test_load.py` | SQL splitting (comments, quoted semicolons), NaN → NULL conversion, foreign-key resolution, dry-run row counts, schema file completeness |
| `tests/test_config.py` | connection URL built from the five `DB_*` fields, password URL-encoding, `DATABASE_URL` override, socket hosts, `db_config` dict, secret masking |
| `tests/test_db_setup.py` | connection check success/missing-database/wrong-password/server-down, error diagnosis, `CREATE DATABASE` path, `servers.json` contains no password, `.env` editing that preserves other lines |

Tests use a scripted fake HTTP session and small in-memory payloads, so they run in about four
seconds and never fail because an API is down.

---

## 20. Sample pipeline execution output

The console output below is from an actual run of
`python -m src.pipeline --source sample --run-queries` against PostgreSQL 16.2, using the
**synthetic** fixture (not real cricket data) and only the five `DB_*` values from `.env` - the
database itself was created moments earlier by `python scripts/setup_database.py`:

```
======================================================================
 PIPELINE SUCCESS  (run 20261129_094204, 4.07s)
======================================================================
  extract        SUCCESS    0.02s
  save_raw       SUCCESS    0.05s
  transform      SUCCESS    0.14s
  validate       SUCCESS    0.10s
  save_processed SUCCESS    0.03s
  load           SUCCESS    1.14s
  queries        SUCCESS    0.14s
  visualize      SUCCESS    2.31s

  Extracted : 25 matches, 24 scorecards, 0 API calls
  Quality   : 704 records, 3 invalid, 3 suspicious, 1 duplicates removed
  Loaded    : 673 rows into PostgreSQL
  Charts    : top_batsmen.png, top_bowlers.png, venue_analysis.png
  Quality report : data/processed/quality_report.json
======================================================================
```

Quality summary from that run (see `logs/quality_report.txt`):

```
tables_checked 6 | total_records 704 | valid 701 | invalid 3 | suspicious 3
duplicates_removed 1 | checks_run 58 | checks_failed 10 (6 errors, 4 warnings)

matches   24 rows -> 23 loaded      batting  327 rows -> 310 loaded
innings   47 rows -> 45 loaded      bowling  258 rows -> 247 loaded
players   44 rows                    teams      4 rows
```

The second run of the same command produced **identical row counts**
(`teams 4, players 44, matches 23, match_innings 45, batting 310, bowling 247`) — the upsert is
idempotent. Full transcript: [`docs/sample_run_output.md`](docs/sample_run_output.md).

---

## 21. Limitations

1. **Free-plan depth.** The free key sees the last 30 days in full and only samples of older
   matches, so a default run is a recent window rather than two full IPL seasons. Two calls per
   match also cap how many matches fit in 50 calls/day. The cache and the call budget make this
   workable, but it is a real constraint, not a rounding detail.
2. **Not exercised against the live API here.** No key was available while building this
   repository. The endpoints, parameters and field names are taken from the provider's published
   documentation and the client is covered by offline tests, but the first live call is still
   yours to make. If the provider changes a field name, `transform.py` is the one place to fix.
3. **Fields the API does not publish** are not invented: `batting_style`, `bowling_style`,
   powerplay/death-over splits and per-ball data are absent from the three endpoints used, so the
   corresponding columns are nullable and no phase-based query is included.
4. **T20-focused cleaning.** Over limits, economy and strike rate assume limited-overs cricket;
   Test matches are supported but the derived metrics are less meaningful there.
5. **Balls faced is sometimes missing** in the source; the pipeline refuses to invent it, so
   those rows carry `NULL` strike rate and are excluded from strike-rate rankings by `HAVING`.
6. **Venue names are used as published** (no ground-identity matching), so two spellings of one
   ground would appear as two venues. This is visible in the `venue` column and easy to extend
   with a mapping, exactly like the team map.
7. **Sample results are synthetic.** Charts, query output and counts in this README describe the
   bundled fixture, not real cricket.

---

## 22. Future improvements

1. **Incremental, resumable runs** — persist the last successful `match_date` and extract only
   what is new (`pipeline_runs` already records each run).
2. **A second source adapter** (OpenCricket API or Cricsheet archives) behind the same
   `extract → transform` contract, so the pipeline can be compared across providers.
3. **dbt-style models** for the derived tables, or materialised views for the twelve queries.
4. **Great Expectations / pandera** for declarative schema contracts alongside the current checks.
5. **Airflow / Prefect** orchestration with retries and alerts instead of a single CLI run.
6. **Phase analysis** (powerplay, middle, death) once a deliveries endpoint is available on the
   chosen plan — the schema already stores balls bowled, so the join is small.
7. **Ground identity resolution** (venue alias table) and player alias review workflow.
8. **Parameterised query runner** that exports each business query to CSV for a report appendix.

---

## 23. Documentation index

| File | What is inside |
| --- | --- |
| [`docs/API_RESEARCH.md`](docs/API_RESEARCH.md) | the API investigation: endpoints, auth, rate limits, response fields, why this API, why not the alternatives |
| [`docs/ACADEMIC_GUIDE.md`](docs/ACADEMIC_GUIDE.md) | the five-minute explanation for your professor, plus likely questions and answers |
| [`docs/PGADMIN_SETUP.md`](docs/PGADMIN_SETUP.md) | step-by-step pgAdmin connection: credentials, database creation, `servers.json` import, troubleshooting |
| [`docs/DATA_DICTIONARY.md`](docs/DATA_DICTIONARY.md) | every column of every processed table and every database table |
| [`docs/sample_run_output.md`](docs/sample_run_output.md) | the real transcript of the sample run (logs, quality report, query results) |
| [`data/raw/sample/README.md`](data/raw/sample/README.md) | what is synthetic in the fixture and which defects are injected |

---

*Built as an academic data-engineering project: the grading focus is extraction, cleaning and
SQL analysis — not a dashboard.*
