"""Cricket Match & Player Performance Analytics ETL Pipeline.

Package layout
--------------
config.py          central, .env driven configuration
logging_config.py  shared logging setup
extract.py         REST API extraction with retries, throttling and caching
transform.py       flattening, cleaning, standardisation and derived metrics
validate.py        data-quality checks and reporting
load.py            idempotent PostgreSQL loading
analytics.py       runs the SQL in sql/business_queries.sql and prints results
visualize.py       the three Matplotlib charts
pipeline.py        orchestration of every stage (CLI entry point)
"""

__version__ = "1.0.0"
