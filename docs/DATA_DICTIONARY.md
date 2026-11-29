# Data dictionary

Two layers are documented here: the **processed CSVs** (`data/processed/*.csv`, what the pipeline
writes and the loader reads) and the **PostgreSQL tables** (`sql/schema.sql`, what the queries run
against).

Legend: `PK` primary key · `FK` foreign key · `UQ` unique · `NN` not null

---

## 1. Processed CSVs

### 1.1 `matches_clean.csv` — one row per match

| Column | Type | Description |
| --- | --- | --- |
| `match_key` | text | API match address, e.g. `2026-09-17-sri-lanka-v-england`. Natural key, unique |
| `match_date` | date | First day of the match (`YYYY-MM-DD`) |
| `format` | text | `test`, `odi`, `t20i`, `t20`, `one-day`, `multi-day` |
| `format_label` | text | Display label derived from `format` (`T20I`, `ODI`, …) |
| `gender` | text | `male` / `female` as published |
| `coverage` | text | `full`, `scorecard`, `totals`, `result_only` |
| `competition` | text | Competition or tour name; `Unknown competition` when absent |
| `season` | text | Season label from the API, else the year of the match |
| `stage` | text | Stage or match number, e.g. `Match 2`, `Final` |
| `venue` | text | Ground name; `Unknown Venue` when absent |
| `venue_city` | text | City, when published |
| `venue_address` | text | Ground address/slug, when published |
| `team1_address`, `team1_name` | text | First side: canonical address and display name |
| `team2_address`, `team2_name` | text | Second side |
| `toss_winner_name` | text | Side that won the toss (parsed from the toss sentence) |
| `toss_decision` | text | `bat` or `field` |
| `winner_name` | text | Winning side, `NULL` for ties, draws and no-results |
| `result_text` | text | The API's own sentence, kept for traceability |
| `status` | text | `completed`, `tied`, `draw`, `no_result`, `abandoned`, `unknown` |
| `margin_runs` | int | Winning margin in runs, when the win was by runs |
| `margin_wickets` | int | Winning margin in wickets, when the win was by wickets |
| `margin_type` | text | `runs`, `wickets`, `innings`, `unknown` |
| `has_scorecard` | bool | Whether player-level data was available for this match |
| `is_suspicious` | bool | Set by validation: kept, but flagged for review |

### 1.2 `teams_clean.csv` — one row per side

| Column | Type | Description |
| --- | --- | --- |
| `team_address` | text | Canonical slug (`sri-lanka`), PK/UQ |
| `team_name` | text | Standardised display name (`Sri Lanka`), UQ |
| `is_suspicious` | bool | Validation flag |

### 1.3 `players_clean.csv` — one row per player

| Column | Type | Description |
| --- | --- | --- |
| `player_address` | text | Stable API player address (`p-nissanka`), PK/UQ |
| `player_name` | text | Standardised display name — one name per address |
| `is_suspicious` | bool | Validation flag |

### 1.4 `innings_clean.csv` — one row per innings

| Column | Type | Description |
| --- | --- | --- |
| `match_key` | text | FK to matches |
| `innings_number` | int | 1, 2, 3, 4 (3–4 = super over) |
| `batting_team_address`, `batting_team_name` | text | Side batting |
| `bowling_team_address`, `bowling_team_name` | text | Side bowling (the other side in a two-team match) |
| `total_runs` | int | Innings total |
| `total_wickets` | int | Wickets lost |
| `total_balls` | int | **Authoritative** ball count (from the overs string) |
| `overs_display` | float | Cricket notation rendering of `total_balls` (4.5 = 4 overs 5 balls) |
| `extras` | int | Extras conceded (0 when the field is blank) |
| `run_rate` | float | `total_runs * 6 / total_balls` |
| `is_super_over` | bool | Super-over innings flag |
| `innings_declared` | bool | Declaration (Tests) |
| `chase_target` | int | Target, when published |
| `is_suspicious` | bool | Validation flag |

### 1.5 `batting_clean.csv` — one row per batter per innings

| Column | Type | Description |
| --- | --- | --- |
| `match_key`, `innings_number` | text, int | Composite reference to the innings |
| `player_address`, `player_name` | text | Player identity and canonical name |
| `team_address`, `team_name` | text | Batting side |
| `batting_position` | int | 1–11, derived from the scorecard's batting order |
| `runs` | int | Runs scored |
| `balls_faced` | int | Legal balls faced; `NULL` when the source omits it |
| `fours`, `sixes` | int | Boundary counts (blank = 0) |
| `dismissal` | text | Dismissal text, or `not out` |
| `is_not_out` | bool | Derived from `out`, or from the dismissal text when `out` is absent |
| `is_super_over` | bool | Super-over flag |
| `boundary_runs` | int | `4 * fours + 6 * sixes` |
| `strike_rate` | float | `runs / balls_faced * 100`; `NULL` when balls = 0 or missing |
| `boundary_pct` | float | `boundary_runs / runs * 100`; `NULL` when runs = 0 |
| `is_suspicious` | bool | Validation flag (e.g. runs with no legal ball) |

### 1.6 `bowling_clean.csv` — one row per bowler per innings

| Column | Type | Description |
| --- | --- | --- |
| `match_key`, `innings_number` | text, int | Composite reference to the innings |
| `player_address`, `player_name` | text | Player identity and canonical name |
| `team_address`, `team_name` | text | Bowling side |
| `balls_bowled` | int | **Real ball count** (4.5 overs → 29) |
| `overs_display` | float | Cricket notation rendering of `balls_bowled` |
| `maidens` | int | Maidens |
| `runs_conceded` | int | Runs conceded |
| `wickets` | int | Wickets (blank = 0) |
| `wides`, `no_balls` | int | Extras charged to the bowler, when published |
| `is_super_over` | bool | Super-over flag |
| `economy` | float | `runs_conceded * 6 / balls_bowled`; `NULL` when balls = 0 |
| `bowling_strike_rate` | float | `balls_bowled / wickets`; `NULL` when wickets = 0 |
| `bowling_average` | float | `runs_conceded / wickets`; `NULL` when wickets = 0 |
| `is_suspicious` | bool | Validation flag (e.g. more overs than the format allows) |

---

## 2. PostgreSQL tables

| Table | Grain | Keys and constraints |
| --- | --- | --- |
| `teams` | one side | `team_id` PK · `team_address` UQ NN · `team_name` UQ NN · `country` |
| `players` | one player | `player_id` PK · `player_address` UQ NN · `player_name` NN · `batting_style`, `bowling_style` (nullable, not published) |
| `matches` | one match | `match_id` PK · `match_key` UQ NN · `match_date` NN · `format` NN · `team1_id`, `team2_id` FK NN · `toss_winner_id`, `winner_team_id` FK · CHECK distinct teams · CHECK status enum · CHECK `margin_wickets BETWEEN 0 AND 10` |
| `match_innings` | one innings | `innings_id` PK · `match_id` FK NN · `(match_id, innings_number)` UQ · `batting_team_id` FK NN · `bowling_team_id` FK · CHECK `total_wickets BETWEEN 0 AND 10` · CHECK `total_runs >= 0` · ON DELETE CASCADE |
| `batting_performance` | batter × innings | `performance_id` PK · `(match_id, innings_number, player_id)` UQ · `match_id`, `player_id`, `team_id` FK NN · CHECK `runs >= 0` · CHECK `4*fours + 6*sixes <= runs` · composite FK `(match_id, innings_number)` → `match_innings` |
| `bowling_performance` | bowler × innings | `performance_id` PK · same unique key · CHECK `balls_bowled >= 0` and `<= 600` · CHECK `wickets BETWEEN 0 AND 10` · composite FK to `match_innings` |
| `pipeline_runs` | one pipeline execution | `run_id` PK · `source` · `started_at` · `finished_at` · `status` enum · row counts |
| `load_audit` | one row per table per run | `audit_id` PK · `run_id` FK · `table_name` · `rows_loaded` |

**Indexes:** every foreign key column, plus `matches(match_date)`, `matches(format)`,
`matches(season)`, `matches(venue)`.

**Mapping from CSV to table**

| CSV column | Database column |
| --- | --- |
| `team1_address` / `team2_address` | `team1_id` / `team2_id` (resolved through `teams`) |
| `toss_winner_name` / `winner_name` | `toss_winner_id` / `winner_team_id` (resolved by `teams.team_name`) |
| `match_key` (batting/bowling/innings) | `match_id` (resolved through `matches`) |
| `player_address` | `player_id` (resolved through `players`) |
| `team_address` (batting/bowling) | `team_id` |
| `is_suspicious` | not loaded — it is a review flag, not warehouse data |
