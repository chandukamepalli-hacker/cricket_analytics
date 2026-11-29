-- ===========================================================================
--  BUSINESS ANALYSIS - sql/business_queries.sql
-- ===========================================================================
--  Every query below follows the same documentation pattern:
--
--    QUERY n      : short title
--    QUESTION     : the business problem in plain words
--    CONCEPTS     : the SQL taught in class that the query demonstrates
--    OUTPUT       : the columns the result returns
--    READING IT   : how to read the result (no result is invented here - the
--                   numbers depend on the data you loaded)
--    INSIGHT      : what the answer means for a cricket analyst
--
--  Run one query at a time in psql / DBeaver, or run them all with:
--      python -m src.pipeline --run-queries --skip-extract
--  Tables: teams, players, matches, match_innings, batting_performance,
--          bowling_performance.
-- ===========================================================================


-- ==== QUERY 1: Top 10 batsmen by total runs
-- QUESTION  : Which batters scored the most runs in the loaded window?
-- CONCEPTS  : INNER JOIN, GROUP BY, SUM, COUNT(DISTINCT), ORDER BY, LIMIT
-- OUTPUT    : player_name, innings, matches, total_runs, balls_faced, overall_strike_rate
-- READING IT: One row per player, ordered by total_runs descending; overall_strike_rate is
--             career runs per 100 balls across the whole window, not an average of match strike rates.
-- INSIGHT   : This is the headline run-scorer table a selector or analyst starts from. It answers
--             "who is accumulating runs" but deliberately says nothing about consistency - that is
--             Query 9's job, because a player with two huge scores can top this list and still be unreliable.
SELECT
    p.player_name,
    COUNT(*)                                  AS innings,
    COUNT(DISTINCT bp.match_id)               AS matches,
    SUM(bp.runs)                              AS total_runs,
    SUM(bp.balls_faced)                       AS balls_faced,
    ROUND(100.0 * SUM(bp.runs) / NULLIF(SUM(bp.balls_faced), 0), 2) AS overall_strike_rate
FROM batting_performance bp
JOIN players p ON p.player_id = bp.player_id
WHERE bp.is_super_over = FALSE
GROUP BY p.player_id, p.player_name
ORDER BY total_runs DESC, overall_strike_rate DESC
LIMIT 10;


-- ==== QUERY 2: Top wicket-taking bowlers
-- QUESTION  : Who took the most wickets, and at what cost?
-- CONCEPTS  : JOIN, GROUP BY, SUM, aggregate functions, ORDER BY, LIMIT
-- OUTPUT    : player_name, innings, balls_bowled, wickets, runs_conceded, economy, bowling_average
-- READING IT: balls_bowled is a real ball count (4.5 overs = 29 balls). economy = runs conceded per
--             over, computed from balls; bowling_average = runs conceded per wicket, NULL for a bowler
--             with no wickets.
-- INSIGHT   : Wickets alone reward volume. Reading economy next to the wicket count separates a
--             strike bowler who is expensive from a bowler who builds pressure and takes wickets cheaply.
SELECT
    p.player_name,
    COUNT(*)                       AS innings,
    SUM(bp.balls_bowled)           AS balls_bowled,
    SUM(bp.wickets)                AS wickets,
    SUM(bp.runs_conceded)          AS runs_conceded,
    ROUND(6.0 * SUM(bp.runs_conceded) / NULLIF(SUM(bp.balls_bowled), 0), 2) AS economy,
    ROUND(1.0 * SUM(bp.runs_conceded) / NULLIF(SUM(bp.wickets), 0), 2)      AS bowling_average
FROM bowling_performance bp
JOIN players p ON p.player_id = bp.player_id
WHERE bp.is_super_over = FALSE
GROUP BY p.player_id, p.player_name
ORDER BY wickets DESC, economy ASC
LIMIT 10;


-- ==== QUERY 3: Team win percentage
-- QUESTION  : How often does each team win, once ties and no-results are handled honestly?
-- CONCEPTS  : CTE, UNION ALL, JOIN, GROUP BY, aggregate functions, CASE, NULLIF
-- OUTPUT    : team_name, matches_played, wins, losses, ties, no_result, win_pct
-- READING IT: Each match contributes two rows (one per side) through the CTE. win_pct divides wins by
--             *decided* matches only (completed + tied), so abandoned games never inflate or deflate it.
-- INSIGHT   : A naive "wins / matches" hides abandoned matches and overstates or understates a side.
--             This version keeps ties and no-results visible as separate columns, which is what a
--             league table actually needs.
WITH team_appearances AS (
    SELECT match_id, team1_id AS team_id FROM matches
    UNION ALL
    SELECT match_id, team2_id AS team_id FROM matches
),
team_results AS (
    SELECT
        ta.team_id,
        m.match_id,
        m.status,
        m.winner_team_id,
        CASE
            WHEN m.status = 'completed' AND m.winner_team_id = ta.team_id THEN 1 ELSE 0
        END AS won,
        CASE
            WHEN m.status = 'completed' AND m.winner_team_id IS NOT NULL
                 AND m.winner_team_id <> ta.team_id THEN 1 ELSE 0
        END AS lost,
        CASE WHEN m.status = 'tied' THEN 1 ELSE 0 END                          AS tied,
        CASE WHEN m.status IN ('no_result', 'abandoned') THEN 1 ELSE 0 END      AS no_result,
        CASE WHEN m.status IN ('completed', 'tied') THEN 1 ELSE 0 END           AS decided
    FROM team_appearances ta
    JOIN matches m ON m.match_id = ta.match_id
)
SELECT
    t.team_name,
    COUNT(*)          AS matches_played,
    SUM(r.won)        AS wins,
    SUM(r.lost)       AS losses,
    SUM(r.tied)       AS ties,
    SUM(r.no_result)  AS no_result,
    ROUND(100.0 * SUM(r.won) / NULLIF(SUM(r.decided), 0), 2) AS win_pct
FROM team_results r
JOIN teams t ON t.team_id = r.team_id
GROUP BY t.team_id, t.team_name
ORDER BY win_pct DESC NULLS LAST, wins DESC;


-- ==== QUERY 4: Highest batting strike rates (minimum workload)
-- QUESTION  : Who scores fastest, among batters who have faced enough balls to matter?
-- CONCEPTS  : GROUP BY, SUM, HAVING, ORDER BY, LIMIT
-- OUTPUT    : player_name, innings, balls_faced, runs, strike_rate
-- READING IT: HAVING filters *after* aggregation, so a batter with 12 runs off 6 balls cannot top the
--             list. Change the threshold to suit the size of your dataset.
-- INSIGHT   : Strike rate without a workload filter is noise. With the filter it identifies the
--             hitters a team can build a tempo around, and the gap to the next row shows how special
--             the leader really is.
SELECT
    p.player_name,
    COUNT(*)            AS innings,
    SUM(bp.balls_faced) AS balls_faced,
    SUM(bp.runs)        AS runs,
    ROUND(100.0 * SUM(bp.runs) / NULLIF(SUM(bp.balls_faced), 0), 2) AS strike_rate
FROM batting_performance bp
JOIN players p ON p.player_id = bp.player_id
WHERE bp.is_super_over = FALSE
  AND bp.balls_faced IS NOT NULL
GROUP BY p.player_id, p.player_name
HAVING SUM(bp.balls_faced) >= 100
ORDER BY strike_rate DESC
LIMIT 10;


-- ==== QUERY 5: Player ranking by total runs
-- QUESTION  : Where does every batter sit in the run-scoring table?
-- CONCEPTS  : CTE, RANK(), ORDER BY inside the window, subquery filter
-- OUTPUT    : rank_position, player_name, total_runs, innings, runs_per_innings
-- READING IT: RANK() gives tied totals the same rank and then skips, which is the correct behaviour for
--             a leaderboard. The outer query keeps only the top 20 rows.
-- INSIGHT   : Ranking is what a "player of the tournament" conversation needs, and runs_per_innings
--             next to the rank shows whether the position comes from volume of innings or from quality.
WITH player_totals AS (
    SELECT
        p.player_id,
        p.player_name,
        SUM(bp.runs)        AS total_runs,
        COUNT(*)            AS innings,
        SUM(bp.balls_faced) AS balls_faced
    FROM batting_performance bp
    JOIN players p ON p.player_id = bp.player_id
    WHERE bp.is_super_over = FALSE
    GROUP BY p.player_id, p.player_name
),
ranked AS (
    SELECT
        RANK() OVER (ORDER BY total_runs DESC) AS rank_position,
        player_name,
        total_runs,
        innings,
        ROUND(1.0 * total_runs / NULLIF(innings, 0), 2) AS runs_per_innings
    FROM player_totals
)
SELECT *
FROM ranked
WHERE rank_position <= 20
ORDER BY rank_position;


-- ==== QUERY 6: Top 3 batsmen per team
-- QUESTION  : Who are the three highest run-scorers inside each team?
-- CONCEPTS  : window functions, PARTITION BY, RANK(), CTE, JOIN
-- OUTPUT    : team_name, player_name, total_runs, team_rank
-- READING IT: The window restarts for every team_id, so each side gets its own 1..n ranking.
-- INSIGHT   : This is a per-group "top N" - the classic question that plain GROUP BY cannot answer,
--             and the basis of a squad-depth analysis: a team whose third-highest scorer is far behind
--             its first depends heavily on one or two batters.
WITH team_batting AS (
    SELECT
        bp.team_id,
        bp.player_id,
        SUM(bp.runs) AS total_runs
    FROM batting_performance bp
    WHERE bp.is_super_over = FALSE
    GROUP BY bp.team_id, bp.player_id
),
ranked AS (
    SELECT
        tb.team_id,
        p.player_name,
        tb.total_runs,
        RANK() OVER (PARTITION BY tb.team_id ORDER BY tb.total_runs DESC) AS team_rank
    FROM team_batting tb
    JOIN players p ON p.player_id = tb.player_id
)
SELECT
    t.team_name,
    r.player_name,
    r.total_runs,
    r.team_rank
FROM ranked r
JOIN teams t ON t.team_id = r.team_id
WHERE r.team_rank <= 3
ORDER BY t.team_name, r.team_rank;


-- ==== QUERY 7: Venue scoring analysis
-- QUESTION  : Which grounds produce runs, and does batting first there actually help?
-- CONCEPTS  : JOIN, GROUP BY, AVG, MAX, COUNT(DISTINCT), CASE, subquery
-- OUTPUT    : venue, matches, innings, avg_innings_score, highest_innings, avg_first_innings,
--             wins_batting_first, wins_chasing
-- READING IT: One row per ground. avg_first_innings only averages innings_number = 1, so it is not
--             polluted by chases that were cut short. The two win columns come from comparing the
--             winner with the side that batted first.
-- INSIGHT   : A ground with a high average first-innings score and few chasing wins is a
--             bat-first venue - exactly the kind of pattern a captain uses at the toss.
WITH first_innings AS (
    SELECT
        mi.match_id,
        mi.batting_team_id AS first_batting_team_id,
        mi.total_runs      AS first_innings_runs
    FROM match_innings mi
    WHERE mi.innings_number = 1
      AND mi.is_super_over = FALSE
),
-- Scoring is aggregated at innings grain, one row per ground.
scoring_by_venue AS (
    SELECT
        m.venue,
        COUNT(DISTINCT m.match_id) AS matches,
        COUNT(*)                   AS innings,
        ROUND(AVG(mi.total_runs), 2) AS avg_innings_score,
        MAX(mi.total_runs)         AS highest_innings
    FROM matches m
    JOIN match_innings mi ON mi.match_id = m.match_id AND mi.is_super_over = FALSE
    GROUP BY m.venue
),
-- Outcomes are aggregated at match grain, so an innings join can never multiply the counts.
results_by_venue AS (
    SELECT
        m.venue,
        ROUND(AVG(fi.first_innings_runs), 2) AS avg_first_innings,
        COUNT(*) FILTER (WHERE m.status = 'completed'
                           AND m.winner_team_id = fi.first_batting_team_id)      AS wins_batting_first,
        COUNT(*) FILTER (WHERE m.status = 'completed'
                           AND m.winner_team_id IS NOT NULL
                           AND m.winner_team_id <> fi.first_batting_team_id)     AS wins_chasing
    FROM matches m
    JOIN first_innings fi ON fi.match_id = m.match_id
    GROUP BY m.venue
)
SELECT
    s.venue,
    s.matches,
    s.innings,
    s.avg_innings_score,
    s.highest_innings,
    r.avg_first_innings,
    r.wins_batting_first,
    r.wins_chasing
FROM scoring_by_venue s
LEFT JOIN results_by_venue r ON r.venue = s.venue
WHERE s.innings >= 2
ORDER BY s.avg_innings_score DESC NULLS LAST;


-- ==== QUERY 8: Team performance by season
-- QUESTION  : Is a team improving or declining across seasons?
-- CONCEPTS  : GROUP BY, CASE, COUNT with FILTER, NULLIF, ORDER BY
-- OUTPUT    : season, team_name, matches, wins, losses, no_result, win_pct
-- READING IT: Same win-percentage logic as Query 3 but grouped by season as well, so the same side can
--             be compared with itself over time.
-- INSIGHT   : Trend questions ("did the change of captain help?") need the same metric at a finer
--             grain. Splitting by season turns one number into a story.
WITH team_appearances AS (
    SELECT match_id, season, team1_id AS team_id FROM matches
    UNION ALL
    SELECT match_id, season, team2_id AS team_id FROM matches
)
SELECT
    COALESCE(ta.season, 'unknown') AS season,
    t.team_name,
    COUNT(*) AS matches,
    COUNT(*) FILTER (WHERE m.status = 'completed' AND m.winner_team_id = ta.team_id) AS wins,
    COUNT(*) FILTER (WHERE m.status = 'completed' AND m.winner_team_id IS NOT NULL
                       AND m.winner_team_id <> ta.team_id)                          AS losses,
    COUNT(*) FILTER (WHERE m.status IN ('no_result', 'abandoned', 'tied'))           AS no_result,
    ROUND(
        100.0 * COUNT(*) FILTER (WHERE m.status = 'completed' AND m.winner_team_id = ta.team_id)
        / NULLIF(COUNT(*) FILTER (WHERE m.status IN ('completed', 'tied')), 0), 2)   AS win_pct
FROM team_appearances ta
JOIN matches m ON m.match_id = ta.match_id
JOIN teams t ON t.team_id = ta.team_id
GROUP BY COALESCE(ta.season, 'unknown'), t.team_id, t.team_name
ORDER BY season, win_pct DESC NULLS LAST;


-- ==== QUERY 9: Batting consistency analysis
-- QUESTION  : Who scores reliably, rather than in one or two big innings?
-- CONCEPTS  : JOIN, GROUP BY, AVG, STDDEV_POP, HAVING, arithmetic in ORDER BY
-- OUTPUT    : player_name, innings, total_runs, avg_runs, best_score, scores_over_30, variation_pct
-- READING IT: variation_pct is the coefficient of variation (standard deviation / average * 100).
--             Lower means more predictable. It needs at least five innings to be meaningful, hence HAVING.
-- INSIGHT   : Average alone rewards one huge innings. Average together with variation separates a
--             consistent accumulator from a volatile match-winner - a distinction selectors argue about
--             every season.
SELECT
    p.player_name,
    COUNT(*)                        AS innings,
    SUM(bp.runs)                    AS total_runs,
    ROUND(AVG(bp.runs), 2)          AS avg_runs,
    MAX(bp.runs)                    AS best_score,
    COUNT(*) FILTER (WHERE bp.runs >= 30) AS scores_over_30,
    ROUND(100.0 * STDDEV_POP(bp.runs) / NULLIF(AVG(bp.runs), 0), 2) AS variation_pct
FROM batting_performance bp
JOIN players p ON p.player_id = bp.player_id
WHERE bp.is_super_over = FALSE
GROUP BY p.player_id, p.player_name
HAVING COUNT(*) >= 5
ORDER BY variation_pct ASC NULLS LAST, avg_runs DESC;


-- ==== QUERY 10: Bowling economy ranking (zero-over safe)
-- QUESTION  : Who concedes the fewest runs per over, among bowlers with a real workload?
-- CONCEPTS  : JOIN, GROUP BY, HAVING, NULLIF, aggregate functions, ORDER BY
-- OUTPUT    : player_name, innings, balls_bowled, overs, runs_conceded, wickets, economy
-- READING IT: economy is computed as 6 * runs / balls. NULLIF(..., 0) prevents a division by zero for a
--             bowler who appears without bowling a legal ball, and HAVING removes the tiny samples.
-- INSIGHT   : Economy is the pressure metric: it explains why a bowler with fewer wickets can still be
--             the more valuable one in a low-scoring game.
SELECT
    p.player_name,
    COUNT(*)                                    AS innings,
    SUM(bp.balls_bowled)                        AS balls_bowled,
    ROUND(SUM(bp.balls_bowled) / 6.0, 2)        AS overs,
    SUM(bp.runs_conceded)                       AS runs_conceded,
    SUM(bp.wickets)                             AS wickets,
    ROUND(6.0 * SUM(bp.runs_conceded) / NULLIF(SUM(bp.balls_bowled), 0), 2) AS economy
FROM bowling_performance bp
JOIN players p ON p.player_id = bp.player_id
WHERE bp.is_super_over = FALSE
GROUP BY p.player_id, p.player_name
HAVING SUM(bp.balls_bowled) >= 60
ORDER BY economy ASC;


-- ==== QUERY 11: Toss decision analysis
-- QUESTION  : Do captains who choose to field win more often than captains who choose to bat?
-- CONCEPTS  : CASE, COUNT with FILTER, GROUP BY, NULLIF, LEFT JOIN
-- OUTPUT    : toss_decision, matches, toss_winner_won, win_pct_after_winning_toss
-- READING IT: toss_winner_won counts matches where the side that won the toss also won the game.
-- INSIGHT   : A high win rate for "field" supports the modern chasing preference; a low one suggests
--             the ground or the format rewards defending. It is a one-line check of a widely repeated
--             piece of cricket folklore.
SELECT
    COALESCE(m.toss_decision, 'unknown') AS toss_decision,
    COUNT(*) AS matches,
    COUNT(*) FILTER (WHERE m.winner_team_id = m.toss_winner_id) AS toss_winner_won,
    ROUND(100.0 * COUNT(*) FILTER (WHERE m.winner_team_id = m.toss_winner_id)
          / NULLIF(COUNT(*) FILTER (WHERE m.status = 'completed'), 0), 2) AS win_pct_after_winning_toss
FROM matches m
WHERE m.toss_decision IS NOT NULL
GROUP BY COALESCE(m.toss_decision, 'unknown')
ORDER BY matches DESC;


-- ==== QUERY 12: Batting first vs chasing
-- QUESTION  : In this dataset, is it better to set a total or to chase one?
-- CONCEPTS  : CTE, JOIN, CASE, COUNT with FILTER, NULLIF, ORDER BY
-- OUTPUT    : role, matches, wins, win_pct
-- READING IT: Every completed match is classified twice - once for the side batting first, once for the
--             chasing side - using the innings 1 batting team as the definition of "batting first".
-- INSIGHT   : This is the cleanest single-number answer to the toss debate, and it is derived from
--             innings data rather than from assumptions about who batted when.
WITH first_innings AS (
    SELECT match_id, batting_team_id AS first_batting_team_id
    FROM match_innings
    WHERE innings_number = 1 AND is_super_over = FALSE
),
classified AS (
    SELECT
        m.match_id,
        m.status,
        m.winner_team_id,
        fi.first_batting_team_id
    FROM matches m
    JOIN first_innings fi ON fi.match_id = m.match_id
    WHERE m.status = 'completed'
)
SELECT 'batting first' AS role,
       COUNT(*) AS matches,
       COUNT(*) FILTER (WHERE winner_team_id = first_batting_team_id) AS wins,
       ROUND(100.0 * COUNT(*) FILTER (WHERE winner_team_id = first_batting_team_id) / NULLIF(COUNT(*), 0), 2) AS win_pct
FROM classified
UNION ALL
SELECT 'chasing' AS role,
       COUNT(*) AS matches,
       COUNT(*) FILTER (WHERE winner_team_id IS NOT NULL AND winner_team_id <> first_batting_team_id) AS wins,
       ROUND(100.0 * COUNT(*) FILTER (WHERE winner_team_id IS NOT NULL AND winner_team_id <> first_batting_team_id) / NULLIF(COUNT(*), 0), 2) AS win_pct
FROM classified;
