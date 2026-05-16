# NYC School Data
# Copyright (C) 2026.
#
# This program is free software: you can redistribute it and/or modify it under
# the terms of the GNU AFFERO GENERAL PUBLIC LICENSE (the "License") as
# published by the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
# ==============================================================================
"""NYC DOE annual Guidance Counselor + Social Worker reporting.

Source: NYC DOE InfoHub Guidance Counselor Reporting page
(https://infohub.nyced.org/reports/government-reports/guidance-counselor-reporting),
which publishes one Excel file per academic year listing per-school FTE
counts for guidance counselors and social workers.

One row per active DOE school. Counts are FTE (fractional — a 0.4 FTE
shared counselor counts as 0.4). The Excel's "Total GC & SW" column
includes assistant-type roles (ATRs, School Response Clinicians, High
Needs Counselors, Single Shepherds, Bridging-the-Gap SWs) on top of the
two main categories, so it's typically slightly higher than `total_gc + total_sw`.

Pair with school enrollment to compute pupils-per-counselor / pupils-
per-social-worker ratios — the American School Counselor Association
recommends 250:1 as a target.
"""
import re

import pandas as pd

# Most-recent file at the time of writing. NYC DOE doesn't keep stable
# permalinks — each year's file lives at a new URL on the InfoHub
# document library. Check the InfoHub page for newer years.
URLS = {
    2025: "https://infohub.nyced.org/docs/default-source/default-document-library/2025-26---gc-and-sw-report---reporting-spreadsheet-020926.xlsx",
    2024: "https://infohub.nyced.org/docs/default-source/default-document-library/2024-25-gc-and-sw-report---reporting-spreadsheet-021025.xlsx",
    2023: "https://infohub.nyced.org/docs/default-source/default-document-library/2023-24-gc-and-sw-report-reporting-spreadsheet.xlsx",
    2022: "https://infohub.nyced.org/docs/default-source/default-document-library/2022-23---gc-and-sw---reporting-spreadsheet.xlsx",
}

_DBN_RE = re.compile(r"^\d{2}[MXKQR]\d{3}$")


_RENAME = {
    "DBN": "dbn",
    "School Name": "school_name",
    "Location Type": "location_type",
    "Total GC": "total_gc",
    "Total SW": "total_sw",
    "Full-time GC": "full_time_gc",
    "Full-Time SW": "full_time_sw",
    "Part-time GC": "part_time_gc",
    "Part-Time SW": "part_time_sw",
    "Bilingual GC": "bilingual_gc",
    "Bilingual SW": "bilingual_sw",
    "GC Serving More than One Location": "gc_serving_multiple_locations",
    "SW Serving More than One Location": "sw_serving_multiple_locations",
    "High Needs SW": "high_needs_sw",
    "High Needs GC": "high_needs_gc",
    "Bridging the Gap": "bridging_the_gap_sw",
    "School Response Clinician": "school_response_clinician",
    "Single Shepherd": "single_shepherd",
    "Future Ready NYC": "future_ready_nyc",
    "Career Readiness Modern Youth Apprenticeship": "career_readiness_mya",
    "Pathways Advising": "pathways_advising",
    "School Psychologist Providing Mandated Counseling": "school_psychologist_mandated",
    "CBO Partner for Mental Health Support": "cbo_partner_mental_health",
    "Ratio GC & SW": "ratio_gc_sw",
    "Ratio GC Only": "ratio_gc_only",
    "Ratio SW Only": "ratio_sw_only",
}


def load_staffing(ay: int = 2025) -> pd.DataFrame:
    """Read the GC + SW staffing report for the given academic year.

    Returns one row per school with FTE counts plus DOE-computed pupil
    ratios. Column highlights:
        dbn, school_name, location_type, ay
        total_gc_sw       — combined FTE (incl. assistant roles)
        total_gc, total_sw — main category FTEs
        full_time_gc, full_time_sw, part_time_gc, part_time_sw
        enrollment        — same-year enrollment used by DOE for ratios
        ratio_gc_sw       — pupils per (GC + SW) FTE, DOE-computed
        ratio_gc_only, ratio_sw_only — pupils per single-category FTE

    Rows that aren't valid school DBNs (district-level rollups, footers,
    blank summary rows) are dropped.
    """
    if ay not in URLS:
        raise ValueError(
            f"unsupported ay={ay}; available: {sorted(URLS)}. "
            "Check the InfoHub page for newer years and add to URLS."
        )
    # First-sheet is most robust — sheet name shifts year over year
    # ("2025-26 GC & SW Data", etc.).
    df = pd.read_excel(URLS[ay], sheet_name=0)

    # The "Total ... GC & SW" column has a multi-line header — match by prefix.
    total_col = next(
        (c for c in df.columns if str(c).startswith("Total Guidance Counselors")),
        None,
    )
    enroll_col = next(
        (c for c in df.columns if str(c).endswith("SY Enrollment")), None,
    )
    df = df.rename(columns={**_RENAME,
                            total_col: "total_gc_sw",
                            enroll_col: "enrollment"})
    df["dbn"] = df["dbn"].astype(str)
    df = df[df["dbn"].apply(lambda d: bool(_DBN_RE.match(d)))]

    # Some numeric columns carry explanatory strings instead of values
    # for satellite-campus schools whose counts are reported under a
    # parent school (e.g. total_gc_sw = "GC and SW counts reflected on
    # 79M331"). Coerce to numeric; those rows become NaN.
    for col in (
        "total_gc_sw", "total_gc", "total_sw",
        "full_time_gc", "full_time_sw", "part_time_gc", "part_time_sw",
        "bilingual_gc", "bilingual_sw",
        "high_needs_gc", "high_needs_sw",
        "enrollment", "ratio_gc_sw", "ratio_gc_only", "ratio_sw_only",
    ):
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")

    df["ay"] = ay
    return df.reset_index(drop=True)
