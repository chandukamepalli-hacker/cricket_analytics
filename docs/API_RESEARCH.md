# API research and selection

This document records the investigation that preceded the extraction code. Everything stated
about the API below is taken from the provider's published documentation
(<https://cricketdatabase.com/documentation>, `manual.md`, the per-endpoint pages and the
authentication/paging guides). Nothing here is inferred from a guess or invented.

---

## 1. Sources examined

| Source | What it offers | Verdict |
| --- | --- | --- |
| **Cricket Database API** — `cricketdatabase.com` | 56 documented endpoints, JSON over HTTPS, one bearer key, ball-by-ball since Dec 2001, every Test/ODI/T20I back to 1877 | **selected** |
| **OpenCricket API** — `opencricketapi.com` | 19 endpoints, Cricsheet-derived ball-by-ball, free Starter key covers matches/scorecards/standings from the last 12 months; deliveries, overs, partnerships and phases need the paid Developer plan | viable alternative, not default |
| **Cricsheet** — `cricsheet.org` | open bulk downloads (JSON/CSV archives) under ODC-By, refreshed as matches are published | data source, but **not an API** |

---

## 2. Why the Cricket Database API was selected

1. **Fully documented responses.** Every field of every response is published, so the transform
   stage maps documented keys instead of guessing JSON shapes. The brief explicitly forbids
   inventing endpoints or fields; this provider makes that easy to honour.
2. **The three endpoints the project needs are on the free plan.**
   `GET /matches`, `GET /matches/{match}` and `GET /matches/{match}/scorecard` are all marked
   "Free, 30 days".
3. **Documented authentication** — one bearer key, no OAuth dance, no key-in-URL (which it
   refuses with `400 bad_request`, a good security default).
4. **Documented error contract** — `unauthorized`, `unknown_parameter`, `bad_request`,
   `upgrade_required`, `not_found`, `rate_limited`, `quota_exceeded`. Each maps to a specific
   branch in `src/extract.py` instead of a generic "request failed".
5. **Documented pagination** — `meta.page`, `meta.total_pages`, `meta.next_page`,
   `meta.next_cursor`, so the client can page correctly without trial and error.
6. **Free key without a card** — appropriate for an academic project.

---

## 3. Authentication (as documented)

| Item | Value |
| --- | --- |
| Header | `Authorization: Bearer cdb_live_…` or `X-API-Key: cdb_live_…` |
| Key format | starts with `cdb_live_` plus 32 characters |
| In the URL | refused (`400 bad_request`) — addresses end up in logs and history |
| Stored by provider | only a hash and the first 12 characters, so a lost key must be rotated |
| `/v1/status` and `/v1` | the only endpoints that need no key |

Implementation: `CRICKET_API_KEY` in `.env` → `Settings.api_key` → the `Authorization` header.
`Settings.describe()` masks it for logging, and `.env` is git-ignored.

---

## 4. Plans, rate limits and coverage

| Plan | Price | What it reads | Rate limit | Calls/day |
| --- | --- | --- | --- | --- |
| Free key | $0 | last 30 days in full, samples of older matches | 10/minute | 50 |
| Match Week | $49/month | live matches and the last 7 days ball by ball | 60/minute | 5,000 |
| Archive | $69/month | every match to yesterday | 120/minute | 25,000 |
| Pro | $99/month | every match, and live | 180/minute | 50,000 |
| Analyst Pro | $149/month | everything, with splits and matchups | 300/minute | 100,000 |

Coverage (from the provider's own counts): 25,048 matches held ball by ball, 12.7 M deliveries,
21,178 people, 1,304 competitions; each match carries a `coverage` value of `full`, `scorecard`,
`totals` or `result_only`.

**Consequences for this project**

* The default extraction window is the last 30 days (`LOOKBACK_DAYS=30`), because that is what the
  free key can actually see. Asking for 2021 IPL data on a free key would return samples, not a
  season — so the pipeline does not pretend otherwise.
* With 2 calls per match (detail + scorecard) plus 1 list call, a 12-match run costs ~25 of the
  50 daily calls. `MAX_API_CALLS` (default 40) stops the run before the quota is exhausted, and
  `data/raw/api_cache/` means a rerun costs 1 call instead of 25.
* The client throttles to `REQUESTS_PER_MINUTE` (default 10) to stay inside the documented limit,
  and honours `Retry-After` on a `429`.

---

## 5. Endpoints used

### 5.1 `GET /v1/matches`

Returns matches newest first, filtered and paged.

Parameters: `date`, `from`, `to`, `year`, `month`, `format` (`test|odi|t20i|t20|multi-day|one-day`),
`gender`, `team`, `venue`, `competition`, `coverage` (`full|scorecard|totals|result_only`),
`page`, `limit` (1–100, default 50).

Response fields used by the transform:

```
data[]            match, date, format, gender, coverage, competition, stage, ground,
                  official_number, teams[], result
data[].teams[]    team, name, score, overs, won
meta              plan, count, page, per_page, total, total_pages, next_page, prev_page, next_cursor
```

Note: `format` takes **one** value per call, so `extract.py` issues one paginated request series
per configured format and collapses duplicate match addresses afterwards.

### 5.2 `GET /v1/matches/{match}`

One match: teams, result, toss, venue, officials, player of the match, innings totals.

Response fields used:

```
data.match, data.date, data.end_date, data.format, data.gender
data.teams[]                 team, name
data.result                  free text, e.g. "England won by 6 wickets"
data.coverage, data.season, data.stage, data.official_number
data.competition             competition, name
data.venue                   venue, name, city
data.toss                    e.g. "England, chose to field"
data.rain_rule
data.innings[]               team, runs, wickets, overs, innings_declared, is_super_over, chase_target
data.player_of_the_match[]   player, name
data.officials               on_field_umpires, third_umpire, fourth_umpire, referee
```

### 5.3 `GET /v1/matches/{match}/scorecard`

Every innings: batting with dismissals, bowling, extras, did-not-bat, fall of wickets, weather.

Response fields used:

```
data.match, data.result
data.innings[]                       innings, team, name, runs, wickets, overs, run_rate,
                                     extras, extras_detail, is_super_over,
                                     batting[], did_not_bat[], fall_of_wickets[], bowling[]
data.innings[].batting[]             player, name, dismissal, out, runs, balls, fours, sixes
data.innings[].did_not_bat[]         player, name
data.innings[].fall_of_wickets[]     wicket, runs, player
data.innings[].bowling[]             player, name, overs (string), maidens, runs, wickets,
                                     economy (string), dots, fours, sixes, wides, no_balls
data.weather[]                       day, max_c, min_c, rain_mm, humidity_pct, dew_point_c, wind_kmh
```

**Fields the API does not publish** (so they are `NULL`, not invented): batting style, bowling
style, batting position (derived from the order of the `batting` array), per-ball data on these
plans, powerplay/death-over splits.

---

## 6. Error handling matrix in `src/extract.py`

| Situation | Behaviour |
| --- | --- |
| `200` with a valid envelope | parsed and returned |
| `200` with malformed JSON | retried, then `ExtractionError` |
| `200` with an `error` body | `APIClientError` carrying the provider's code |
| `401` / `403` (`unauthorized`, `upgrade_required`) | `APIAuthError`, **no retry** — the key or plan is the problem |
| `404` (`not_found`, e.g. a match with no ball-by-ball) | `APINotFound`, skipped and logged, the run continues |
| `429` (`rate_limited` / `quota_exceeded`) | waits `Retry-After` (default 10 s) and retries |
| `5xx` | exponential backoff, up to `MAX_RETRIES` |
| Timeout / connection error | exponential backoff, up to `MAX_RETRIES` |
| Local call budget spent | `APIBudgetExceeded` — the run stops cleanly and reports how far it got |

---

## 7. Alternatives in detail

### OpenCricket API

Real, documented, Cricsheet-derived. Its free **Starter** key gives matches, scorecards, standings
and search for the last 12 months at 1,000 requests/month; **deliveries, overs, partnerships,
phases and matchups require the paid Developer plan ($14/month)**. Scorecards alone are enough for
this project's schema, which is why it is a credible drop-in — but it adds a second documented
surface to verify, and the free tier does not reach older seasons either. The pipeline isolates
HTTP from parsing, so supporting it means writing one adapter class with the same three methods.

### Cricsheet

The best open dataset for volume (full seasons, ball-by-ball, ODC-By licence), but it is a bulk
download of ZIP archives, not a REST API. Using it would skip authentication, pagination and HTTP
error handling — three things the marking scheme explicitly rewards. It is therefore recommended as
the *volume* fallback: download the archives, then feed them through the same transform by writing
a small adapter that produces the payload shape used here.

---

## 8. What would make this document out of date

* A change to the base address, header name or key prefix.
* A new required parameter on `/matches`.
* Renamed response fields (`balls` → `balls_faced`, `overs` → a numeric field, etc.).
* A change to the free plan's window or limits.

If any of these happen, `src/transform.py` (field mapping) and `src/config.py` (address, scope) are
the only two files that need to change. Verify with:

```bash
curl -H "Authorization: Bearer $CRICKET_API_KEY" \
     "https://api.cricketdatabase.com/v1/status"
curl -H "Authorization: Bearer $CRICKET_API_KEY" \
     "https://api.cricketdatabase.com/v1/usage"
```
