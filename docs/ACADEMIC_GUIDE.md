# The five-minute explanation

How to explain this project to your professor without notes. Each section is one idea, one
sentence of "what it is", and one sentence of "why it matters".

---

## A. The business problem (30 seconds)

> "Cricket data on the internet arrives as JSON, split across different endpoints. The same team
> is spelled three different ways, a player's name has a stray full stop in one scorecard, blank
> fours and sixes actually mean zero, and overs are written like 4.5 — which means four overs and
> five balls, not four and a half overs.
>
> Because of that, an analyst cannot query the data directly and cannot trust it: a duplicated
> match row doubles a team's wins, and treating 4.5 overs as a decimal overstates a bowler's
> economy. My project builds a pipeline that turns that raw JSON into one clean, validated
> PostgreSQL database that answers real cricket questions reliably."

## B. Why this data is useful (30 seconds)

> "Each table answers a different kind of question. **Matches** give results, so I can compute win
> percentages, season trends, toss effects and venue patterns. **Innings totals** give scoring
> patterns and let me compare batting first with chasing. **Batting lines** give run rankings,
> strike rate and boundary share. **Bowling lines** give wickets, economy and bowling average.
> **Players and teams** are dimensions — they make sure one person is one person and one side is one
> side, which is what makes the joins correct."

## C. Extraction (60 seconds)

> "I used the Cricket Database API. It's a REST API: I send an HTTP GET request to a URL such as
> `https://api.cricketdatabase.com/v1/matches`, with my API key in the `Authorization: Bearer`
> header, and it answers JSON — a `data` part with the content and a `meta` part with paging
> information.
>
> Three endpoints do the job: `/matches` lists matches, `/matches/{id}` gives the match details —
> toss, venue, result, innings totals — and `/matches/{id}/scorecard` gives every batter's and
> bowler's line.
>
> The extraction module does more than call the API:
> it retries server errors and timeouts with exponential backoff; it honours `Retry-After` when it
> is rate limited; it does not retry a 401 because the key is the problem, not the network; it
> keeps a hard budget of API calls so I never blow the 50-a-day free quota; it caches each response
> on disk so a rerun costs one call instead of twenty-five; and it saves the untouched JSON to
> `data/raw/raw_cricket_data.json` before anything is transformed.
>
> The key lives in a `.env` file that is git-ignored, and the log masks it."

## D. Transformation (90 seconds — the biggest section)

> "This is where most of the marks are, so every operation has a reason.
>
> **Flattening.** The nested JSON becomes six tables: matches, teams, players, innings, batting,
> bowling.
>
> **Duplicates.** The list endpoint can return the same match twice when I ask for several formats,
> so I deduplicate on the match address, and on `match + innings + player` for performance rows. If
> I didn't, matches played and total runs would be doubled.
>
> **Missing values.** A blank fours or sixes field on a scorecard means zero, so I fill zero — but
> only there. If balls faced is missing I do **not** invent it: I keep it NULL, so the strike rate
> is NULL instead of wrong. That distinction is the difference between cleaning and fabricating.
>
> **Standardisation.** I map team addresses and display names through documented dictionaries, so
> `srilanka`, `Sri Lanka ` and `Sri Lanka` become one team. Player names get whitespace collapsed,
> stray periods removed, ALL-CAPS fixed, and known spelling variants folded through an alias map.
>
> **Types.** Dates become dates, runs and balls become integers, and anything unparseable becomes
> NULL and gets caught by validation.
>
> **The cricket trap.** Overs are converted to balls: `4.5` → 29 balls. Every bowling rate is
> computed from balls, never from the decimal overs figure: economy is runs × 6 ÷ balls, strike rate
> is balls ÷ wickets, average is runs ÷ wickets. Every division checks for a zero denominator and
> returns NULL instead of infinity.
>
> **Derived columns.** Strike rate, boundary runs, boundary percentage, economy, bowling strike
> rate, bowling average, run rate, batting position, and a parsed winner/status/margin from the
> result sentence."

## E. Validation (60 seconds)

> "Validation is a separate module with 58 checks in five groups: completeness, uniqueness, validity,
> consistency and referential integrity, plus cricket-specific rules.
>
> The key design decision is that records are **classified, not deleted blindly**. Three severities:
> an **error** is impossible in cricket — negative runs, 12 wickets in an innings, boundary runs
> larger than the batter's total, a date before 1877 — and that row is dropped and reported with
> example keys. A **warning** is legal but unusual — a batter scoring runs off a no-ball without
> facing a legal delivery, or balls faced missing — and that row is **kept** and flagged
> `is_suspicious`. An **info** note changes nothing.
>
> The output is a report with total, valid, invalid and duplicate counts, missing values per column,
> every check with its failures, the cleaning actions performed, and a raw-versus-clean comparison.
> That report is what proves the cleaning actually happened rather than being claimed."

## F. Loading and SQL analysis (60 seconds)

> "The clean tables load into PostgreSQL with SQLAlchemy. The schema is normalised: teams and players
> are dimensions with surrogate keys and unique natural keys; matches, innings and the two
> performance tables are facts with foreign keys. There are CHECK constraints that encode cricket
> rules — runs cannot be negative, 4×fours + 6×sixes cannot exceed runs — so impossible data cannot
> enter even if my Python check is bypassed.
>
> The load is idempotent: every table has a natural key and the loader uses
> `INSERT … ON CONFLICT DO UPDATE`, so running the pipeline twice updates rows instead of duplicating
> them. I demonstrated it: identical row counts on the second run. Everything is in one transaction,
> so a failure leaves the database untouched.
>
> Then `sql/business_queries.sql` answers twelve business questions — top run-scorers, top
> wicket-takers, team win percentage with ties and no-results handled, strike rate with a workload
> filter, rankings with `RANK()`, top three per team with `PARTITION BY`, venue scoring, season
> trends, consistency with standard deviation, economy ranking that is safe against zero overs, toss
> analysis, and batting first versus chasing. Each query is documented with its question, the SQL
> concepts it demonstrates, its expected columns, how to read the result, and the business insight."

---

## Likely questions, short answers

**"Why not just use pandas on a CSV?"**
> Because the brief is an ETL pipeline: extraction from a real API, a relational warehouse with
> integrity constraints, and SQL analysis. The CSVs are an intermediate artefact, not the product.

**"How do you know your cleaning didn't break anything?"**
> Two ways. Every derived metric is recomputed inside validation and compared with the stored value
> (strike rate, economy, run rate) — a mismatch is an error. And the innings total is cross-checked
> against the sum of batting runs plus extras.

**"What if the API changes?"**
> All field mapping lives in `transform.py` and the base address and scope in `config.py`. The
> extraction client only knows about paths, status codes and the `data`/`meta` envelope.

**"Why is the load idempotent?"**
> Each table has a natural key — the API address for teams and players, the match address for
> matches, `match + innings + player` for performance rows — and the loader does
> `INSERT … ON CONFLICT (natural key) DO UPDATE`. I ran the pipeline twice and got identical counts.

**"Why did you keep some odd records?"**
> Because they are legal cricket. A batter can score runs off a no-ball without facing a legal
> delivery; a source can omit balls faced. Dropping them would throw away real data. They are kept
> and flagged so an analyst can filter them if they want.

**"How does it connect to the database, and where are the credentials?"**
> "It connects to a normal local PostgreSQL server - the same one pgAdmin uses. The host, port,
> database name, user and password live in `.env`, which is git-ignored, so they are never committed
> and I can change them any time. `scripts/setup_database.py` tests the connection, creates the
> database if it is missing, applies `schema.sql`, and writes a `servers.json` that pgAdmin imports
> in one click. Nothing is hard-coded in the Python files."

**"Where are the marks?"**
> Extraction 3: documented API, auth, retries, rate limits, budget, cache, raw preservation.
> Transformation 7: 15 documented operations, each with a reason and a check.
> Queries 5: 12 documented queries, normalised schema with keys and constraints, idempotent load.

---

## If you only remember three sentences

1. **Extract** the documented API with retries, a budget and a cache, and keep the raw JSON.
2. **Transform and validate**: deduplicate, standardise names, convert overs to balls, compute rates
   safely, drop impossible rows, flag unusual ones, and report the difference.
3. **Load idempotently** into a normalised PostgreSQL schema and answer twelve business questions in
   SQL with joins, CTEs and window functions.
