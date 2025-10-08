from pydantic_settings import BaseSettings
from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger
import functools
import io
import os
import pytz
from datetime import datetime
import yagmail
import pyodbc
import logging
import pandas as pd
import warnings
from dotenv import load_dotenv

load_dotenv(".env")

est_timezone = pytz.timezone("US/Eastern")

# Silence pandas.read_sql error, it works fine with python ODBC driver
warnings.filterwarnings("ignore", message="pandas only supports SQLAlchemy")


class Config(BaseSettings):
    """Load script config from environment variables"""

    sql_server_server: str
    sql_server_database: str
    sql_server_user: str
    sql_server_password: str

    ibm_driver: str
    ibm_system: str
    ibm_user: str
    ibm_password: str

    email_user: str
    email_password: str
    email_recipients: set[str] = set()
    send_email: bool

    interval_cron_sst_staging: str
    interval_cron_sst_etl_staging: str
    env_name: str
    truncate_data: int | None = None
    log_to_file: bool

    def fast_db_conn(self) -> pyodbc.Connection:
        conn_str = "Driver={{/opt/microsoft/msodbcsql17/lib64/libmsodbcsql-17.10.so.6.1}};Server={};Database={};UID={};PWD={};Trusted_Connection=no;".format(
            self.sql_server_server,
            self.sql_server_database,
            self.sql_server_user,
            self.sql_server_password,
        )

        return pyodbc.connect(conn_str)

    def rm_db_conn(self) -> pyodbc.Connection:
        return pyodbc.connect(
            driver=self.ibm_driver,
            system=self.ibm_system,
            user=self.ibm_user,
            password=self.ibm_password,
            SIGNON=4,
            autocommit=True,
        )


# Load config from environment
CONFIG = Config.model_validate({})


# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
    filename=f"app_{CONFIG.env_name}.log" if CONFIG.log_to_file else None,
)
logger = logging.getLogger(__name__)


def send_email(subject: str, message: str, attachments=None):
    yag = yagmail.SMTP(CONFIG.email_user, CONFIG.email_password)

    recipients = list(CONFIG.email_recipients)
    yag.send(
        recipients,
        subject=subject,
        contents=message,
        attachments=attachments,
    )
    logger.info(f"Sending email to {', '.join(recipients)}")


def load_query_from_file(name: str, **placeholders) -> str:
    path = f"./queries/{name}.sql"
    with open(path, "r") as f:
        raw_query = f.read()

    query = raw_query

    for param, placeholder in placeholders.items():
        param_name = f"${{{param}}}"
        query = raw_query.replace(param_name, placeholder)

    return query


def clean_df(df: pd.DataFrame) -> pd.DataFrame:
    "Remove trailing ws from string columns and downcase column names"
    df = df.copy(True)

    for col in df.columns:
        if df[col].dtype == "object":
            df[col] = df[col].str.strip()

    df.columns = df.columns.str.lower()

    return df


def fetch_sst_staging() -> pd.DataFrame:
    "Get all EQ in SST_RentalManServiceStaging table"

    query = load_query_from_file("sst_staging")
    conn = CONFIG.fast_db_conn()

    logging.info("fetching sst card view service starging")
    df = pd.read_sql(query, conn, dtype=str)
    df["cat"] = df["cat"].str.removesuffix(".0")
    df["class"] = df["class"].str.removesuffix(".0")
    return clean_df(df)


def fetch_sst_assignments() -> pd.DataFrame:
    "Get all count of SST assignments by branch and status"

    query = load_query_from_file("sst_assignments")
    conn = CONFIG.fast_db_conn()

    logger.info("fetching sst assignments by branch and status")
    df = pd.read_sql(query, conn, dtype=str)
    df.fillna(0, inplace=True)

    return clean_df(df)


def fetch_n_and_d(branches: list[str]) -> pd.DataFrame:
    "Get all EQ in ND query that belong to `branches`"

    placeholders = ", ".join("?" * len(branches))
    branch_params = branches * 4  # number of times param appears in nd query

    query = load_query_from_file("n_and_d", branch_loc=f"({placeholders})")
    conn = CONFIG.rm_db_conn()

    logging.info("fetching rentalman n and d")
    df = pd.read_sql(query, conn, params=branch_params, dtype=str)  # type: ignore
    return clean_df(df)


def fetch_n_and_d_all_branches() -> pd.DataFrame:
    "Get all EQ in ND query for all branches"

    query = load_query_from_file("n_and_d_all_branch")
    conn = CONFIG.rm_db_conn()

    logging.info("fetching rentalman n and d all branches")
    df = pd.read_sql(query, conn, dtype=str)
    return clean_df(df)


def fetch_sst_etl_staging() -> pd.DataFrame:
    "Get all rows in the FAST_Projects.dbo.SSTEtlStaging table"

    query = load_query_from_file("sst_etl_staging")
    conn = CONFIG.fast_db_conn()

    logging.info("fetching sst etl staging records")
    df = pd.read_sql(query, conn, dtype=str)
    return clean_df(df)


def sort_and_prepend_cols(df: pd.DataFrame, prepend_cols: list[str]) -> pd.DataFrame:
    df = df.sort_index(axis=1)
    columns = df.columns.to_list()
    columns = [col for col in columns if col not in prepend_cols]
    columns = prepend_cols + columns

    return df[columns]


def diff_sst_staging_and_rm_nd(sst: pd.DataFrame, nd: pd.DataFrame) -> pd.DataFrame:
    """
    Diff the ND query results with SST staging table. Mark which EQ are only in ND or
    only in SST result set
    """

    # SST includes CAT < 100, N and D excludes it. Ignore EQ w/ Cat < 100 when diffing
    sst = sst[sst["cat"].astype(float).astype(int) >= 100]

    merged = sst.merge(
        nd,
        how="outer",
        on=["branch_id", "equipment_id", "cat", "class"],
        indicator="side",
        suffixes=("_SST", "_ND"),
    )

    merged = merged[merged["side"] != "both"]

    merged["side"] = merged["side"].astype(str)
    merged.loc[merged["side"] == "left_only", "side"] = "sst only"
    merged.loc[merged["side"] == "right_only", "side"] = "nd only"

    merged = sort_and_prepend_cols(
        merged,
        [
            "side",
            "equipment_id",
            "work_order_number_ND",
            "work_order_number_SST",
        ],
    )

    return merged


SST_ETL_ND_MATCH_COLS = [
    "workorderid",
    "servicetype",
    "equipmentdescription",
    "complaint",
    "equipmentmake",
    "equipmentmodel",
    "equipmentserialnum",
    "equipmentmeter",
    "equipmentlatitude",
    "equipmentlongitude",
    "equipmentcat",
    "equipmentclass",
    "equipmentyear",
    "equipmentstatus",
    "pmdue",
    "partscode",
]


def diff_sst_etl_staging_and_rm_nd(
    sst_etl: pd.DataFrame, nd: pd.DataFrame
) -> pd.DataFrame:
    merged = sst_etl.merge(
        nd,
        how="outer",
        on=["branchid", "equipmentnumber"],
        indicator="source",
        suffixes=("_SST_ETL", "_ND"),
    )

    merged["source"] = merged["source"].astype(str)
    merged.loc[merged["source"] == "both", "source"] = "BOTH"
    merged.loc[merged["source"] == "left_only", "source"] = "SST_ETL"
    merged.loc[merged["source"] == "right_only", "source"] = "RM_ND"

    merged = sort_and_prepend_cols(merged, ["source", "branchid", "equipmentnumber"])

    # For EQs in both dfs, make sure their values match
    both_mask = merged["source"] == "BOTH"
    if both_mask.any():
        # Columns to compare

        matches_all = pd.Series(True, index=merged.index)
        for col in SST_ETL_ND_MATCH_COLS:
            col_sst = f"{col}_SST_ETL"
            col_nd = f"{col}_ND"

            # Check values equal or both NaN
            col_matches = (merged[col_sst] == merged[col_nd]) | (
                merged[col_sst].isna() & merged[col_nd].isna()
            )
            matches_all = matches_all & col_matches

        # Remove rows that are in both dfs and match on all required cols
        remove_mask = both_mask & matches_all
        merged = merged[~remove_mask]

    return merged


def highlight_sst_etl_and_nd_differences(df: pd.DataFrame):
    """
    Apply styling to highlight cells that differ between SST_ETL and ND columns.
    Only highlights cells for rows where source == 'BOTH'.
    """

    def highlight_cell_differences(styler_df):
        # Create empty style dataframe
        styles = pd.DataFrame("", index=styler_df.index, columns=styler_df.columns)

        # Only process rows where source is 'BOTH'
        both_mask = styler_df["source"] == "BOTH"

        if not both_mask.any():
            return styles

        for base_col in SST_ETL_ND_MATCH_COLS:
            # Get corresponding ND column
            sst_col = f"{base_col}_SST_ETL"
            nd_col = f"{base_col}_ND"

            if nd_col in styler_df.columns:
                # Find rows where values differ (for BOTH rows only)
                differ_mask = both_mask & (
                    (styler_df[sst_col] != styler_df[nd_col])
                    & ~(styler_df[sst_col].isna() & styler_df[nd_col].isna())
                )

                # Highlight differing cells in both columns
                styles.loc[differ_mask, sst_col] = (
                    "background-color: #ffcccc"  # Light red
                )
                styles.loc[differ_mask, nd_col] = (
                    "background-color: #ffcccc"  # Light red
                )

        return styles

    # Apply the styling
    styled_df = df.style.apply(highlight_cell_differences, axis=None)

    return styled_df


def save_and_update_df(
    df: pd.DataFrame, filename: str, truncate: int | None = None
) -> pd.DataFrame:
    "Save a dataframe to file, concating old dataframe to new if it exists"

    filepath = f"./data/{filename}_{CONFIG.env_name}.csv"
    if not os.path.exists("./data"):
        os.mkdir("./data")

    df = df.copy(True)
    try:
        old_df = pd.read_csv(filepath)

        if not df.empty and not old_df.empty:
            df = pd.concat([df, old_df], axis=0, ignore_index=True)
        elif df.empty and not old_df.empty:
            df = old_df
    except Exception:
        logger.info(f"No existing {filepath}, writing new file")

    if truncate is not None:
        df = df.head(truncate)

    df.to_csv(filepath, index=False)
    return df


def write_dfs_to_excel_bytes(
    dfs: list[pd.DataFrame], sheet_name: str, spacing=6
) -> io.BytesIO:
    "Write the list of dataframes to an in-memory excel sheet"

    buffer = io.BytesIO()
    with pd.ExcelWriter(buffer, engine="xlsxwriter") as w:
        current_line = 0

        for df in dfs:
            df.to_excel(w, sheet_name=sheet_name, index=False, startrow=current_line)
            current_line += len(df) + spacing

        w.sheets[sheet_name].autofit()

    buffer.seek(0)
    buffer.name = f"{sheet_name}.xlsx"
    return buffer


def job_wrapper(func):
    """
    Decorator that catches exception and logs it without reraising the exception
    """

    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        except Exception as e:
            logger.error(f"Error running {func.__name__}: {str(e)}")
            return None

    return wrapper


@job_wrapper
def run_sst_staging_validation():
    # Retrieve data from DBs
    sst_staging_df = fetch_sst_staging()
    sst_branches = sst_staging_df["branch_id"].unique().tolist()
    nd_df = fetch_n_and_d(sst_branches)

    diffed_df = diff_sst_staging_and_rm_nd(sst_staging_df, nd_df)
    logger.info(f"diffed equipment count: {len(diffed_df)}")

    sst_assignments_df = fetch_sst_assignments()

    # Record when snapshot was taken
    now = datetime.now(est_timezone)
    diffed_df["recorded_at"] = now
    sst_assignments_df["recorded_at"] = now

    # Save new data to file and load past data
    diffed_df = save_and_update_df(diffed_df, "nd_sst_mismatches", CONFIG.truncate_data)
    sst_assignments_df = save_and_update_df(
        sst_assignments_df, "sst_assignments", CONFIG.truncate_data
    )

    # Has there been more than one snapshot
    recorded_at = diffed_df["recorded_at"].unique().tolist()
    if len(recorded_at) < 2:
        logger.info("No past snapshot to compare to, skipping")
        return

    current_sst_assignments_df = sst_assignments_df[
        sst_assignments_df["recorded_at"] == now
    ]

    # Find equipment that is mismatched on two consecutive snapshots
    current_mismatches_df = diffed_df[diffed_df["recorded_at"] == now]

    last_snapshot_recorded_at = recorded_at[1]
    last_mismatches_df = diffed_df[
        diffed_df["recorded_at"] == last_snapshot_recorded_at
    ]

    consecutive_mismatches_df = last_mismatches_df.merge(
        current_mismatches_df, how="inner", on="equipment_id"
    )
    consecutive_mismatched_equipment = consecutive_mismatches_df["equipment_id"]

    mismatched_df = current_mismatches_df[
        current_mismatches_df["equipment_id"].isin(consecutive_mismatched_equipment)
    ]

    # Send or save excel report
    if len(mismatched_df) > 0:
        logger.info("ND and SST mismatch detected, sending report")
        excel_bytes = write_dfs_to_excel_bytes(
            [
                mismatched_df.drop("recorded_at", axis=1),
                current_sst_assignments_df.drop("recorded_at", axis=1),
            ],
            "report",
        )

        if CONFIG.send_email:
            send_email(
                "STS Usability Report",
                "Mismatch between N and D query and SST_RentalManServiceStaging detected",
                attachments=excel_bytes,
            )
        else:
            with open("output.xlsx", "wb") as w:
                w.write(excel_bytes.getvalue())
    else:
        logger.info("ND and SST equipment lists match, skipping sending")


@job_wrapper
def run_sst_etl_staging_vaidation():
    sst_etl_df = fetch_sst_etl_staging()
    nd_df = fetch_n_and_d_all_branches()

    diffed_df = diff_sst_etl_staging_and_rm_nd(sst_etl_df, nd_df)
    styled_diffed_df = highlight_sst_etl_and_nd_differences(diffed_df)
    styled_diffed_df.to_excel('output.xlsx')

    # Record when snapshot was taken
    now = datetime.now(est_timezone)


if __name__ == "__main__":
    logger.info(f"Starting sts_usability_metrics (ENV: {CONFIG.env_name})")

    scheduler = BlockingScheduler(
        timezone=est_timezone,
        job_defaults={"coalesce": True, "misfire_grace_time": None},
    )

    # Run at startup
    run_sst_staging_validation()
    # run_sst_etl_staging_vaidation()

    # Repeated jobs
    scheduler.add_job(
        run_sst_staging_validation,
        trigger=CronTrigger.from_crontab(CONFIG.interval_cron_sst_staging, est_timezone),
        id="sst-staging-validation-report",
    )

    # scheduler.add_job(
    #     run_sst_etl_staging_vaidation,
    #     trigger=CronTrigger.from_crontab(
    #         CONFIG.interval_cron_sst_etl_staging, est_timezone
    #     ),
    #     id="sst-etl-staging-validation-report",
    # )
    scheduler.start()
