# FAST STS Usability Metrics

Automated monitoring tool that validates data consistency between RentalMan (DB2) and FAST (SQL Server) databases. The script compares query results across consecutive runs and emails reports when discrepancies persist.

## Overview

The script runs two primary validation jobs on scheduled intervals:

1. **SST Staging Validation** - Compares equipment in `SST_RentalManServiceStaging` (FAST) against the N&D query (RentalMan)
2. **SST ETL Staging Validation** - Compares `SSTEtlStaging` (FAST) against the N&D query (RentalMan)

### How It Works

1. Queries both databases and loads results into pandas DataFrames
2. Performs outer joins to identify records that exist in one source but not the other
3. Saves current results to CSV files alongside historical data
4. Compares current snapshot to the previous snapshot
5. If equipment mismatches persist across **two consecutive runs**, generates an Excel report
6. Emails the report to configured recipients (or saves locally if email disabled)

## Architecture

### Key Components

- **Database Connections**: Two connection methods via `Config` class
  - `fast_db_conn()` - SQL Server connection (FAST database)
  - `rm_db_conn()` - DB2 connection (RentalMan database)

- **Data Fetching Functions**:
  - `fetch_sst_staging()` - Pulls from SST_RentalManServiceStaging table
  - `fetch_sst_etl_staging()` - Pulls from SSTEtlStaging table
  - `fetch_n_and_d()` - Pulls from RentalMan N&D query for specific branches
  - `fetch_n_and_d_all_branches()` - Pulls from RentalMan N&D query for all branches
  - `fetch_sst_assignments()` - Gets SST assignment counts by branch/status

- **Diff Functions**:
  - `diff_sst_staging_and_rm_nd()` - Compares SST staging vs N&D, marks records as "sst only" or "nd only"
  - `diff_sst_etl_staging_and_rm_nd()` - Compares SST ETL staging vs N&D, highlights field-level differences

- **Scheduled Jobs** (via APScheduler):
  - `run_sst_staging_validation()` - Main validation job
  - `run_sst_etl_staging_vaidation()` - ETL validation job (currently commented out)

### Data Flow

```
RentalMan DB2 ─────┐
                   ├─→ Diff → CSV Storage → Consecutive Check → Excel Report → Email
FAST SQL Server ───┘
```

## Configuration

### Environment Variables

Configure via `.env` file (see `.env.prod` for production settings):

**Database Connections:**
- `SQL_SERVER_SERVER` - SQL Server hostname
- `SQL_SERVER_DATABASE` - FAST database name
- `SQL_SERVER_USER` - SQL Server username
- `SQL_SERVER_PASSWORD` - SQL Server password
- `IBM_DRIVER` - DB2 ODBC driver name
- `IBM_SYSTEM` - DB2 system/hostname
- `IBM_USER` - DB2 username
- `IBM_PASSWORD` - DB2 password

**Email Settings:**
- `EMAIL_USER` - Sender email address
- `EMAIL_PASSWORD` - Email password/app password
- `EMAIL_RECIPIENTS` - Comma-separated recipient list
- `SEND_EMAIL` - `true` to send emails, `false` to save locally

**Scheduling:**
- `INTERVAL_CRON_SST_STAGING` - Cron expression for SST staging job (e.g., `*/30 * * * *` = every 30 min)
- `INTERVAL_CRON_SST_ETL_STAGING` - Cron expression for ETL staging job

**Other:**
- `ENV_NAME` - Environment identifier (used in filenames/logs)
- `LOG_TO_FILE` - `true` to log to file, `false` for console only
- `TRUNCATE_DATA` - Optional: limit CSV rows to this number (for testing)

### Switching Environments

Change line 16 in [main.py:16](main.py#L16):
```python
load_dotenv(".env")  # or .env.prod
```

## Prerequisites

- Python 3.10+
- UV package manager (`pip install uv`)
- ODBC Drivers:
  - Microsoft ODBC Driver 17 for SQL Server
  - IBM DB2 ODBC driver
- Access credentials for both databases

## Installation

```bash
# Install dependencies
uv sync
```

## Running

```bash
# Run the scheduler (blocks, runs continuously)
uv run main.py
```

## Deployment

### Production Environment

**Server:** `fastclientappsprod01`

**Project Location:** `/home/uriadmin/fast_apps/fast_sts_usability_metrics/`

**Log File:** `/home/uriadmin/fast_apps/fast_sts_usability_metrics/app_prod.log`

**Environment File:** `/home/uriadmin/fast_apps/fast_sts_usability_metrics/.env.prod`

**Startup Script:** `/usr/bin/fast_sts_usability.sh`

**Service Name:** `fast_sts_usability.service`

### Service Management

```bash
# Check service status
sudo systemctl status fast_sts_usability.service

# Start service
sudo systemctl start fast_sts_usability.service

# Stop service
sudo systemctl stop fast_sts_usability.service

# Restart service
sudo systemctl restart fast_sts_usability.service

# Enable service (start on boot)
sudo systemctl enable fast_sts_usability.service

# Disable service (don't start on boot)
sudo systemctl disable fast_sts_usability.service

# View logs
tail -f /home/uriadmin/fast_apps/fast_sts_usability_metrics/app_prod.log
```

## Output Files

- `data/nd_sst_mismatches_{ENV_NAME}.csv` - Historical equipment mismatch data
- `data/sst_assignments_{ENV_NAME}.csv` - Historical SST assignment counts
- `app_{ENV_NAME}.log` - Application logs (if `LOG_TO_FILE=true`)
- `output.xlsx` - Generated report (if `SEND_EMAIL=false`)

## Adding New SQL Queries

1. Create a `.sql` file in the `queries/` directory
2. Use `${placeholder}` syntax for dynamic parameters
3. Load with `load_query_from_file("query_name", placeholder="value")`

Example:
```sql
-- queries/my_query.sql
SELECT * FROM table WHERE branch IN ${branch_list}
```

```python
query = load_query_from_file("my_query", branch_list="('01', '02')")
```

## Extending the Script

### Adding a New Validation Job

1. Create a fetch function to query your data source
2. Create a diff function to compare datasets
3. Wrap your job with `@job_wrapper` decorator
4. Add to scheduler in `__main__` block

Example:
```python
@job_wrapper
def run_my_validation():
    data1 = fetch_from_source1()
    data2 = fetch_from_source2()
    diff = diff_sources(data1, data2)
    # ... save, compare, email logic

scheduler.add_job(
    run_my_validation,
    trigger=CronTrigger.from_crontab("0 * * * *", est_timezone),
    id="my-validation-job"
)
```

## Troubleshooting

**ODBC Connection Errors:**
- Verify ODBC drivers are installed: `odbcinst -j`
- Test connectivity with `isql` command
- Check credentials and network access

**No Email Sent:**
- Verify `SEND_EMAIL=true` in .env
- Check `EMAIL_RECIPIENTS` is properly set
- Review logs for SMTP errors
- Ensure no mismatches exist OR mismatches are consecutive

**Data Not Being Compared:**
- Script requires at least 2 snapshots before comparing
- Check CSV files in `data/` directory have multiple `recorded_at` values

## Maintenance Notes

- CSV files grow unbounded unless `TRUNCATE_DATA` is set
- Jobs swallow exceptions via `@job_wrapper` - check logs for errors
- Scheduler uses `coalesce=True` - missed runs won't stack up
- All times use US/Eastern timezone