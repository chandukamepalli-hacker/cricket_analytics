# Connecting to PostgreSQL through pgAdmin

This project talks to an ordinary local PostgreSQL server — the same one pgAdmin is pointed at.
You do not need a special driver, a cloud service or any pgAdmin extension. You need three things:

1. PostgreSQL installed and running on your machine.
2. The database created.
3. The five connection values in `.env` (host, port, database, user, password) matching your
   pgAdmin login.

`python scripts/setup_database.py` does 2 and 3 for you and prints exactly what to type into
pgAdmin. This guide walks through it.

> **Credentials are never hard-coded.** You may have seen student projects with a
> `db_config = {'host': ..., 'password': 'Postgresqlroot'}` dictionary inside the script. That
> leaks the password the moment the project is zipped or pushed to GitHub. Here the same values
> live in `.env`, which is git-ignored, and the code reads them at run time. You can still edit
> them by hand at any time — that is the whole point.

---

## 1. Find your PostgreSQL credentials

If you already use pgAdmin, you have them:

| Value | Where to find it in pgAdmin |
| --- | --- |
| Host | Right-click your server → **Properties** → **Connection** → *Host name/address* (usually `localhost`) |
| Port | Same tab → *Port* (usually `5432`) |
| Username | Same tab → *Username* (usually `postgres`) |
| Password | The one you typed when you registered the server. It is **not** shown again — if you lost it, reset it with `ALTER USER postgres WITH PASSWORD 'new';` |
| Database | Under **Databases** in the tree (this project uses `cricket_analytics`, created for you) |

On a default Windows install the user is `postgres` and the port is `5432`.
On macOS with Postgres.app the user is usually your macOS account name, and the host may be a
socket path such as `/tmp`.

---

## 2. Put them in `.env`

```bash
cp .env.example .env      # Windows: copy .env.example .env
```

Open `.env` and edit this block:

```ini
DB_HOST=localhost
DB_PORT=5432
DB_NAME=cricket_analytics
DB_USER=postgres
DB_PASSWORD=your-pgadmin-password
DB_SSLMODE=
```

Rules of thumb:

* `DB_HOST=localhost` for a server on your own machine. If pgAdmin shows a socket path
  (`/tmp`, `/var/run/postgresql`), put that path here — the pipeline handles both.
* Quote nothing. `DB_PASSWORD=my pass` works; special characters (`@ # /`) are escaped
  automatically when the connection URL is built.
* Leave `DB_SSLMODE` blank unless your server requires TLS (`require`, `verify-full`).
* If you prefer one line instead of five, set `DATABASE_URL` — it wins over the fields above:
  `DATABASE_URL=postgresql+psycopg2://postgres:secret@localhost:5432/cricket_analytics`

Prefer not to hand-edit? Run the wizard instead — it asks for each value and writes `.env` for you,
keeping your API key and every other line untouched:

```bash
python scripts/setup_database.py --ask
```

---

## 3. Create the database and the tables

```bash
python scripts/setup_database.py
```

What it does, and what you will see:

```
======================================================================
 1. Connection
======================================================================
  Connected to 'cricket_analytics' as 'postgres' (PostgreSQL 16.2).
  Host            : localhost
  Port            : 5432
  Maintenance DB  : postgres
  Database        : cricket_analytics
  Username        : postgres
  Password        : po******  (see .env: DB_PASSWORD)
  Driver config   : {'host': 'localhost', 'port': 5432, 'dbname': 'cricket_analytics', 'user': 'postgres', 'password': 'po******'}

======================================================================
 3. Apply schema (sql/schema.sql)
======================================================================
  31 statements executed (CREATE TABLE IF NOT EXISTS - safe to re-run).
  Tables now in the database:
    teams                  0 rows
    players                0 rows
    matches                0 rows
    ...
```

If the database does not exist yet it is created first (that is the only "write" beyond the
schema). Nothing is ever dropped, so re-running the script is safe.

Only want to test the connection? `python scripts/setup_database.py --check` changes nothing.

---

## 4. Register the server in pgAdmin (one click)

The script writes **`servers.json`** in the project folder. In pgAdmin:

1. **File → Import Servers** (pgAdmin 4: *File* menu, or *Object → Import Servers*).
2. Choose `servers.json` from the project folder.
3. pgAdmin creates the server `Cricket Analytics (localhost)`.
4. Double-click it — pgAdmin asks for the password **once**, then stores it encrypted in its own
   storage.

The file contains no password on purpose: it is safe to keep in the repository, and importing it on
another machine will simply ask for the password again. Regenerate it any time with
`python scripts/setup_database.py --pgadmin` after changing `DB_HOST`/`DB_PORT`/`DB_USER`.

Prefer to register manually? **Right-click Servers → Register → Server…** and type the five values
printed in step 1 of the script output.

---

## 5. Load data, then browse it in pgAdmin

```bash
python -m src.pipeline --source sample --run-queries   # offline demo data + the 12 SQL queries
python -m src.pipeline                                # live API -> PostgreSQL
```

Then in pgAdmin:

* **Databases → cricket_analytics → Schemas → public → Tables** — right-click a table →
  **View/Edit Data → First 100 Rows**.
* **Query Tool** (the `>_` icon, or `Alt+Shift+Q`): paste any block from
  `sql/business_queries.sql` and press **F5**.
* **ERD Tool** (right-click the database → *ERD for database*): shows the six tables and their
  foreign-key arrows — handy for the report.
* **Dashboards** tab: quick row counts and index sizes.

Handy pgAdmin queries once data is loaded:

```sql
-- how much is loaded
SELECT 'matches' AS table_name, COUNT(*) FROM matches
UNION ALL SELECT 'innings',   COUNT(*) FROM match_innings
UNION ALL SELECT 'batting',   COUNT(*) FROM batting_performance
UNION ALL SELECT 'bowling',   COUNT(*) FROM bowling_performance;

-- the last pipeline runs (audit trail written by the loader)
SELECT run_id, source, status, matches, batting_rows, finished_at
FROM pipeline_runs ORDER BY finished_at DESC;

-- top 5 run-scorers, straight from the warehouse
SELECT p.player_name, SUM(b.runs) AS runs
FROM batting_performance b JOIN players p USING (player_id)
GROUP BY p.player_name ORDER BY runs DESC LIMIT 5;
```

---

## 6. Changing your credentials later

| You changed | Do this |
| --- | --- |
| The password | Edit `DB_PASSWORD` in `.env`, then `python scripts/setup_database.py --check` |
| The user or host | Edit `DB_USER` / `DB_HOST` in `.env`, then re-run `python scripts/setup_database.py` |
| The database name | Edit `DB_NAME`; the script creates the new database and applies the schema |
| Moved to a hosted database | Set one line: `DATABASE_URL=postgresql+psycopg2://user:pass@host:5432/db` |

The pipeline prints the connection it used (password masked) at the start of every run, and logs it
to `logs/pipeline_*.log`, so you can always see which server you hit.

---

## 7. Troubleshooting

| Message | Meaning | Fix |
| --- | --- | --- |
| `password authentication failed for user "postgres"` | `DB_PASSWORD` does not match the server | Correct `DB_PASSWORD`, or reset it: `ALTER USER postgres WITH PASSWORD 'new';` |
| `database "cricket_analytics" does not exist` | Server is fine, database is missing | `python scripts/setup_database.py` |
| `No PostgreSQL server answered at localhost:5432` | Server not running, or wrong host/port | Start the service (Windows: *Services → postgresql-x64-16*; macOS: Postgres.app / `brew services start postgresql`), then re-check `DB_HOST`/`DB_PORT` |
| `role "postgres" does not exist` | Wrong username for this install | Check **Login/Group Roles** in pgAdmin and copy the exact name into `DB_USER` |
| `connection ... timed out` | Host unreachable / firewall | Use `localhost` for a local server; check VPN and firewall rules |
| `permission denied to create database` | Your user is not allowed to create databases | Create it in pgAdmin (**Databases → Create → Database**) and give your user ownership, or ask the admin |
| Tables are empty after a pipeline run | The load was skipped or failed | Look at `logs/pipeline_*.log`; run `python -m src.pipeline --run-queries` and read the summary |
| `servers.json` import shows the wrong host | The file was generated before you edited `.env` | `python scripts/setup_database.py --pgadmin` |

Every one of these messages is produced by `src/db_setup.py`, which maps the driver error to the fix
above — so the terminal output alone usually tells you what to do.

---

## 8. How the code uses the connection

```
.env  ──►  src/config.py            Settings.db_config      → {'host','port','dbname','user','password'}
                                    Settings.database_url   → postgresql+psycopg2://...  (password URL-encoded)
                                        │
        ┌───────────────────────────────┼──────────────────────────────┐
        ▼                               ▼                              ▼
scripts/setup_database.py        src/pipeline.py                 src/analytics.py
(check · create · schema ·       (tests the connection,          (runs sql/business_queries.sql
 pgAdmin servers.json)            then loads in one               against the same database)
                                  transaction)
```

* `src/db_setup.py` — connection check, database creation, schema, pgAdmin file, `.env` writer.
* `src/load.py` — `get_engine(database_url)`, the upsert loader and the row-count verification.
* `scripts/setup_database.py` — the command-line front end for all of it.

Nothing in `src/` reads a password from a constant: `grep -rn "password" src/` shows only masked
logging and the `.env` reader.
