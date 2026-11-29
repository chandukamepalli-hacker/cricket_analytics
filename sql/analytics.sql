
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
-- SECTION 1: BATTING ANALYTICS
-- ============================================================

-- ANALYSIS 01: TOP 10 RUN SCORERS
-- Purpose: Identify the highest run-scoring players.

SELECT
    p.player_name,
    SUM(b.runs) AS total_runs,
    SUM(b.balls_faced) AS total_balls,
    SUM(b.fours) AS total_fours,
    SUM(b.sixes) AS total_sixes,
    ROUND(
        SUM(b.runs) * 100.0 / NULLIF(SUM(b.balls_faced), 0),
        2
    ) AS strike_rate,
    COUNT(*) AS innings_played
FROM batting_performance b
JOIN players p
    ON b.player_id = p.player_id
WHERE b.is_super_over = FALSE
GROUP BY p.player_id, p.player_name
ORDER BY total_runs DESC
LIMIT 10;


-- ANALYSIS 02: TOP BATTERS BY STRIKE RATE
-- Purpose: Identify aggressive batters who faced at least 20 balls.

SELECT
    p.player_name,
    SUM(b.runs) AS total_runs,
    SUM(b.balls_faced) AS total_balls,
    ROUND(
        SUM(b.runs) * 100.0 / NULLIF(SUM(b.balls_faced), 0),
        2
    ) AS strike_rate,
    SUM(b.fours) AS total_fours,
    SUM(b.sixes) AS total_sixes,
    COUNT(*) AS innings_played
FROM batting_performance b
JOIN players p
    ON b.player_id = p.player_id
WHERE b.is_super_over = FALSE
GROUP BY p.player_id, p.player_name
HAVING SUM(b.balls_faced) >= 20
ORDER BY strike_rate DESC
LIMIT 10;


-- ============================================================
-- SECTION 2: BOWLING ANALYTICS
-- ============================================================

-- ANALYSIS 03: TOP 10 BOWLERS BY WICKETS
-- Purpose: Identify bowlers with the most wickets.

SELECT
    p.player_name,
    t.team_name,
    SUM(b.wickets) AS total_wickets,
    SUM(b.runs_conceded) AS runs_conceded,
    SUM(b.balls_bowled) AS total_balls,
    COUNT(*) AS innings_bowled,
    ROUND(
        SUM(b.runs_conceded) * 6.0 /
        NULLIF(SUM(b.balls_bowled), 0),
        2
    ) AS economy_rate,
    ROUND(
        SUM(b.runs_conceded)::NUMERIC /
        NULLIF(SUM(b.wickets), 0),
        2
    ) AS bowling_average
FROM bowling_performance b
JOIN players p
    ON b.player_id = p.player_id
JOIN teams t
    ON b.team_id = t.team_id
WHERE b.is_super_over = FALSE
GROUP BY p.player_id, p.player_name, t.team_id, t.team_name
ORDER BY total_wickets DESC
LIMIT 10;


-- ============================================================
-- SECTION 3: TEAM PERFORMANCE ANALYTICS
-- ============================================================

-- ANALYSIS 04: TEAM PERFORMANCE SUMMARY
-- Purpose: Compare team totals, averages and scoring rates.

SELECT
    t.team_name,
    COUNT(*) AS innings_played,
    SUM(mi.total_runs) AS total_runs,
    ROUND(AVG(mi.total_runs), 2) AS average_score,
    MAX(mi.total_runs) AS highest_score,
    ROUND(AVG(mi.run_rate), 2) AS average_run_rate,
    SUM(mi.total_wickets) AS total_wickets
FROM match_innings mi
JOIN teams t
    ON mi.batting_team_id = t.team_id
WHERE mi.is_super_over = FALSE
GROUP BY t.team_id, t.team_name
ORDER BY total_runs DESC;


-- ============================================================
-- SECTION 4: DATA VALIDATION
-- ============================================================

-- ANALYSIS 05: RUN RATE VALIDATION
-- Purpose: Compare stored run rates with calculated run rates.

SELECT
    t.team_name,
    mi.match_id,
    mi.innings_number,
    mi.total_runs,
    mi.total_balls,
    mi.run_rate AS stored_run_rate,
    ROUND(
        mi.total_runs * 6.0 / NULLIF(mi.total_balls, 0),
        2
    ) AS calculated_run_rate
FROM match_innings mi
JOIN teams t
    ON mi.batting_team_id = t.team_id
WHERE mi.is_super_over = FALSE
ORDER BY mi.match_id, mi.innings_number;


-- ============================================================
-- SECTION 5: MATCH ANALYTICS
-- ============================================================

-- ANALYSIS 06: MATCH RESULTS AND WINNING TEAMS
-- Purpose: Display match results, teams, winners and margins.

SELECT
    m.match_id,
    m.match_date,
    t1.team_name AS team1,
    t2.team_name AS team2,
    tw.team_name AS winner,
    m.result_text,
    m.margin_runs,
    m.margin_wickets,
    m.margin_type
FROM matches m
JOIN teams t1
    ON m.team1_id = t1.team_id
JOIN teams t2
    ON m.team2_id = t2.team_id
LEFT JOIN teams tw
    ON m.winner_team_id = tw.team_id
WHERE m.status = 'completed'
ORDER BY m.match_date, m.match_id;


-- ANALYSIS 07: TOTAL WINS BY TEAM
-- Purpose: Rank teams based on matches won.

SELECT
    t.team_name,
    COUNT(*) AS total_wins
FROM matches m
JOIN teams t
    ON m.winner_team_id = t.team_id
WHERE m.status = 'completed'
GROUP BY t.team_id, t.team_name
ORDER BY total_wins DESC, t.team_name;


-- ANALYSIS 08: WINNING MARGIN TYPE
-- Purpose: Compare victories by runs and by wickets.

SELECT
    m.margin_type,
    COUNT(*) AS matches_won,
    ROUND(
        COUNT(*) * 100.0 /
        NULLIF(
            (
                SELECT COUNT(*)
                FROM matches
                WHERE status = 'completed'
                  AND margin_type IN ('runs', 'wickets')
            ),
            0
        ),
        2
    ) AS percentage
FROM matches m
WHERE m.status = 'completed'
  AND m.margin_type IN ('runs', 'wickets')
GROUP BY m.margin_type
ORDER BY matches_won DESC;


-- ============================================================
-- SECTION 6: WINNING MARGIN ANALYSIS
-- ============================================================

-- ANALYSIS 09: LARGEST WINNING MARGINS
-- Purpose: Identify largest victories by runs or wickets.
-- Note: Run margins and wicket margins are different measures.

SELECT
    m.match_id,
    m.match_date,
    t.team_name AS winner,
    m.margin_runs,
    m.margin_wickets,
    m.margin_type,
    m.result_text
FROM matches m
JOIN teams t
    ON m.winner_team_id = t.team_id
WHERE m.status = 'completed'
ORDER BY
    CASE
        WHEN m.margin_type = 'runs' THEN m.margin_runs
        ELSE NULL
    END DESC NULLS LAST,
    CASE
        WHEN m.margin_type = 'wickets' THEN m.margin_wickets
        ELSE NULL
    END DESC NULLS LAST;


-- ============================================================
-- SECTION 7: TOSS ANALYTICS
-- ============================================================

-- ANALYSIS 10: TOSS IMPACT ON MATCH RESULTS
-- Purpose: Determine how often the toss winner also won the match.

SELECT
    CASE
        WHEN m.toss_winner_id = m.winner_team_id
            THEN 'Toss Winner Won Match'
        ELSE 'Toss Winner Lost Match'
    END AS toss_outcome,
    COUNT(*) AS matches,
    ROUND(
        COUNT(*) * 100.0 /
        NULLIF(
            (
                SELECT COUNT(*)
                FROM matches
                WHERE status = 'completed'
                  AND toss_winner_id IS NOT NULL
                  AND winner_team_id IS NOT NULL
            ),
            0
        ),
        2
    ) AS percentage
FROM matches m
WHERE m.status = 'completed'
  AND m.toss_winner_id IS NOT NULL
  AND m.winner_team_id IS NOT NULL
GROUP BY toss_outcome
ORDER BY matches DESC;


-- ANALYSIS 11: TOSS DECISION DISTRIBUTION
-- Purpose: Compare the number of teams choosing bat or field.

SELECT
    m.toss_decision,
    COUNT(*) AS toss_decisions,
    ROUND(
        COUNT(*) * 100.0 /
        NULLIF(
            (
                SELECT COUNT(*)
                FROM matches
                WHERE status = 'completed'
                  AND toss_decision IS NOT NULL
            ),
            0
        ),
        2
    ) AS percentage
FROM matches m
WHERE m.status = 'completed'
  AND m.toss_decision IS NOT NULL
GROUP BY m.toss_decision
ORDER BY toss_decisions DESC;


-- ANALYSIS 12: TOSS DECISION VS MATCH OUTCOME
-- Purpose: Compare toss winner success after choosing bat or field.

SELECT
    m.toss_decision,
    CASE
        WHEN m.toss_winner_id = m.winner_team_id
            THEN 'Won Match'
        ELSE 'Lost Match'
    END AS match_outcome,
    COUNT(*) AS matches
FROM matches m
WHERE m.status = 'completed'
  AND m.toss_winner_id IS NOT NULL
  AND m.winner_team_id IS NOT NULL
  AND m.toss_decision IS NOT NULL
GROUP BY m.toss_decision, match_outcome
ORDER BY m.toss_decision, matches DESC;


-- ============================================================
-- SECTION 8: VENUE ANALYTICS
-- ============================================================

-- ANALYSIS 13: MATCHES PLAYED AT EACH VENUE
-- Purpose: Identify venues hosting the most matches.

SELECT
    m.venue,
    m.venue_city,
    COUNT(*) AS matches_hosted
FROM matches m
WHERE m.status = 'completed'
GROUP BY m.venue, m.venue_city
ORDER BY matches_hosted DESC, m.venue;


-- ANALYSIS 14: AVERAGE SCORE BY VENUE
-- Purpose: Compare batting scores and run rates across venues.

SELECT
    m.venue,
    m.venue_city,
    COUNT(*) AS innings_played,
    ROUND(AVG(mi.total_runs), 2) AS average_score,
    MAX(mi.total_runs) AS highest_score,
    ROUND(AVG(mi.run_rate), 2) AS average_run_rate
FROM match_innings mi
JOIN matches m
    ON mi.match_id = m.match_id
WHERE mi.is_super_over = FALSE
GROUP BY m.venue, m.venue_city
ORDER BY average_score DESC;


-- ============================================================
-- SECTION 9: MATCH SITUATION ANALYTICS
-- ============================================================

-- ANALYSIS 15: BAT FIRST VS CHASE
-- Purpose: Compare victories by batting first and chasing.

SELECT
    CASE
        WHEN mi.innings_number = 1 THEN 'Batting First'
        WHEN mi.innings_number = 2 THEN 'Chasing'
    END AS match_situation,
    COUNT(*) AS matches_won,
    ROUND(
        COUNT(*) * 100.0 /
        NULLIF(
            (
                SELECT COUNT(*)
                FROM matches
                WHERE status = 'completed'
                  AND winner_team_id IS NOT NULL
            ),
            0
        ),
        2
    ) AS win_percentage
FROM matches m
JOIN match_innings mi
    ON m.match_id = mi.match_id
   AND mi.batting_team_id = m.winner_team_id
WHERE m.status = 'completed'
  AND mi.is_super_over = FALSE
GROUP BY match_situation
ORDER BY matches_won DESC;


-- ============================================================
-- SECTION 10: INNINGS COMPARISON
-- ============================================================

-- ANALYSIS 16: FIRST INNINGS VS SECOND INNINGS
-- Purpose: Compare scoring patterns between innings.

SELECT
    mi.innings_number,
    COUNT(*) AS innings_count,
    ROUND(AVG(mi.total_runs), 2) AS average_score,
    MAX(mi.total_runs) AS highest_score,
    ROUND(AVG(mi.run_rate), 2) AS average_run_rate,
    ROUND(AVG(mi.total_wickets), 2) AS average_wickets
FROM match_innings mi
WHERE mi.is_super_over = FALSE
GROUP BY mi.innings_number
ORDER BY mi.innings_number;


-- ============================================================
-- SECTION 11: BOUNDARY ANALYTICS
-- ============================================================

-- ANALYSIS 17: TOP BATTERS BY BOUNDARY CONTRIBUTION
-- Purpose: Identify players scoring the most runs through boundaries.

SELECT
    p.player_name,
    SUM(b.runs) AS total_runs,
    SUM(b.fours) AS total_fours,
    SUM(b.sixes) AS total_sixes,
    SUM(b.fours * 4 + b.sixes * 6) AS boundary_runs,
    SUM(b.balls_faced) AS total_balls,
    ROUND(
        SUM(b.fours * 4 + b.sixes * 6) * 100.0 /
        NULLIF(SUM(b.runs), 0),
        2
    ) AS boundary_percentage
FROM batting_performance b
JOIN players p
    ON b.player_id = p.player_id
WHERE b.is_super_over = FALSE
GROUP BY p.player_id, p.player_name
ORDER BY boundary_runs DESC
LIMIT 10;


-- ============================================================
-- SECTION 12: DISMISSAL ANALYTICS
-- ============================================================

-- ANALYSIS 18: DISMISSAL TYPE DISTRIBUTION
-- Purpose: Classify batting dismissals by dismissal type.

SELECT
    CASE
        WHEN LOWER(dismissal) LIKE '%caught and bowled%'
            THEN 'Caught and Bowled'
        WHEN LOWER(dismissal) LIKE '%run out%'
            THEN 'Run Out'
        WHEN LOWER(dismissal) LIKE '%stumped%'
            THEN 'Stumped'
        WHEN LOWER(dismissal) LIKE '%lbw%'
            THEN 'LBW'
        WHEN LOWER(dismissal) LIKE '%bowled%'
            THEN 'Bowled'
        WHEN LOWER(dismissal) LIKE '%caught%'
            THEN 'Caught'
        ELSE 'Other'
    END AS dismissal_type,
    COUNT(*) AS dismissal_count,
    ROUND(
        COUNT(*) * 100.0 /
        NULLIF(
            (
                SELECT COUNT(*)
                FROM batting_performance
                WHERE is_super_over = FALSE
                  AND dismissal IS NOT NULL
            ),
            0
        ),
        2
    ) AS dismissal_percentage
FROM batting_performance
WHERE is_super_over = FALSE
  AND dismissal IS NOT NULL
GROUP BY dismissal_type
ORDER BY dismissal_count DESC;


-- ============================================================
-- SECTION 13: BATTING AVERAGE ANALYTICS
-- ============================================================

-- ANALYSIS 19: TOP BATTERS BY BATTING AVERAGE
-- Purpose: Rank batters based on runs scored per dismissal.

SELECT
    p.player_name,
    SUM(b.runs) AS total_runs,
    COUNT(*) FILTER (
        WHERE b.dismissal IS NOT NULL
    ) AS dismissals,
    ROUND(
        SUM(b.runs)::NUMERIC /
        NULLIF(
            COUNT(*) FILTER (
                WHERE b.dismissal IS NOT NULL
            ),
            0
        ),
        2
    ) AS batting_average,
    COUNT(*) AS innings_played
FROM batting_performance b
JOIN players p
    ON b.player_id = p.player_id
WHERE b.is_super_over = FALSE
GROUP BY p.player_id, p.player_name
HAVING COUNT(*) FILTER (
    WHERE b.dismissal IS NOT NULL
) > 0
ORDER BY batting_average DESC
LIMIT 10;


-- ============================================================
-- SECTION 14: TEAM SCORING ANALYTICS
-- ============================================================

-- ANALYSIS 20: HIGHEST TEAM INNINGS SCORES
-- Purpose: Identify the highest-scoring team innings.

SELECT
    t.team_name,
    mi.match_id,
    mi.innings_number,
    mi.total_runs,
    mi.total_wickets,
    mi.total_balls,
    mi.run_rate
FROM match_innings mi
JOIN teams t
    ON mi.batting_team_id = t.team_id
WHERE mi.is_super_over = FALSE
ORDER BY mi.total_runs DESC
LIMIT 10;


-- ============================================================
-- SECTION 15: BOWLING ECONOMY ANALYTICS
-- ============================================================

-- ANALYSIS 21: TOP BOWLERS BY ECONOMY RATE
-- Purpose: Identify economical bowlers who bowled at least 24 balls.

SELECT
    p.player_name,
    t.team_name,
    SUM(b.runs_conceded) AS runs_conceded,
    SUM(b.balls_bowled) AS balls_bowled,
    SUM(b.wickets) AS wickets,
    ROUND(
        SUM(b.runs_conceded) * 6.0 /
        NULLIF(SUM(b.balls_bowled), 0),
        2
    ) AS economy_rate
FROM bowling_performance b
JOIN players p
    ON b.player_id = p.player_id
JOIN teams t
    ON b.team_id = t.team_id
WHERE b.is_super_over = FALSE
GROUP BY p.player_id, p.player_name, t.team_id, t.team_name
HAVING SUM(b.balls_bowled) >= 24
ORDER BY economy_rate ASC
LIMIT 10;


-- ============================================================
-- SECTION 16: BOWLING STRIKE RATE ANALYTICS
-- ============================================================

-- ANALYSIS 22: TOP BOWLERS BY BOWLING STRIKE RATE
-- Purpose: Identify bowlers who take wickets in fewer balls.

SELECT
    p.player_name,
    t.team_name,
    SUM(b.wickets) AS total_wickets,
    SUM(b.balls_bowled) AS balls_bowled,
    SUM(b.runs_conceded) AS runs_conceded,
    ROUND(
        SUM(b.balls_bowled)::NUMERIC /
        NULLIF(SUM(b.wickets), 0),
        2
    ) AS bowling_strike_rate,
    ROUND(
        SUM(b.runs_conceded)::NUMERIC /
        NULLIF(SUM(b.wickets), 0),
        2
    ) AS bowling_average
FROM bowling_performance b
JOIN players p
    ON b.player_id = p.player_id
JOIN teams t
    ON b.team_id = t.team_id
WHERE b.is_super_over = FALSE
GROUP BY p.player_id, p.player_name, t.team_id, t.team_name
HAVING SUM(b.wickets) > 0
ORDER BY bowling_strike_rate ASC
LIMIT 10;


-- ============================================================
-- SECTION 17: TEAM BOUNDARY ANALYTICS
-- ============================================================

-- ANALYSIS 23: BOUNDARY CONTRIBUTION BY TEAM
-- Purpose: Compare team runs scored through fours and sixes.
-- Corrected: Aggregate batting boundaries per innings first.

WITH batting_boundary_totals AS (
    SELECT
        match_id,
        innings_number,
        SUM(fours * 4 + sixes * 6) AS boundary_runs,
        SUM(fours) AS total_fours,
        SUM(sixes) AS total_sixes
    FROM batting_performance
    WHERE is_super_over = FALSE
    GROUP BY match_id, innings_number
)
SELECT
    t.team_name,
    SUM(mi.total_runs) AS total_runs,
    SUM(bt.boundary_runs) AS boundary_runs,
    SUM(bt.total_fours) AS total_fours,
    SUM(bt.total_sixes) AS total_sixes,
    ROUND(
        SUM(bt.boundary_runs) * 100.0 /
        NULLIF(SUM(mi.total_runs), 0),
        2
    ) AS boundary_percentage
FROM match_innings mi
JOIN batting_boundary_totals bt
    ON bt.match_id = mi.match_id
   AND bt.innings_number = mi.innings_number
JOIN teams t
    ON mi.batting_team_id = t.team_id
WHERE mi.is_super_over = FALSE
GROUP BY t.team_id, t.team_name
ORDER BY boundary_runs DESC;


-- ============================================================
-- SECTION 18: TEAM SCORING CONSISTENCY
-- ============================================================

-- ANALYSIS 24: TEAM SCORE CONSISTENCY
-- Purpose: Measure score variation and consistency across teams.

SELECT
    t.team_name,
    COUNT(*) AS innings_played,
    ROUND(AVG(mi.total_runs), 2) AS average_score,
    MIN(mi.total_runs) AS lowest_score,
    MAX(mi.total_runs) AS highest_score,
    ROUND(STDDEV_POP(mi.total_runs)::NUMERIC, 2) AS score_stddev
FROM match_innings mi
JOIN teams t
    ON mi.batting_team_id = t.team_id
WHERE mi.is_super_over = FALSE
GROUP BY t.team_id, t.team_name
HAVING COUNT(*) >= 2
ORDER BY score_stddev ASC;


-- ============================================================
-- SECTION 19: TEAM WIN PERCENTAGE ANALYTICS
-- ============================================================

-- ANALYSIS 25: TEAM WIN PERCENTAGE
-- Purpose: Calculate the percentage of matches won by each team.

SELECT
    t.team_name,
    COUNT(*) AS matches_played,
    COUNT(*) FILTER (
        WHERE m.winner_team_id = t.team_id
    ) AS matches_won,
    COUNT(*) FILTER (
        WHERE m.winner_team_id <> t.team_id
    ) AS matches_lost,
    ROUND(
        COUNT(*) FILTER (
            WHERE m.winner_team_id = t.team_id
        ) * 100.0 /
        NULLIF(COUNT(*), 0),
        2
    ) AS win_percentage
FROM matches m
JOIN teams t
    ON t.team_id IN (m.team1_id, m.team2_id)
WHERE m.status = 'completed'
GROUP BY t.team_id, t.team_name
ORDER BY win_percentage DESC, matches_won DESC;


-- ============================================================
-- SECTION 20: TEAM BATTING SITUATION ANALYTICS
-- ============================================================

-- ANALYSIS 26: TEAM WINS BATTING FIRST VS CHASING
-- Purpose: Compare each team's wins based on batting position.

WITH match_innings_summary AS (
    SELECT
        match_id,
        MAX(
            CASE
                WHEN innings_number = 1 THEN batting_team_id
            END
        ) AS first_batting_team,
        MAX(
            CASE
                WHEN innings_number = 2 THEN batting_team_id
            END
        ) AS second_batting_team
    FROM match_innings
    WHERE is_super_over = FALSE
    GROUP BY match_id
)
SELECT
    t.team_name,
    COUNT(*) FILTER (
        WHERE m.winner_team_id = t.team_id
          AND i.first_batting_team = t.team_id
    ) AS wins_batting_first,
    COUNT(*) FILTER (
        WHERE m.winner_team_id = t.team_id
          AND i.second_batting_team = t.team_id
    ) AS wins_chasing,
    COUNT(*) FILTER (
        WHERE m.winner_team_id = t.team_id
    ) AS total_wins
FROM matches m
JOIN match_innings_summary i
    ON m.match_id = i.match_id
JOIN teams t
    ON t.team_id = m.winner_team_id
WHERE m.status = 'completed'
GROUP BY t.team_id, t.team_name
ORDER BY total_wins DESC, t.team_name;


-- ============================================================
-- SECTION 21: INDIVIDUAL BATTING CONTRIBUTION ANALYTICS
-- ============================================================

-- ANALYSIS 27: TOP INDIVIDUAL RUN CONTRIBUTIONS
-- Purpose: Measure individual players' contributions to team innings.

SELECT
    p.player_name,
    t.team_name,
    b.match_id,
    b.innings_number,
    b.runs AS player_runs,
    mi.total_runs AS team_runs,
    ROUND(
        b.runs * 100.0 /
        NULLIF(mi.total_runs, 0),
        2
    ) AS contribution_percentage
FROM batting_performance b
JOIN players p
    ON b.player_id = p.player_id
JOIN match_innings mi
    ON b.match_id = mi.match_id
   AND b.innings_number = mi.innings_number
JOIN teams t
    ON mi.batting_team_id = t.team_id
WHERE b.is_super_over = FALSE
  AND mi.is_super_over = FALSE
ORDER BY contribution_percentage DESC
LIMIT 10;


-- ============================================================
-- SECTION 22: MATCH SITUATION WIN ANALYTICS
-- ============================================================

-- ANALYSIS 28: OVERALL WINS BATTING FIRST VS CHASING
-- Purpose: Compare winning teams by their batting position.

WITH match_innings_summary AS (
    SELECT
        match_id,
        MAX(
            CASE
                WHEN innings_number = 1 THEN batting_team_id
            END
        ) AS first_batting_team,
        MAX(
            CASE
                WHEN innings_number = 2 THEN batting_team_id
            END
        ) AS second_batting_team
    FROM match_innings
    WHERE is_super_over = FALSE
    GROUP BY match_id
),
winning_situations AS (
    SELECT
        CASE
            WHEN m.winner_team_id = i.first_batting_team
                THEN 'Batting First'
            WHEN m.winner_team_id = i.second_batting_team
                THEN 'Chasing'
        END AS winning_situation
    FROM matches m
    JOIN match_innings_summary i
        ON m.match_id = i.match_id
    WHERE m.status = 'completed'
      AND m.winner_team_id IS NOT NULL
)
SELECT
    winning_situation,
    COUNT(*) AS matches_won,
    ROUND(
        COUNT(*) * 100.0 /
        NULLIF((SELECT COUNT(*) FROM winning_situations), 0),
        2
    ) AS win_percentage
FROM winning_situations
WHERE winning_situation IS NOT NULL
GROUP BY winning_situation
ORDER BY matches_won DESC;


-- ============================================================
-- SECTION 23: TEAM EXTRAS ANALYTICS
-- ============================================================

-- ANALYSIS 29: EXTRAS BY TEAM
-- Purpose: Compare extra runs conceded/awarded across teams.

SELECT
    t.team_name,
    COUNT(*) AS innings_played,
    SUM(mi.total_runs) AS total_runs,
    SUM(mi.extras) AS total_extras,
    ROUND(
        SUM(mi.extras) * 100.0 /
        NULLIF(SUM(mi.total_runs), 0),
        2
    ) AS extras_percentage,
    ROUND(AVG(mi.extras), 2) AS average_extras_per_innings
FROM match_innings mi
JOIN teams t
    ON mi.batting_team_id = t.team_id
WHERE mi.is_super_over = FALSE
GROUP BY t.team_id, t.team_name
ORDER BY total_extras DESC;


-- ============================================================
-- SECTION 24: FINAL MATCH SUMMARY
-- ============================================================

-- ANALYSIS 30: MATCH SCORECARD SUMMARY
-- Purpose: Display both innings scores, overs, teams and match result.

SELECT
    m.match_id,
    m.match_date,
    m.format,
    m.venue,
    t1.team_name AS team1,
    mi1.total_runs AS team1_runs,
    mi1.total_wickets AS team1_wickets,
    mi1.overs_display AS team1_overs,
    t2.team_name AS team2,
    mi2.total_runs AS team2_runs,
    mi2.total_wickets AS team2_wickets,
    mi2.overs_display AS team2_overs,
    tw.team_name AS winner,
    m.result_text
FROM matches m
JOIN teams t1
    ON m.team1_id = t1.team_id
JOIN teams t2
    ON m.team2_id = t2.team_id
LEFT JOIN match_innings mi1
    ON m.match_id = mi1.match_id
   AND mi1.innings_number = 1
LEFT JOIN match_innings mi2
    ON m.match_id = mi2.match_id
   AND mi2.innings_number = 2
LEFT JOIN teams tw
    ON m.winner_team_id = tw.team_id
WHERE m.status = 'completed'
ORDER BY m.match_date, m.match_id;
