-- 1. DATABASE SCHEMA --

-- ===========================================================================
--  Cricket Match & Player Performance Analytics - PostgreSQL schema
-- ===========================================================================
--  Design notes
--  ------------
--  * 6 tables, third normal form: teams, players, matches, match_innings,
--    batting_performance, bowling_performance.
--  * Every dimension uses a surrogate SERIAL primary key plus a UNIQUE natural
--    key (the API address, e.g. 'sri-lanka' / 'p-nissanka').  The natural key is
--    what makes the load idempotent: a rerun matches on it instead of appending.
--  * Relationships
--        teams 1 --- N matches (team1_id, team2_id, toss_winner_id, winner_team_id)
--        matches 1 --- N match_innings 1 --- N batting_performance
--                                      1 --- N bowling_performance
--        players 1 --- N batting_performance / bowling_performance
--        teams 1 --- N batting_performance / bowling_performance
--  * CHECK constraints encode cricket rules (non-negative runs, <= 10 wickets,
--    4*fours + 6*sixes <= runs) so impossible data cannot enter the warehouse
--    even if the Python validation is bypassed.
--  * CREATE TABLE IF NOT EXISTS keeps reruns safe.  The teardown block at the
--    bottom is commented out on purpose: drop the objects yourself when you
--    really want a clean rebuild.
-- ===========================================================================

-- ---------------------------------------------------------------------------
-- Dimension: teams
-- ---------------------------------------------------------------------------

SELECT current_database();

SELECT table_name
FROM information_schema.tables
WHERE table_schema = 'public'
ORDER BY table_name;


CREATE TABLE IF NOT EXISTS teams (
    team_id       SERIAL PRIMARY KEY,
    team_address  TEXT NOT NULL UNIQUE,          -- natural key from the API, e.g. 'sri-lanka'
    team_name     TEXT NOT NULL UNIQUE,          -- standardised display name, e.g. 'Sri Lanka'
    country       TEXT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

COMMENT ON TABLE  teams IS 'One row per side. team_address is the stable API key, team_name the standardised label used in every report.';
COMMENT ON COLUMN teams.team_address IS 'Slug used by the Cricket Database API, canonicalised by TEAM_ADDRESS_ALIASES.';

-- ---------------------------------------------------------------------------
-- Dimension: players
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS players (
    player_id       SERIAL PRIMARY KEY,
    player_address  TEXT NOT NULL UNIQUE,        -- e.g. 'p-nissanka'
    player_name     TEXT NOT NULL,               -- standardised display name
    batting_style   TEXT,                        -- not exposed by the scorecard endpoint
    bowling_style   TEXT,                        -- not exposed by the scorecard endpoint
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

COMMENT ON TABLE players IS 'One row per player. batting_style/bowling_style stay NULL because the selected endpoints do not publish them.';

-- ---------------------------------------------------------------------------
-- Fact-ish grain: matches
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS matches (
    match_id        SERIAL PRIMARY KEY,
    match_key       TEXT NOT NULL UNIQUE,        -- API address, e.g. '2026-09-17-sri-lanka-v-england'
    match_date      DATE NOT NULL,
    competition     TEXT,
    season          TEXT,
    format          TEXT NOT NULL,               -- test | odi | t20i | t20 | one-day | multi-day
    gender          TEXT,
    coverage        TEXT,                        -- full | scorecard | totals | result_only
    venue           TEXT,
    venue_city      TEXT,
    team1_id        INTEGER NOT NULL REFERENCES teams (team_id) ON UPDATE CASCADE,
    team2_id        INTEGER NOT NULL REFERENCES teams (team_id) ON UPDATE CASCADE,
    toss_winner_id  INTEGER REFERENCES teams (team_id) ON UPDATE CASCADE,
    toss_decision   TEXT CHECK (toss_decision IN ('bat', 'field')),
    winner_team_id  INTEGER REFERENCES teams (team_id) ON UPDATE CASCADE,
    status          TEXT NOT NULL DEFAULT 'unknown'
                    CHECK (status IN ('completed', 'tied', 'draw', 'no_result', 'abandoned', 'unknown')),
    result_text     TEXT,                        -- the API's own sentence, kept for traceability
    margin_runs     INTEGER CHECK (margin_runs >= 0),
    margin_wickets  INTEGER CHECK (margin_wickets BETWEEN 0 AND 10),
    margin_type     TEXT,                        -- runs | wickets | innings | unknown
    loaded_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT matches_distinct_teams CHECK (team1_id <> team2_id)
);

COMMENT ON TABLE matches IS 'One row per match: teams, toss, venue, parsed winner/margin and a status that separates ties and no-results from wins.';

CREATE INDEX IF NOT EXISTS idx_matches_date        ON matches (match_date);
CREATE INDEX IF NOT EXISTS idx_matches_format      ON matches (format);
CREATE INDEX IF NOT EXISTS idx_matches_season      ON matches (season);
CREATE INDEX IF NOT EXISTS idx_matches_venue       ON matches (venue);
CREATE INDEX IF NOT EXISTS idx_matches_team1       ON matches (team1_id);
CREATE INDEX IF NOT EXISTS idx_matches_team2       ON matches (team2_id);
CREATE INDEX IF NOT EXISTS idx_matches_winner      ON matches (winner_team_id);

-- ---------------------------------------------------------------------------
-- Innings totals
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS match_innings (
    innings_id        SERIAL PRIMARY KEY,
    match_id          INTEGER NOT NULL REFERENCES matches (match_id) ON DELETE CASCADE,
    innings_number    SMALLINT NOT NULL CHECK (innings_number BETWEEN 1 AND 4),  -- 3-4 = super over
    batting_team_id   INTEGER NOT NULL REFERENCES teams (team_id) ON UPDATE CASCADE,
    bowling_team_id   INTEGER REFERENCES teams (team_id) ON UPDATE CASCADE,
    total_runs        INTEGER NOT NULL CHECK (total_runs >= 0),
    total_wickets     SMALLINT CHECK (total_wickets BETWEEN 0 AND 10),
    total_balls       INTEGER CHECK (total_balls >= 0),
    overs_display     NUMERIC(5, 1),             -- cricket notation, 4.5 = 4 overs 5 balls
    extras            INTEGER CHECK (extras >= 0),
    run_rate          NUMERIC(6, 2) CHECK (run_rate >= 0),
    is_super_over     BOOLEAN NOT NULL DEFAULT FALSE,
    UNIQUE (match_id, innings_number)
);

COMMENT ON TABLE match_innings IS 'One row per innings. total_balls is authoritative; overs_display is only a readable rendering of it.';
CREATE INDEX IF NOT EXISTS idx_innings_match  ON match_innings (match_id);
CREATE INDEX IF NOT EXISTS idx_innings_bat    ON match_innings (batting_team_id);

-- ---------------------------------------------------------------------------
-- Batting performance
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS batting_performance (
    performance_id   SERIAL PRIMARY KEY,
    match_id         INTEGER NOT NULL REFERENCES matches (match_id) ON DELETE CASCADE,
    innings_number   SMALLINT NOT NULL CHECK (innings_number BETWEEN 1 AND 4),
    player_id        INTEGER NOT NULL REFERENCES players (player_id) ON UPDATE CASCADE,
    team_id          INTEGER NOT NULL REFERENCES teams (team_id) ON UPDATE CASCADE,
    batting_position SMALLINT CHECK (batting_position >= 1),
    runs             INTEGER NOT NULL CHECK (runs >= 0),
    balls_faced      INTEGER CHECK (balls_faced >= 0),
    fours            SMALLINT NOT NULL DEFAULT 0 CHECK (fours >= 0),
    sixes            SMALLINT NOT NULL DEFAULT 0 CHECK (sixes >= 0),
    dismissal        TEXT,
    is_not_out       BOOLEAN NOT NULL DEFAULT FALSE,
    strike_rate      NUMERIC(7, 2) CHECK (strike_rate >= 0),   -- runs / balls * 100
    boundary_runs    INTEGER CHECK (boundary_runs >= 0),       -- 4*fours + 6*sixes
    boundary_pct     NUMERIC(6, 2),                            -- boundary_runs / runs * 100
    is_super_over    BOOLEAN NOT NULL DEFAULT FALSE,
    UNIQUE (match_id, innings_number, player_id),
    CONSTRAINT batting_boundaries_within_runs CHECK (4 * fours + 6 * sixes <= runs),
    FOREIGN KEY (match_id, innings_number)
        REFERENCES match_innings (match_id, innings_number) ON DELETE CASCADE
);

COMMENT ON TABLE batting_performance IS 'One row per batter per innings. strike_rate is stored so queries do not recompute it inconsistently.';
CREATE INDEX IF NOT EXISTS idx_batting_match  ON batting_performance (match_id);
CREATE INDEX IF NOT EXISTS idx_batting_player ON batting_performance (player_id);
CREATE INDEX IF NOT EXISTS idx_batting_team   ON batting_performance (team_id);

-- ---------------------------------------------------------------------------
-- Bowling performance
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS bowling_performance (
    performance_id        SERIAL PRIMARY KEY,
    match_id              INTEGER NOT NULL REFERENCES matches (match_id) ON DELETE CASCADE,
    innings_number        SMALLINT NOT NULL CHECK (innings_number BETWEEN 1 AND 4),
    player_id             INTEGER NOT NULL REFERENCES players (player_id) ON UPDATE CASCADE,
    team_id               INTEGER NOT NULL REFERENCES teams (team_id) ON UPDATE CASCADE,
    balls_bowled          INTEGER NOT NULL CHECK (balls_bowled >= 0),
    overs_display         NUMERIC(5, 1),
    maidens               SMALLINT NOT NULL DEFAULT 0 CHECK (maidens >= 0),
    runs_conceded         INTEGER NOT NULL CHECK (runs_conceded >= 0),
    wickets               SMALLINT NOT NULL DEFAULT 0 CHECK (wickets BETWEEN 0 AND 10),
    economy               NUMERIC(6, 2) CHECK (economy >= 0),          -- runs_conceded * 6 / balls_bowled
    bowling_strike_rate   NUMERIC(7, 2),                              -- balls_bowled / wickets
    bowling_average       NUMERIC(7, 2),                              -- runs_conceded / wickets
    is_super_over         BOOLEAN NOT NULL DEFAULT FALSE,
    UNIQUE (match_id, innings_number, player_id),
    CONSTRAINT bowling_balls_sane CHECK (balls_bowled <= 600),
    FOREIGN KEY (match_id, innings_number)
        REFERENCES match_innings (match_id, innings_number) ON DELETE CASCADE
);

COMMENT ON TABLE bowling_performance IS 'One row per bowler per innings. All rates are computed from balls_bowled, never from the decimal overs figure.';
CREATE INDEX IF NOT EXISTS idx_bowling_match  ON bowling_performance (match_id);
CREATE INDEX IF NOT EXISTS idx_bowling_player ON bowling_performance (player_id);
CREATE INDEX IF NOT EXISTS idx_bowling_team   ON bowling_performance (team_id);

-- ---------------------------------------------------------------------------
-- Audit tables: prove that a run happened and what it loaded
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS pipeline_runs (
    run_id        TEXT PRIMARY KEY,              -- e.g. 20261129_103012
    source        TEXT NOT NULL,                 -- api | sample
    started_at    TIMESTAMPTZ NOT NULL,
    finished_at   TIMESTAMPTZ,
    status        TEXT NOT NULL DEFAULT 'running'
                  CHECK (status IN ('running', 'success', 'failed')),
    matches       INTEGER DEFAULT 0,
    innings       INTEGER DEFAULT 0,
    batting_rows  INTEGER DEFAULT 0,
    bowling_rows  INTEGER DEFAULT 0,
    note          TEXT
);

CREATE TABLE IF NOT EXISTS load_audit (
    audit_id     SERIAL PRIMARY KEY,
    run_id       TEXT NOT NULL REFERENCES pipeline_runs (run_id) ON DELETE CASCADE,
    table_name   TEXT NOT NULL,
    rows_loaded  INTEGER NOT NULL,
    loaded_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

COMMENT ON TABLE pipeline_runs IS 'One row per pipeline execution: makes reruns and incremental loads auditable.';

-- ===========================================================================
--  Teardown (only when you really want a clean rebuild)
-- ===========================================================================
-- DROP TABLE IF EXISTS load_audit, pipeline_runs, bowling_performance,
--     batting_performance, match_innings, matches, players, teams CASCADE;


-- 2. ANALYTICS QUERIES --


-- ============================================================
-- PROJECT: CRICKET ANALYTICS ETL PIPELINE
-- DATABASE: PostgreSQL
-- PURPOSE: Cricket match, batting, bowling and team analytics
-- DATA SOURCE: Cricket Database API
-- ============================================================

-- This file contains analytical SQL queries developed after
-- extracting, transforming, validating and loading cricket data
-- into PostgreSQL.
--
-- Dataset: 12 matches
-- Teams: 11
-- Database: cricket_analytics
--
-- Analysis categories:
-- 1. Batting performance
-- 2. Bowling performance
-- 3. Team statistics
-- 4. Match outcomes
-- 5. Toss analysis
-- 6. Venue analysis
-- 7. Scoring patterns
-- 8. Data validation
--
-- NOTE:
-- Statistics represent the currently loaded dataset only.
-- They should not be interpreted as full-season or career records.


-- ============================================================

-- ============================================================
-- 2.ANALYTICS QUERIES
-- ============================================================

-- 1. Batting Performance Leaderboard
SELECT p.player_name, SUM(b.runs) AS total_runs
FROM batting_performance b
JOIN players p ON b.player_id = p.player_id
WHERE b.is_super_over = FALSE
GROUP BY p.player_id, p.player_name
ORDER BY total_runs DESC
LIMIT 10;


-- 2. Batting Efficiency Benchmarking
SELECT p.player_name,
       SUM(b.runs) AS total_runs,
       ROUND(SUM(b.runs) * 100.0 /
       NULLIF(SUM(b.balls_faced), 0), 2) AS strike_rate
FROM batting_performance b
JOIN players p ON b.player_id = p.player_id
WHERE b.is_super_over = FALSE
GROUP BY p.player_id, p.player_name
HAVING SUM(b.balls_faced) >= 20
ORDER BY strike_rate DESC
LIMIT 10;


-- 3. Boundary Contribution Analysis
SELECT p.player_name,
       SUM(b.fours) AS total_fours,
       SUM(b.sixes) AS total_sixes,
       SUM(b.boundary_runs) AS boundary_runs,
       SUM(b.runs) AS total_runs
FROM batting_performance b
JOIN players p ON b.player_id = p.player_id
WHERE b.is_super_over = FALSE
GROUP BY p.player_id, p.player_name
ORDER BY boundary_runs DESC
LIMIT 10;


-- 4. Batting Consistency Analysis
SELECT p.player_name,
       COUNT(*) AS innings_played,
       ROUND(AVG(b.runs), 2) AS average_runs,
       ROUND(STDDEV_POP(b.runs), 2) AS runs_std_deviation
FROM batting_performance b
JOIN players p ON b.player_id = p.player_id
WHERE b.is_super_over = FALSE
GROUP BY p.player_id, p.player_name
HAVING COUNT(*) >= 2
ORDER BY runs_std_deviation ASC;


-- 5. Bowling Effectiveness Analysis
SELECT p.player_name,
       SUM(b.wickets) AS total_wickets,
       SUM(b.runs_conceded) AS runs_conceded,
       SUM(b.balls_bowled) AS balls_bowled
FROM bowling_performance b
JOIN players p ON b.player_id = p.player_id
GROUP BY p.player_id, p.player_name
ORDER BY total_wickets DESC
LIMIT 10;


-- 6. Bowling Economy Benchmarking
SELECT p.player_name,
       SUM(b.runs_conceded) AS runs_conceded,
       SUM(b.balls_bowled) AS balls_bowled,
       ROUND(SUM(b.runs_conceded) * 6.0 /
       NULLIF(SUM(b.balls_bowled), 0), 2) AS economy_rate
FROM bowling_performance b
JOIN players p ON b.player_id = p.player_id
GROUP BY p.player_id, p.player_name
HAVING SUM(b.balls_bowled) >= 12
ORDER BY economy_rate ASC
LIMIT 10;


-- 7. All-Rounder Performance Assessment
WITH batting AS (
    SELECT player_id, SUM(runs) AS total_runs
    FROM batting_performance
    WHERE is_super_over = FALSE
    GROUP BY player_id
),
bowling AS (
    SELECT player_id, SUM(wickets) AS total_wickets
    FROM bowling_performance
    GROUP BY player_id
)
SELECT p.player_name, bt.total_runs, bw.total_wickets
FROM players p
JOIN batting bt ON p.player_id = bt.player_id
JOIN bowling bw ON p.player_id = bw.player_id
WHERE bt.total_runs > 0 AND bw.total_wickets > 0
ORDER BY bt.total_runs DESC, bw.total_wickets DESC;


-- 8. Team Performance KPI Analysis
WITH team_matches AS (
    SELECT team1_id AS team_id, winner_team_id
    FROM matches
    WHERE status = 'completed'
    UNION ALL
    SELECT team2_id AS team_id, winner_team_id
    FROM matches
    WHERE status = 'completed'
)
SELECT t.team_name,
       COUNT(*) AS matches_played,
       COUNT(*) FILTER (
           WHERE tm.team_id = tm.winner_team_id
       ) AS matches_won,
       ROUND(
           COUNT(*) FILTER (
               WHERE tm.team_id = tm.winner_team_id
           ) * 100.0 / NULLIF(COUNT(*), 0), 2
       ) AS win_percentage
FROM team_matches tm
JOIN teams t ON tm.team_id = t.team_id
GROUP BY t.team_id, t.team_name
ORDER BY win_percentage DESC;


-- 9. Toss Impact Assessment
SELECT COUNT(*) AS total_matches,
       COUNT(*) FILTER (
           WHERE toss_winner_team_id = winner_team_id
       ) AS toss_winner_victories,
       COUNT(*) FILTER (
           WHERE toss_winner_team_id <> winner_team_id
       ) AS toss_winner_defeats,
       ROUND(
           COUNT(*) FILTER (
               WHERE toss_winner_team_id = winner_team_id
           ) * 100.0 / NULLIF(COUNT(*), 0), 2
       ) AS toss_win_conversion_percentage
FROM matches
WHERE status = 'completed'
  AND winner_team_id IS NOT NULL
  AND toss_winner_team_id IS NOT NULL;


-- 10. Chasing vs Defending Performance Analysis
WITH innings_results AS (
    SELECT m.match_id,
           m.winner_team_id,
           MAX(i.team_id) FILTER (
               WHERE i.innings_number = 1
           ) AS first_innings_team,
           MAX(i.team_id) FILTER (
               WHERE i.innings_number = 2
           ) AS second_innings_team
    FROM matches m
    JOIN match_innings i ON m.match_id = i.match_id
    WHERE m.status = 'completed'
      AND i.is_super_over = FALSE
    GROUP BY m.match_id, m.winner_team_id
)
SELECT CASE
           WHEN winner_team_id = second_innings_team
               THEN 'Chasing'
           WHEN winner_team_id = first_innings_team
               THEN 'Defending'
           ELSE 'Other / No result'
       END AS match_strategy,
       COUNT(*) AS matches_won
FROM innings_results
GROUP BY match_strategy
ORDER BY matches_won DESC;


-- 11. Venue Scoring Intelligence
SELECT m.venue,
       COUNT(DISTINCT m.match_id) AS matches_played,
       ROUND(AVG(i.total_runs), 2) AS average_innings_score,
       MAX(i.total_runs) AS highest_innings_score
FROM matches m
JOIN match_innings i ON m.match_id = i.match_id
WHERE m.status = 'completed'
  AND i.is_super_over = FALSE
GROUP BY m.venue
ORDER BY average_innings_score DESC;


-- 12. High-Scoring Venue Identification
SELECT m.venue,
       COUNT(*) AS innings_count,
       ROUND(AVG(i.total_runs), 2) AS average_score,
       MAX(i.total_runs) AS highest_score,
       COUNT(*) FILTER (
           WHERE i.total_runs >= 150
       ) AS high_scoring_innings
FROM matches m
JOIN match_innings i ON m.match_id = i.match_id
WHERE m.status = 'completed'
  AND i.is_super_over = FALSE
GROUP BY m.venue
HAVING COUNT(*) >= 2
ORDER BY high_scoring_innings DESC, average_score DESC;


-- 13. First Innings vs Second Innings Analysis
SELECT innings_number,
       COUNT(*) AS innings_count,
       ROUND(AVG(total_runs), 2) AS average_runs,
       MAX(total_runs) AS highest_score,
       ROUND(AVG(run_rate), 2) AS average_run_rate
FROM match_innings
WHERE is_super_over = FALSE
GROUP BY innings_number
ORDER BY innings_number;


-- 14. Team Batting Output Analysis
SELECT t.team_name,
       COUNT(DISTINCT i.match_id) AS matches_involved,
       SUM(i.total_runs) AS total_runs,
       ROUND(AVG(i.total_runs), 2) AS average_innings_score,
       MAX(i.total_runs) AS highest_innings_score
FROM match_innings i
JOIN teams t ON i.team_id = t.team_id
WHERE i.is_super_over = FALSE
GROUP BY t.team_id, t.team_name
ORDER BY total_runs DESC;


-- 15. Player Performance Ranking
WITH player_performance AS (
    SELECT p.player_id,
           p.player_name,
           SUM(b.runs) AS total_runs
    FROM batting_performance b
    JOIN players p ON b.player_id = p.player_id
    WHERE b.is_super_over = FALSE
    GROUP BY p.player_id, p.player_name
)
SELECT player_name,
       total_runs,
       RANK() OVER (
           ORDER BY total_runs DESC
       ) AS performance_rank
FROM player_performance
ORDER BY performance_rank;


-- ============================================================
-- 3. KEY BUSINESS ANALYSIS QUESTIONS
-- ============================================================

-- 1. Which players are the top run scorers? (Batting Performance Analysis)

-- 2. Which bowlers deliver the best wicket-taking performance? (Bowling Effectiveness Analysis)

-- 3. Which teams have the highest match-winning percentage? (Team Performance KPI Analysis)

-- 4. Does winning the toss provide a match-winning advantage? (Toss Impact Analysis)

-- 5. Are teams more successful when chasing or defending targets? (Match Strategy Analysis)

-- 6. Which venues provide the highest-scoring conditions? (Venue Performance Analysis)

-- 7. Which players contribute significantly through both batting and bowling? (All-Rounder Analysis)

-- 8. How do players rank based on their total batting performance? (Player Performance Ranking)