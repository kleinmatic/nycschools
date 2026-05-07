"""Loader for the NY State Report Card (SRC) Database.

This module reads NYSED's annual "Report Card Database" — an Access database
containing ESSA accountability designations, assessment results, chronic
absenteeism, expenditures per pupil, teacher quality measures, and
graduation rates for every public school and district in New York State.

Data source
-----------
NYSED publishes one ZIP per academic year at:
    https://data.nysed.gov/files/essa/{ay-1}-{ay%2}/SRC{year}.zip

Each zip contains an Access database split into "groups" (Group3 holds
accountability + assessment data; Group1 and Group2 hold less-aggregated
tables we don't currently use). The download is large (~370 MB zip,
~1.5 GB extracted .mdb) and Access is not natively readable from Python
on Linux/macOS — we shell out to `mdb-export` from the `mdbtools` package
to materialize each table as CSV, then hand it to pandas.

System dependency
-----------------
This loader requires `mdbtools` to be installed:
- macOS:  brew install mdbtools
- Debian: apt-get install mdbtools

If mdbtools is missing, every loader function in this module raises a
RuntimeError with install instructions.

Caching
-------
On first use of any loader for a given year, this module:
  1. Downloads SRC{year}.zip into config.data_dir (if not present).
  2. Extracts the Group3 .mdb into config.data_dir (if not present).
  3. For each table requested, runs `mdb-export` once to produce a feather
     file alongside the .mdb, e.g. `nysed-src-2025-accountability-status.feather`.
Subsequent calls read the feather directly. The .mdb can be deleted after
extraction; the feather files are the working source.

Join keys
---------
NYSED uses two identifiers:
- INSTITUTION_ID: a stable internal key (e.g. "800000045158")
- ENTITY_CD:      12-digit BEDS code (e.g. "331500010321" for PS 321)

For NYC schools, ENTITY_CD is the canonical BEDS code that's already
present in nycschools' demographics, snapshot, and locations dataframes
under the column name `beds`. NYC entities have ENTITY_CD prefix "33".

To map between NYSED ENTITY_CD and NYC DBN, join on `beds == ENTITY_CD`.

Suppression
-----------
Numeric fields are stored as Text in the source Access database. Values
that are below NYSED's small-cell threshold appear as the literal string
"s". `_to_numeric` converts these (and other non-numeric content) to NaN.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import zipfile
from pathlib import Path
from typing import Iterable, Optional

import pandas as pd
import requests

from . import config

# ----- Constants -----

#: Tables we currently know how to load. Keys are friendly names used in
#: filenames; values are the exact Access table names.
TABLES: dict[str, str] = {
    "institution-grouping": "Institution Grouping",
    "accountability-status": "Accountability Status",
    "accountability-status-by-subgroup": "Accountability Status by Subgroup",
    "accountability-levels": "Accountability Levels",
    "acc-em-chronic-absenteeism": "ACC EM Chronic Absenteeism",
    "acc-hs-chronic-absenteeism": "ACC HS Chronic Absenteeism",
    "acc-hs-graduation-rate": "ACC HS Graduation Rate",
    "acc-hs-cccr": "ACC HS CCCR",
    "expenditures-per-pupil": "Expenditures per Pupil",
    "inexperienced-teachers-and-principals": "Inexperienced Teachers and Principals",
    "teachers-teaching-out-of-certification": "Teachers Teaching Out of Certification",
    "annual-em-ela": "Annual EM ELA",
    "annual-em-math": "Annual EM MATH",
    "annual-em-science": "Annual EM SCIENCE",
    "annual-regents-exams": "Annual Regents Exams",
    "total-cohort-regents-exams": "Total Cohort Regents Exams",
}

#: Two-digit BEDS prefixes for NYC public schools — one per borough's NYS
#: county code: 31 Manhattan, 32 Bronx, 33 Brooklyn, 34 Queens, 35 Staten Island.
NYC_BEDS_PREFIXES = ("31", "32", "33", "34", "35")

_MDB_INSTALL_HINT = (
    "mdbtools is required to read the NYSED Report Card Database. "
    "Install with `brew install mdbtools` (macOS) or `apt-get install mdbtools` "
    "(Debian/Ubuntu)."
)


# ----- URL / path helpers -----

def _src_url(year: int) -> str:
    """The canonical NYSED URL for the year's Report Card Database zip."""
    yy_start = (year - 1) % 100
    yy_end = year % 100
    return f"https://data.nysed.gov/files/essa/{yy_start:02d}-{yy_end:02d}/SRC{year}.zip"


def _data_dir() -> Path:
    """Resolve config.data_dir to a Path, raising a helpful error if unset."""
    if not config.data_dir:
        raise RuntimeError(
            "nycschools.config.data_dir is not set. "
            "Run `python -m nycschools.dataloader -d` or set NYC_SCHOOLS_DATA_DIR."
        )
    return Path(config.data_dir)


def _zip_path(year: int) -> Path:
    return _data_dir() / f"SRC{year}.zip"


def _mdb_path(year: int) -> Path:
    return _data_dir() / f"SRC{year}_Group3.mdb"


def _feather_path(year: int, slug: str) -> Path:
    return _data_dir() / f"nysed-src-{year}-{slug}.feather"


# ----- mdbtools wrappers -----

def _check_mdbtools() -> None:
    if shutil.which("mdb-export") is None or shutil.which("mdb-tables") is None:
        raise RuntimeError(_MDB_INSTALL_HINT)


def _list_tables(mdb_path: Path) -> list[str]:
    _check_mdbtools()
    out = subprocess.run(
        ["mdb-tables", "-d", "\n", str(mdb_path)],
        capture_output=True, text=True, check=True,
    )
    return [t for t in out.stdout.split("\n") if t.strip()]


def _export_table_to_csv(mdb_path: Path, table: str, dest: Path) -> None:
    """Write `table` from `mdb_path` to `dest` as CSV via mdb-export."""
    _check_mdbtools()
    with open(dest, "wb") as f:
        subprocess.run(
            ["mdb-export", str(mdb_path), table],
            stdout=f, check=True,
        )


# ----- download / extract -----

def download_src(year: int = 2025, force: bool = False) -> Path:
    """Download SRC{year}.zip into config.data_dir. Returns the zip path."""
    path = _zip_path(year)
    if path.exists() and not force:
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    url = _src_url(year)
    with requests.get(url, stream=True, timeout=300) as r:
        r.raise_for_status()
        with open(path, "wb") as f:
            for chunk in r.iter_content(chunk_size=1024 * 256):
                f.write(chunk)
    return path


def extract_mdb(year: int = 2025, force: bool = False) -> Path:
    """Extract the Group3 .mdb from SRC{year}.zip. Returns the .mdb path."""
    mdb = _mdb_path(year)
    if mdb.exists() and not force:
        return mdb
    zip_path = download_src(year)
    with zipfile.ZipFile(zip_path) as z:
        names = [n for n in z.namelist() if n.endswith(".mdb") and "Group3" in n]
        if not names:
            raise RuntimeError(f"No Group3 .mdb in {zip_path}")
        with z.open(names[0]) as src, open(mdb, "wb") as dst:
            shutil.copyfileobj(src, dst, length=1024 * 1024)
    return mdb


# ----- type coercion -----

#: NYSED stores everything as Text. We coerce columns to numeric when their
#: names match either an unambiguous suffix or the full word. Suffix matching
#: avoids false positives like SUBGROUP_NAME being coerced because of "_N".
_NUMERIC_SUFFIXES = (
    "_PCT", "_RATE", "_COUNT", "_N", "_NUM", "_INDEX",
    "_MIP", "_LTG", "_TARGET", "_GROWTH", "_SCORE",
)
_NUMERIC_WHOLE = {
    "ENROLLMENT", "TESTED", "BUDGET", "EXPENDITURE", "POSITIONS",
    "MEAN", "AVG", "AVERAGE", "PERCENT", "PCT",
}
_NEVER_NUMERIC = {
    "YEAR", "INSTITUTION_ID", "ENTITY_CD", "ENTITY_NAME", "GROUP_NAME", "GROUP_CODE",
    "SUBGROUP_NAME", "SUBJECT", "OVERALL_STATUS", "OVERRIDE",
    "DATA_REP_FLAG", "PARTIAL_DATA_FLAG", "COUNT_ZERO_NON_DISPLAY_FLAG",
}


def _is_numeric_col(name: str) -> bool:
    upper = name.upper()
    if upper in _NEVER_NUMERIC:
        return False
    if any(upper.endswith(suf) for suf in _NUMERIC_SUFFIXES):
        return True
    if upper in _NUMERIC_WHOLE:
        return True
    # Compound names like MEAN_SCALE_SCORE, AVG_CLASS_SIZE, etc.
    parts = upper.split("_")
    if parts and parts[0] in _NUMERIC_WHOLE:
        return True
    return False


def _to_numeric(s: pd.Series) -> pd.Series:
    """Coerce string column to float, treating 's' (suppressed), '', and any
    other non-numeric content as NaN."""
    return pd.to_numeric(s.replace(["s", "", "-", "N/A", "NA"], pd.NA), errors="coerce")


def _maybe_coerce_numerics(df: pd.DataFrame) -> pd.DataFrame:
    """Best-effort re-typing of columns whose names suggest numeric content."""
    for col in df.columns:
        if _is_numeric_col(col):
            df[col] = _to_numeric(df[col])
    return df


# ----- generic loader -----

def load_table(
    slug: str,
    year: int = 2025,
    nyc_only: bool = False,
    force: bool = False,
) -> pd.DataFrame:
    """Load one table from the SRC database as a DataFrame.

    Parameters
    ----------
    slug : str
        A key from `TABLES` (e.g. "accountability-status"), or any custom
        Access table name (we treat unrecognized slugs as raw table names
        and slugify them for the cache filename).
    year : int, default 2025
        Academic year. The URL/file is `SRC{year}.zip`.
    nyc_only : bool, default False
        If True, filter to rows with ENTITY_CD starting with "33" (the NYC
        BEDS prefix). Useful when callers only care about NYC.
    force : bool, default False
        If True, re-extract from the .mdb even if a cached feather exists.

    Returns
    -------
    pd.DataFrame

    Raises
    ------
    RuntimeError
        If mdbtools is not installed.
    KeyError
        If `slug` is not in TABLES and no matching Access table exists.
    """
    if slug in TABLES:
        table_name = TABLES[slug]
    else:
        table_name = slug
        slug = re.sub(r"[^a-z0-9]+", "-", slug.lower()).strip("-")

    feather = _feather_path(year, slug)
    if not feather.exists() or force:
        mdb = extract_mdb(year)
        csv = feather.with_suffix(".csv")
        _export_table_to_csv(mdb, table_name, csv)
        df = pd.read_csv(csv, dtype=str, low_memory=False)
        df = _maybe_coerce_numerics(df)
        df.reset_index(drop=True).to_feather(feather)
        csv.unlink(missing_ok=True)
    else:
        df = pd.read_feather(feather)

    if nyc_only and "ENTITY_CD" in df.columns:
        prefixes = df["ENTITY_CD"].astype(str).str[:2]
        df = df[prefixes.isin(NYC_BEDS_PREFIXES)].reset_index(drop=True)

    return df


# ----- per-table convenience loaders -----

def load_essa_status(year: int = 2025, nyc_only: bool = False) -> pd.DataFrame:
    """Top-line ESSA accountability designation per (entity, year).

    OVERALL_STATUS values include:
    - "Local Support and Improvement" (no flag)
    - "Targeted Support and Improvement" (TSI)
    - "Additional Targeted Support and Improvement" (ATSI)
    - "Comprehensive Support and Improvement" (CSI)
    - "Target District" (district-level only)
    """
    return load_table("accountability-status", year=year, nyc_only=nyc_only)


def load_essa_status_by_subgroup(year: int = 2025, nyc_only: bool = False) -> pd.DataFrame:
    """ESSA accountability per (entity, year, subgroup) — which subgroups
    triggered TSI/ATSI flags."""
    return load_table("accountability-status-by-subgroup", year=year, nyc_only=nyc_only)


def load_chronic_absenteeism(
    year: int = 2025,
    level: str = "EM",
    nyc_only: bool = False,
) -> pd.DataFrame:
    """Chronic-absenteeism rates broken out by demographic subgroup.

    Parameters
    ----------
    level : "EM" | "HS" | "ALL"
        Elementary/middle, high school, or both stacked.
    """
    if level == "EM":
        return load_table("acc-em-chronic-absenteeism", year=year, nyc_only=nyc_only)
    if level == "HS":
        return load_table("acc-hs-chronic-absenteeism", year=year, nyc_only=nyc_only)
    if level == "ALL":
        em = load_table("acc-em-chronic-absenteeism", year=year, nyc_only=nyc_only).assign(LEVEL="EM")
        hs = load_table("acc-hs-chronic-absenteeism", year=year, nyc_only=nyc_only).assign(LEVEL="HS")
        return pd.concat([em, hs], ignore_index=True)
    raise ValueError(f"level must be one of EM/HS/ALL, got {level!r}")


def load_hs_graduation_rate(year: int = 2025, nyc_only: bool = False) -> pd.DataFrame:
    """4/5/6-year cohort graduation rate by entity × subgroup × year."""
    return load_table("acc-hs-graduation-rate", year=year, nyc_only=nyc_only)


def load_hs_cccr(year: int = 2025, nyc_only: bool = False) -> pd.DataFrame:
    """College/Career/Civic Readiness rate (HS accountability indicator)."""
    return load_table("acc-hs-cccr", year=year, nyc_only=nyc_only)


def load_expenditures_per_pupil(year: int = 2025, nyc_only: bool = False) -> pd.DataFrame:
    """Per-pupil expenditures (federal/state/local breakdown when available)."""
    return load_table("expenditures-per-pupil", year=year, nyc_only=nyc_only)


def load_inexperienced_teachers(year: int = 2025, nyc_only: bool = False) -> pd.DataFrame:
    """Pct of inexperienced teachers and principals at the school."""
    return load_table("inexperienced-teachers-and-principals", year=year, nyc_only=nyc_only)


def load_out_of_certification(year: int = 2025, nyc_only: bool = False) -> pd.DataFrame:
    """Pct of teachers teaching out of their certification area."""
    return load_table("teachers-teaching-out-of-certification", year=year, nyc_only=nyc_only)


def load_annual_em_ela(year: int = 2025, nyc_only: bool = False) -> pd.DataFrame:
    """Annual NYS 3-8 ELA exam, fresher than the InfoHub cleaned version."""
    return load_table("annual-em-ela", year=year, nyc_only=nyc_only)


def load_annual_em_math(year: int = 2025, nyc_only: bool = False) -> pd.DataFrame:
    """Annual NYS 3-8 Math exam, fresher than the InfoHub cleaned version."""
    return load_table("annual-em-math", year=year, nyc_only=nyc_only)


def load_annual_em_science(year: int = 2025, nyc_only: bool = False) -> pd.DataFrame:
    """Annual NYS 4 & 8 Science exam (no equivalent in the existing exams module)."""
    return load_table("annual-em-science", year=year, nyc_only=nyc_only)


def load_annual_regents(year: int = 2025, nyc_only: bool = False) -> pd.DataFrame:
    """Annual Regents results, fresher than nyc-regents.csv."""
    return load_table("annual-regents-exams", year=year, nyc_only=nyc_only)


def load_total_cohort_regents(year: int = 2025, nyc_only: bool = False) -> pd.DataFrame:
    """Regents results aggregated by graduation cohort rather than test year."""
    return load_table("total-cohort-regents-exams", year=year, nyc_only=nyc_only)


# ----- batch helper -----

def warm_cache(year: int = 2025, slugs: Optional[Iterable[str]] = None) -> list[Path]:
    """Pre-extract a set of tables to feather. Useful from a setup script.

    Returns the list of feather paths created (or already present).
    """
    paths = []
    for slug in slugs or TABLES.keys():
        load_table(slug, year=year)
        paths.append(_feather_path(year, slug))
    return paths
