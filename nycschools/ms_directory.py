# NYC School Data
# Copyright (C) 2026.
#
# This program is free software: you can redistribute it and/or modify it under
# the terms of the GNU AFFERO GENERAL PUBLIC LICENSE (the "License") as
# published by the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
# ==============================================================================
"""NYC DOE annual Middle School Directory data.

Source: NYC DOE InfoHub "Middle School Directory Data" page
(https://infohub.nyced.org/reports/admissions-and-enrollment/directory-data),
which publishes one Excel file per fall admissions cycle ("Fall 2025"
covers admissions decisions for the 2025-26 school year).

The source xlsx is in wide format: each row is one school (DBN), with up
to 14 program columns per attribute (`admissionsmethod_prog{i}`,
`name_prog{i}`, `code_prog{i}`, `priority{p}_prog{i}` for p in 1..6).
NYC middle schools commonly offer multiple programs from one DBN, each
with its own admission method — e.g. M.S. 297 carries both a Screened
program and a Zone Priority program; M.S. 131 carries Zone Priority,
Language Criteria, Screened, and ASD/ACES Program programs.

This loader pivots to long format: one row per (DBN, program). That
makes the natural unit of analysis the program, not the school, which
matches how NYC's choice admissions actually work — families rank
programs, not schools, and the same school can be ranked twice via two
different programs.

The 10 distinct values seen in `admission_method`:
    Open · Zone Priority · Zoned Only · Screened ·
    Screened With Assessment · Language Criteria · Audition ·
    Talent Test · ASD/ACES Program ·
    D75 Special Education Inclusive Services

Priority strings are preserved verbatim because NYC's deferred-acceptance
match doesn't follow a strict importance cascade and the source phrasing
("Priority to ...", "Then to ...") is what families read.
"""
import re

import pandas as pd

# Each entry's value is the InfoHub xlsx URL for that fall admissions
# cycle. Like staffing, NYC DOE does not keep stable permalinks — check
# the InfoHub Directory Data page (linked in the module docstring) for
# newer years and append.
URLS = {
    2025: "https://infohub.nyced.org/docs/default-source/default-document-library/ose/fall-2025-middle-school-data.xlsx",
}

_DBN_RE = re.compile(r"^\d{2}[MXKQR]\d{3}$")

_MAX_PROGRAMS = 14
_MAX_PRIORITIES = 6


def load_ms_directory(ay: int = 2025, path=None) -> pd.DataFrame:
    """Read the MS Directory for the given fall admissions cycle.

    By default the InfoHub URL for `ay` is fetched. Pass `path` to read
    a previously-downloaded local xlsx instead — useful when the caller
    has done its own caching (e.g. nyc-schools-agentic's fetch_data.py
    downloads via requests so it can survive environments where
    pd.read_excel-over-URL hits SSL chain issues).

    Returns a long-format DataFrame with one row per (DBN, program):

        dbn, school_name, district, boro, address, neighborhood,
        gradespan, ay,
        program_index (1..14), program_name, program_code,
        admission_method,
        priority1, priority2, priority3, priority4, priority5, priority6

    Schools with one program contribute one row; schools with several
    programs contribute one row per program. Empty program slots are
    dropped — if a school only has program 1, only program 1 is in the
    output.

    DBN-validates each row; district-level rollups and footer rows
    (which lack a valid DBN) are dropped.
    """
    if path is None:
        if ay not in URLS:
            raise ValueError(
                f"unsupported ay={ay}; available: {sorted(URLS)}. "
                "Check the InfoHub Directory Data page for newer years and add to URLS."
            )
        path = URLS[ay]
    df = pd.read_excel(path, sheet_name="Data")

    df = df.rename(columns={"schooldbn": "dbn"})
    df["dbn"] = df["dbn"].astype(str)
    df = df[df["dbn"].apply(lambda d: bool(_DBN_RE.match(d)))]
    df["boro"] = df["dbn"].str[2]
    df["district"] = pd.to_numeric(df.get("district"), errors="coerce").astype("Int64")

    # School-level columns the long output carries on every row.
    school_cols = {
        "dbn": "dbn",
        "name": "school_name",
        "district": "district",
        "boro": "boro",
        "address": "address",
        "neighborhood": "neighborhood",
        "gradespan": "gradespan",
    }
    base = df[list(school_cols)].rename(columns=school_cols)

    # Pivot the per-program columns to long.
    rows = []
    for prog in range(1, _MAX_PROGRAMS + 1):
        method_col = f"admissionsmethod_prog{prog}"
        if method_col not in df.columns:
            continue
        prog_df = base.copy()
        prog_df["program_index"] = prog
        prog_df["program_name"] = df.get(f"name_prog{prog}")
        prog_df["program_code"] = df.get(f"code_prog{prog}")
        prog_df["admission_method"] = df[method_col]
        for p in range(1, _MAX_PRIORITIES + 1):
            prog_df[f"priority{p}"] = df.get(f"priority{p}_prog{prog}")
        rows.append(prog_df)

    long = pd.concat(rows, ignore_index=True)
    # Drop empty program slots (rows where the school had no program at
    # this index — admission_method is NaN).
    long = long[long["admission_method"].notna()].copy()
    long["ay"] = ay
    return long.sort_values(["dbn", "program_index"]).reset_index(drop=True)
