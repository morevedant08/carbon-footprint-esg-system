"""
reports/report_generator.py

Minimal, traceable A4 PDF generator using ReportLab.
Produces either a 2-page company-level Scope 3 estimate report or a 1-2 page
portfolio model summary strictly from the _clean artifacts and the live
_calculate_single_prediction helper.

USAGE:
    python reports/report_generator.py
    python reports/report_generator.py --company "ENGIE"
"""

import argparse
from datetime import datetime, timezone
import json
import os
import re
import subprocess
import sys
import tempfile
from typing import Dict, List, Optional, Tuple
from xml.sax.saxutils import escape

import pandas as pd
from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.pdfgen import canvas as pdf_canvas
from reportlab.platypus import (
    HRFlowable,
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

DATA_PATH = "data/processed/scope3_final_corrected_usd_clean.csv"
COMPARISON_PATH = "data/processed/full_model_comparison_clean.csv"
RELIABILITY_PATH = "data/processed/model_reliability_by_segment_clean.csv"
COGEM_PATH = "data/processed/cogem_validation_clean.csv"
MODEL_CARD_PATH = "ml/model_artifacts/model_card.json"

# Single accent color + neutral grayscale palette
ACCENT = colors.HexColor("#1E3A5F")
ROW_ALT = colors.HexColor("#F5F7FA")
BORDER_COLOR = colors.HexColor("#D1D5DB")
DARK_TEXT = colors.HexColor("#111827")
MUTED_TEXT = colors.HexColor("#4B5563")
WARN_BG = colors.HexColor("#FEF9EC")
WARN_BORDER = colors.HexColor("#D97706")

LIMITATIONS = [
    "1. Self-reported, unaudited disclosures; totals mix reporting boundaries.",
    "2. Very large emitters are under-predicted; check the tier and warnings above.",
    "3. Reliability tiers are heuristic and the interval is empirical, with no coverage guarantee.",
    "4. Not valid for regulatory filing or assurance.",
]


class CompanyNotFoundError(Exception):
    """Raised when no company matches the requested name."""


class AmbiguousCompanyError(Exception):
    """Raised when a non-exact company query matches multiple rows."""

    def __init__(self, message: str, candidates: List[str]):
        super().__init__(message)
        self.candidates = candidates


def _resolve_path(rel_path: str) -> str:
    """Resolves a repository-relative path reliably regardless of cwd."""
    if os.path.exists(rel_path):
        return rel_path
    return os.path.join(PROJECT_ROOT, rel_path)


def get_commit_hash() -> str:
    """Returns commit hash from env var if set, else git rev-parse, else 'unknown'."""
    for var in (
        "GIT_COMMIT",
        "RENDER_GIT_COMMIT",
        "VERCEL_GIT_COMMIT_SHA",
        "GITHUB_SHA",
        "COMMIT_HASH",
    ):
        val = os.environ.get(var, "").strip()
        if val:
            is_full_hex = len(val) == 40 and all(c in "0123456789abcdefABCDEF" for c in val)
            return val[:7] if (is_full_hex and var != "GIT_COMMIT") else val
    try:
        res = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=PROJECT_ROOT,
            capture_output=True,
            text=True,
            timeout=2,
        )
        if res.returncode == 0 and res.stdout.strip():
            return res.stdout.strip()
    except Exception:
        pass
    return "unknown"


def clean_download_filename(company_name: Optional[str]) -> str:
    """Returns a standardized Scope3_Report_<name>_<date>.pdf filename."""
    date_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if company_name and company_name.strip():
        clean = re.sub(r"[^A-Za-z0-9._-]+", "_", company_name.strip()).strip("_")
        label = clean or "Company"
    else:
        label = "Portfolio"
    return f"Scope3_Report_{label}_{date_str}.pdf"


def lookup_company(df: pd.DataFrame, company_query: str) -> pd.Series:
    """
    Matches company_name strictly:
    1. Exact match (case-insensitive, trimmed).
    2. Contains match (case-insensitive literal substring).
    Raises CompanyNotFoundError on 0 matches and AmbiguousCompanyError on >1 non-exact matches.
    """
    query = company_query.strip()
    if not query:
        raise CompanyNotFoundError("Company name filter cannot be empty.")

    names = df["company_name"].astype(str)
    exact_matches = df[names.str.strip().str.lower() == query.lower()]
    if len(exact_matches) == 1:
        return exact_matches.iloc[0]
    if len(exact_matches) > 1:
        candidates = list(dict.fromkeys(exact_matches["company_name"].astype(str).tolist()))[:10]
        raise AmbiguousCompanyError(
            f"Multiple exact records match '{query}'.",
            candidates=candidates,
        )

    contains_matches = df[names.str.contains(query, case=False, na=False, regex=False)]
    if len(contains_matches) == 0:
        raise CompanyNotFoundError(
            f"No company matching '{query}' was found in {DATA_PATH}."
        )
    if len(contains_matches) > 1:
        candidates = list(dict.fromkeys(contains_matches["company_name"].astype(str).tolist()))[:10]
        raise AmbiguousCompanyError(
            f"Multiple companies ({len(contains_matches)}) match '{query}'. Select one candidate below.",
            candidates=candidates,
        )
    return contains_matches.iloc[0]


def _load_artifacts() -> Dict[str, object]:
    """Loads all _clean CSV/JSON artifacts and fails loudly if anything is missing."""
    required = [DATA_PATH, COMPARISON_PATH, RELIABILITY_PATH, COGEM_PATH, MODEL_CARD_PATH]
    resolved = {}
    for rel in required:
        full = _resolve_path(rel)
        if not os.path.exists(full):
            raise FileNotFoundError(f"Required clean artifact not found: {rel}")
        resolved[rel] = full

    df = pd.read_csv(resolved[DATA_PATH])
    comp_df = pd.read_csv(resolved[COMPARISON_PATH])
    rel_df = pd.read_csv(resolved[RELIABILITY_PATH])
    cogem_df = pd.read_csv(resolved[COGEM_PATH])

    with open(resolved[MODEL_CARD_PATH], "r", encoding="utf-8") as f:
        model_card = json.load(f)

    xgb_rows = comp_df[comp_df["Model"].astype(str).str.contains("XGBoost", case=False, na=False)]
    if xgb_rows.empty:
        raise ValueError(f"No XGBoost row found in {COMPARISON_PATH}")
    xgb_row = xgb_rows.iloc[0]

    hc_mask = cogem_df["headline_included"].astype(str).str.strip().str.lower() == "true"
    hc_df = cogem_df[hc_mask]
    if hc_df.empty:
        raise ValueError(f"No headline_included == True rows found in {COGEM_PATH}")

    cogem_count = int(len(hc_df))
    cogem_median_times_off = float(hc_df["times_off"].median())
    cogem_in_range_count = int(
        (hc_df["in_reliability_range"].astype(str).str.strip().str.lower() == "true").sum()
    )

    return {
        "df": df,
        "comp_df": comp_df,
        "rel_df": rel_df,
        "model_card": model_card,
        "xgb_row": xgb_row,
        "cogem_summary": {
            "count": cogem_count,
            "median_times_off": cogem_median_times_off,
            "in_range_count": cogem_in_range_count,
        },
    }


def _fmt_tco2e(val: Optional[float]) -> str:
    if val is None or pd.isna(val):
        return "N/A"
    return f"{float(val):,.2f}"


def _fmt_usd(val: Optional[float]) -> str:
    if val is None or pd.isna(val):
        return "Not provided"
    num = float(val)
    if abs(num) >= 1e9:
        return f"${num:,.0f} ({num / 1e9:.2f}B USD)"
    if abs(num) >= 1e6:
        return f"${num:,.0f} ({num / 1e6:.2f}M USD)"
    return f"${num:,.0f} USD"


def _fmt_count(val: Optional[float]) -> str:
    if val is None or pd.isna(val):
        return "Not provided"
    return f"{float(val):,.0f}"


def _make_table(
    rows: List[List[object]],
    col_widths: List[float],
    header_bg=ACCENT,
    font_size: float = 8.5,
    right_align_cols: Optional[Tuple[int, ...]] = None,
) -> Table:
    t = Table(rows, colWidths=col_widths, repeatRows=1)
    style = [
        ("BACKGROUND", (0, 0), (-1, 0), header_bg),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTNAME", (0, 1), (-1, -1), "Helvetica"),
        ("FONTSIZE", (0, 0), (-1, -1), font_size),
        ("GRID", (0, 0), (-1, -1), 0.4, BORDER_COLOR),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, ROW_ALT]),
        ("TOPPADDING", (0, 0), (-1, -1), 4.5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4.5),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("ALIGN", (0, 0), (-1, -1), "LEFT"),
    ]
    if right_align_cols:
        for col_idx in right_align_cols:
            style.append(("ALIGN", (col_idx, 0), (col_idx, -1), "RIGHT"))
    t.setStyle(TableStyle(style))
    return t


def _lookup_segment_count(rel_df: pd.DataFrame, segment_type: str, segment_name: str) -> Optional[int]:
    match = rel_df[
        (rel_df["segment_type"] == segment_type)
        & (rel_df["segment"].astype(str).str.strip().str.lower() == segment_name.strip().lower())
    ]
    if match.empty and segment_type == "Jurisdiction":
        match = rel_df[
            (rel_df["segment_type"] == "Jurisdiction")
            & (rel_df["segment"].astype(str).str.strip() == "Other")
        ]
    if match.empty:
        return None
    return int(match.iloc[0]["n_companies"])


def _build_footer_drawer(provenance_line1: str, provenance_line2: str):
    def _draw_footer(canvas: pdf_canvas.Canvas, doc):
        canvas.saveState()
        page_w, _ = A4
        canvas.setStrokeColor(BORDER_COLOR)
        canvas.line(1.6 * cm, 1.55 * cm, page_w - 1.6 * cm, 1.55 * cm)
        canvas.setFillColor(MUTED_TEXT)
        canvas.setFont("Helvetica", 7)
        canvas.drawString(1.6 * cm, 1.2 * cm, provenance_line1)
        canvas.drawString(1.6 * cm, 0.85 * cm, provenance_line2)
        canvas.drawRightString(page_w - 1.6 * cm, 0.85 * cm, f"Page {doc.page}")
        canvas.restoreState()

    return _draw_footer


def _append_limitations(elements: list, heading_style: ParagraphStyle, body_style: ParagraphStyle):
    elements.append(Paragraph("Limitations", heading_style))
    elements.append(HRFlowable(width="100%", thickness=0.6, color=BORDER_COLOR, spaceAfter=5))
    for bullet in LIMITATIONS:
        elements.append(Paragraph(escape(bullet), body_style))
        elements.append(Spacer(1, 2))


def _build_company_elements(row: pd.Series, artifacts: Dict[str, object], styles: Dict[str, ParagraphStyle]) -> list:
    from backend.routes.predict import _calculate_single_prediction
    from backend.schemas.scope3_schema import Scope3PredictionRequest

    company_name = str(row["company_name"])
    sector = str(row["sics_sector"])
    jurisdiction = str(row["jurisdiction"])
    reporting_year = str(int(row["reporting_year"])) if pd.notna(row.get("reporting_year")) else "N/A"

    rev = float(row["revenue"]) if pd.notna(row.get("revenue")) else None
    emp = float(row["employees"]) if pd.notna(row.get("employees")) else None
    mc = float(row["market_cap"]) if pd.notna(row.get("market_cap")) else None
    eb = float(row["ebitda"]) if pd.notna(row.get("ebitda")) else None

    req = Scope3PredictionRequest(
        company_name=company_name,
        scope_1=float(row["scope_1"]),
        scope_2=float(row["scope_2"]),
        sics_sector=sector,
        jurisdiction=jurisdiction,
        revenue=rev,
        employees=emp,
        market_cap=mc,
        ebitda=eb,
    )
    pred = _calculate_single_prediction(req)

    rel_df = artifacts["rel_df"]
    xgb_row = artifacts["xgb_row"]
    model_card = artifacts["model_card"]
    cogem = artifacts["cogem_summary"]

    elements = []
    # --- PAGE 1: THIS COMPANY ---
    elements.append(Paragraph("Scope 3 Estimate Report", styles["title"]))
    elements.append(Paragraph("Decision-support estimate for corporate Scope 3 emissions", styles["subtitle"]))
    elements.append(HRFlowable(width="100%", thickness=1.0, color=ACCENT, spaceAfter=8))

    header_rows = [
        [
            Paragraph("<b>Company</b>", styles["cell"]),
            Paragraph(escape(company_name), styles["cell"]),
            Paragraph("<b>Reporting year</b>", styles["cell"]),
            Paragraph(escape(reporting_year), styles["cell"]),
        ],
        [
            Paragraph("<b>Sector</b>", styles["cell"]),
            Paragraph(escape(sector), styles["cell"]),
            Paragraph("<b>Jurisdiction</b>", styles["cell"]),
            Paragraph(escape(jurisdiction), styles["cell"]),
        ],
    ]
    header_table = Table(header_rows, colWidths=[2.8 * cm, 7.2 * cm, 2.8 * cm, 5.0 * cm])
    header_table.setStyle(
        TableStyle(
            [
                ("GRID", (0, 0), (-1, -1), 0.4, BORDER_COLOR),
                ("BACKGROUND", (0, 0), (0, -1), ROW_ALT),
                ("BACKGROUND", (2, 0), (2, -1), ROW_ALT),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ]
        )
    )
    elements.append(header_table)
    elements.append(Spacer(1, 5))

    training_notice = (
        "This company is part of the model's training data, so this estimate is optimistic "
        "and is not a test of the model."
    )
    notice_tbl = Table([[Paragraph(escape(training_notice), styles["cell"])]], colWidths=[17.8 * cm])
    notice_tbl.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), ROW_ALT),
                ("BOX", (0, 0), (-1, -1), 0.6, ACCENT),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ("LEFTPADDING", (0, 0), (-1, -1), 7),
                ("RIGHTPADDING", (0, 0), (-1, -1), 7),
            ]
        )
    )
    elements.append(notice_tbl)
    elements.append(Spacer(1, 8))

    elements.append(Paragraph("Reported vs estimated", styles["h2"]))
    elements.append(HRFlowable(width="100%", thickness=0.6, color=BORDER_COLOR, spaceAfter=5))

    if pred.interval_ratio is not None:
        interval_text = (
            f"80% range: {_fmt_tco2e(pred.ci_lower_tco2e)} to {_fmt_tco2e(pred.ci_upper_tco2e)} tCO2e "
            f"(range spans about {pred.interval_ratio:g} times)"
        )
    else:
        interval_text = (
            f"80% range: {_fmt_tco2e(pred.ci_lower_tco2e)} to {_fmt_tco2e(pred.ci_upper_tco2e)} tCO2e"
        )

    rv_rows = [
        ["Metric", "Value (tCO2e)", "Basis / 80% Range"],
        [
            "Reported Scope 1",
            _fmt_tco2e(row["scope_1"]),
            Paragraph("Self-reported dataset disclosure", styles["cell"]),
        ],
        [
            "Reported Scope 2",
            _fmt_tco2e(row["scope_2"]),
            Paragraph("Self-reported dataset disclosure", styles["cell"]),
        ],
        [
            "Reported Scope 3",
            _fmt_tco2e(row["scope_3"]),
            Paragraph("Self-reported dataset disclosure", styles["cell"]),
        ],
        [
            Paragraph("<b>Model estimate of Scope 3</b>", styles["cell"]),
            Paragraph(f"<b>{_fmt_tco2e(pred.predicted_scope3_tco2e)}</b>", styles["cell_right"]),
            Paragraph(escape(interval_text), styles["cell"]),
        ],
    ]
    elements.append(_make_table(rv_rows, [4.6 * cm, 3.6 * cm, 9.6 * cm], right_align_cols=(1,)))
    elements.append(Spacer(1, 8))

    elements.append(Paragraph("Reliability assessment", styles["h2"]))
    elements.append(HRFlowable(width="100%", thickness=0.6, color=BORDER_COLOR, spaceAfter=5))
    basis_str = pred.reliability_tier_basis or pred.reliability_note or ""
    rel_box_rows = [
        [
            Paragraph("<b>Reliability tier</b>", styles["cell"]),
            Paragraph(f"<b>{escape(pred.reliability_tier)}</b>", styles["cell"]),
        ],
        [
            Paragraph("<b>Tier basis</b>", styles["cell"]),
            Paragraph(escape(basis_str), styles["cell"]),
        ],
    ]
    rel_box = Table(rel_box_rows, colWidths=[3.6 * cm, 14.2 * cm])
    rel_box.setStyle(
        TableStyle(
            [
                ("BOX", (0, 0), (-1, -1), 0.8, ACCENT),
                ("INNERGRID", (0, 0), (-1, -1), 0.4, BORDER_COLOR),
                ("BACKGROUND", (0, 0), (0, -1), ROW_ALT),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ]
        )
    )
    elements.append(rel_box)

    active_warnings = []
    if pred.extrapolation_warning and pred.extrapolation_note:
        active_warnings.append(("Extrapolation warning", pred.extrapolation_note))
    if pred.no_better_than_average and pred.no_better_than_average_note:
        active_warnings.append(("Segment accuracy warning", pred.no_better_than_average_note))
    if pred.partial_financials_warning and pred.partial_financials_note:
        active_warnings.append(("Partial financials notice", pred.partial_financials_note))
    if pred.missing_financials_warning and pred.missing_financials_note:
        active_warnings.append(("Missing financials notice", pred.missing_financials_note))

    if active_warnings:
        elements.append(Spacer(1, 8))
        elements.append(Paragraph("Warnings", styles["h2"]))
        elements.append(HRFlowable(width="100%", thickness=0.6, color=BORDER_COLOR, spaceAfter=5))
        warn_rows = [
            [Paragraph(f"<b>{escape(label)}:</b> {escape(note)}", styles["cell"])]
            for label, note in active_warnings
        ]
        warn_tbl = Table(warn_rows, colWidths=[17.8 * cm])
        warn_tbl.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, -1), WARN_BG),
                    ("BOX", (0, 0), (-1, -1), 0.6, WARN_BORDER),
                    ("INNERGRID", (0, 0), (-1, -1), 0.3, BORDER_COLOR),
                    ("TOPPADDING", (0, 0), (-1, -1), 4.5),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 4.5),
                    ("LEFTPADDING", (0, 0), (-1, -1), 6),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                ]
            )
        )
        elements.append(warn_tbl)

    elements.append(Spacer(1, 8))
    elements.append(Paragraph("Inputs used", styles["h2"]))
    elements.append(HRFlowable(width="100%", thickness=0.6, color=BORDER_COLOR, spaceAfter=5))

    fin_status = (
        "Yes (used_real_financials = True; all 4 financial fields present)"
        if pred.used_real_financials
        else "No (used_real_financials = False; model uses missing-financials baseline)"
    )
    inputs_rows = [
        ["Input group / field", "Value in dataset row", "Used by model"],
        ["Scope 1 / Scope 2 (tCO2e)", f"{_fmt_tco2e(row['scope_1'])} / {_fmt_tco2e(row['scope_2'])}", "Yes"],
        ["SICS Sector / Jurisdiction", Paragraph(escape(f"{sector} / {jurisdiction}"), styles["cell"]), "Yes"],
        ["Revenue (USD)", _fmt_usd(rev), "Yes" if pred.used_real_financials else "No"],
        ["Employees", _fmt_count(emp), "Yes" if pred.used_real_financials else "No"],
        ["Market cap (USD)", _fmt_usd(mc), "Yes" if pred.used_real_financials else "No"],
        ["EBITDA (USD)", _fmt_usd(eb), "Yes" if pred.used_real_financials else "No"],
        [
            Paragraph("<b>Financials active status</b>", styles["cell"]),
            Paragraph(escape(fin_status), styles["cell"]),
            "True" if pred.used_real_financials else "False",
        ],
    ]
    elements.append(_make_table(inputs_rows, [4.6 * cm, 10.6 * cm, 2.6 * cm], font_size=8.0))

    # --- PAGE 2: HOW FAR TO TRUST IT ---
    elements.append(PageBreak())
    elements.append(Paragraph("How far to trust it", styles["title_p2"]))
    elements.append(HRFlowable(width="100%", thickness=1.0, color=ACCENT, spaceAfter=8))

    seg = pred.segment_reliability
    sector_n = _lookup_segment_count(rel_df, "Sector", seg.sector)
    jur_n = _lookup_segment_count(rel_df, "Jurisdiction", seg.jurisdiction)
    jur_is_listed = not rel_df[
        (rel_df["segment_type"] == "Jurisdiction")
        & (rel_df["segment"].astype(str).str.strip().str.lower() == seg.jurisdiction.strip().lower())
    ].empty
    jur_label = seg.jurisdiction if jur_is_listed else f"{seg.jurisdiction} (Other group)"

    if pred.used_real_financials and seg.revenue_quartile_r2 is not None:
        rev_label = seg.revenue_quartile
        rev_r2_str = f"{seg.revenue_quartile_r2:.3f}"
        rev_n = _lookup_segment_count(rel_df, "Company Size (Revenue Quartile)", seg.revenue_quartile)
        rev_n_str = str(rev_n) if rev_n is not None else "N/A"
    else:
        rev_label = "revenue not used"
        rev_r2_str = "N/A"
        rev_n_str = "N/A"

    elements.append(Paragraph("Matched segment reliability", styles["h2"]))
    elements.append(HRFlowable(width="100%", thickness=0.6, color=BORDER_COLOR, spaceAfter=5))
    seg_rows = [
        ["Segment type", "Matched segment", "Out-of-fold R2", "Companies"],
        [
            "Sector",
            Paragraph(escape(seg.sector), styles["cell"]),
            f"{seg.sector_r2:.3f}",
            str(sector_n) if sector_n is not None else str(seg.historical_samples),
        ],
        [
            "Jurisdiction",
            Paragraph(escape(jur_label), styles["cell"]),
            f"{seg.jurisdiction_r2:.3f}",
            str(jur_n) if jur_n is not None else "N/A",
        ],
        [
            "Revenue quartile",
            Paragraph(escape(rev_label), styles["cell"]),
            rev_r2_str,
            rev_n_str,
        ],
    ]
    elements.append(_make_table(seg_rows, [3.8 * cm, 8.4 * cm, 3.0 * cm, 2.6 * cm], right_align_cols=(2, 3)))
    elements.append(Spacer(1, 10))

    elements.append(Paragraph("Model and validation benchmarks", styles["h2"]))
    elements.append(HRFlowable(width="100%", thickness=0.6, color=BORDER_COLOR, spaceAfter=5))

    xgb_line = (
        f"Deployed model ({xgb_row['Model']}, xgboost {model_card.get('xgboost_version', 'unknown')}, "
        f"scikit-learn {model_card.get('scikit_learn_version', 'unknown')}): "
        f"overall 5-fold CV R2 = {float(xgb_row['CV R2 mean']):.4f} "
        f"(std {float(xgb_row['CV R2 std']):.4f}), held-out Test R2 = {float(xgb_row['Test R2']):.4f}, "
        f"Test MAE = {float(xgb_row['Test MAE']):.4f}."
    )
    cogem_line = (
        f"Independent check ({COGEM_PATH}, headline_included = True): "
        f"{cogem['count']} companies evaluated, median error = {cogem['median_times_off']:.2f} times off, "
        f"{cogem['in_range_count']} of {cogem['count']} inside the 80% empirical range."
    )
    elements.append(Paragraph(escape(xgb_line), styles["body"]))
    elements.append(Spacer(1, 5))
    elements.append(Paragraph(escape(cogem_line), styles["body"]))
    elements.append(Spacer(1, 12))

    _append_limitations(elements, styles["h2"], styles["body"])
    return elements


def _build_portfolio_elements(artifacts: Dict[str, object], styles: Dict[str, ParagraphStyle]) -> list:
    df = artifacts["df"]
    comp_df = artifacts["comp_df"]
    rel_df = artifacts["rel_df"]
    xgb_row = artifacts["xgb_row"]
    model_card = artifacts["model_card"]
    cogem = artifacts["cogem_summary"]

    n_companies = int(len(df))
    n_sectors = int(df["sics_sector"].nunique())
    n_jurisdictions = int(df["jurisdiction"].nunique())

    elements = []
    elements.append(Paragraph("Scope 3 Model Summary", styles["title"]))
    elements.append(Paragraph("Dataset coverage, cross-validation comparison, segment reliability, and data limits", styles["subtitle"]))
    elements.append(HRFlowable(width="100%", thickness=1.0, color=ACCENT, spaceAfter=8))

    elements.append(Paragraph("Dataset coverage", styles["h2"]))
    elements.append(HRFlowable(width="100%", thickness=0.6, color=BORDER_COLOR, spaceAfter=4))
    cov_rows = [
        ["Metric", "Count"],
        ["Companies in clean dataset", f"{n_companies:,}"],
        ["SICS sectors covered", str(n_sectors)],
        ["Jurisdictions covered", str(n_jurisdictions)],
    ]
    elements.append(_make_table(cov_rows, [11.8 * cm, 6.0 * cm], font_size=8.0, right_align_cols=(1,)))
    elements.append(Spacer(1, 8))

    elements.append(Paragraph("Model comparison (5-fold CV)", styles["h2"]))
    elements.append(HRFlowable(width="100%", thickness=0.6, color=BORDER_COLOR, spaceAfter=4))
    comp_sorted = comp_df.sort_values("CV R2 mean", ascending=False)
    comp_rows = [list(comp_sorted.columns)]
    for _, r in comp_sorted.iterrows():
        comp_rows.append(
            [
                str(r["Model"]),
                f"{float(r['Test R2']):.4f}",
                f"{float(r['Test MAE']):.4f}",
                f"{float(r['CV R2 mean']):.4f}",
                f"{float(r['CV R2 std']):.4f}",
                f"{float(r['Train time (s)']):.2f}",
            ]
        )
    elements.append(
        _make_table(
            comp_rows,
            [5.8 * cm, 2.4 * cm, 2.4 * cm, 2.6 * cm, 2.4 * cm, 2.2 * cm],
            font_size=7.8,
            right_align_cols=(1, 2, 3, 4, 5),
        )
    )
    elements.append(Spacer(1, 4))
    elements.append(
        Paragraph(
            escape(
                f"Deployed model ({xgb_row['Model']}, xgboost {model_card.get('xgboost_version', 'unknown')}, "
                f"scikit-learn {model_card.get('scikit_learn_version', 'unknown')}): "
                f"CV R2 = {float(xgb_row['CV R2 mean']):.4f}. "
                f"Independent check ({COGEM_PATH}, headline_included = True): "
                f"n = {cogem['count']}, median = {cogem['median_times_off']:.2f} times off, "
                f"{cogem['in_range_count']} in 80% range."
            ),
            styles["note"],
        )
    )
    elements.append(Spacer(1, 6))

    elements.append(Paragraph("Out-of-fold R2 by segment", styles["h2"]))
    elements.append(HRFlowable(width="100%", thickness=0.6, color=BORDER_COLOR, spaceAfter=4))
    rel_rows = [["Segment type", "Segment", "Out-of-fold R2", "Companies"]]
    for _, r in rel_df.iterrows():
        rel_rows.append(
            [
                Paragraph(escape(str(r["segment_type"])), styles["cell_small"]),
                Paragraph(escape(str(r["segment"])), styles["cell_small"]),
                f"{float(r['r2']):.3f}",
                str(int(r["n_companies"])),
            ]
        )
    elements.append(
        _make_table(
            rel_rows,
            [4.8 * cm, 7.6 * cm, 2.8 * cm, 2.6 * cm],
            font_size=7.5,
            right_align_cols=(2, 3),
        )
    )
    elements.append(Spacer(1, 8))

    _append_limitations(elements, styles["h2"], styles["body"])
    return elements


def build_report(
    company_filter: Optional[str] = None,
    output_path: Optional[str] = None,
) -> str:
    """
    Generates a minimal, traceable A4 Scope 3 PDF report.
    If company_filter is provided, generates a 2-page company report using live
    prediction logic and strict lookup (raises CompanyNotFoundError / AmbiguousCompanyError).
    If company_filter is None/empty, generates a 1-2 page portfolio summary.
    Writes to a temporary file when output_path is omitted.
    """
    print(f"Data file: {DATA_PATH}")
    artifacts = _load_artifacts()

    matched_row = None
    if company_filter and company_filter.strip():
        matched_row = lookup_company(artifacts["df"], company_filter)

    if output_path is None:
        fd, temp_path = tempfile.mkstemp(prefix="Scope3_Report_", suffix=".pdf")
        os.close(fd)
        output_path = temp_path
    else:
        parent = os.path.dirname(os.path.abspath(output_path))
        if parent:
            os.makedirs(parent, exist_ok=True)

    base_styles = getSampleStyleSheet()
    styles = {
        "title": ParagraphStyle(
            "TitleCustom",
            parent=base_styles["Title"],
            fontName="Helvetica-Bold",
            fontSize=17,
            leading=21,
            textColor=ACCENT,
            alignment=TA_LEFT,
            spaceAfter=2,
        ),
        "title_p2": ParagraphStyle(
            "TitleP2",
            parent=base_styles["Title"],
            fontName="Helvetica-Bold",
            fontSize=15,
            leading=18,
            textColor=ACCENT,
            alignment=TA_LEFT,
            spaceAfter=3,
        ),
        "subtitle": ParagraphStyle(
            "SubtitleCustom",
            parent=base_styles["Normal"],
            fontName="Helvetica",
            fontSize=9,
            leading=12,
            textColor=MUTED_TEXT,
            alignment=TA_LEFT,
            spaceAfter=6,
        ),
        "h2": ParagraphStyle(
            "H2Custom",
            parent=base_styles["Heading2"],
            fontName="Helvetica-Bold",
            fontSize=11,
            leading=14,
            textColor=ACCENT,
            spaceBefore=4,
            spaceAfter=3,
        ),
        "body": ParagraphStyle(
            "BodyCustom",
            parent=base_styles["Normal"],
            fontName="Helvetica",
            fontSize=8.5,
            leading=12,
            textColor=DARK_TEXT,
            alignment=TA_LEFT,
        ),
        "note": ParagraphStyle(
            "NoteCustom",
            parent=base_styles["Normal"],
            fontName="Helvetica",
            fontSize=7.8,
            leading=10.5,
            textColor=MUTED_TEXT,
        ),
        "cell": ParagraphStyle(
            "CellCustom",
            parent=base_styles["Normal"],
            fontName="Helvetica",
            fontSize=8.0,
            leading=10.5,
            textColor=DARK_TEXT,
        ),
        "cell_right": ParagraphStyle(
            "CellRight",
            parent=base_styles["Normal"],
            fontName="Helvetica",
            fontSize=8.0,
            leading=10.5,
            textColor=DARK_TEXT,
            alignment=2,  # TA_RIGHT
        ),
        "cell_small": ParagraphStyle(
            "CellSmall",
            parent=base_styles["Normal"],
            fontName="Helvetica",
            fontSize=7.5,
            leading=9.5,
            textColor=DARK_TEXT,
        ),
    }

    if matched_row is not None:
        elements = _build_company_elements(matched_row, artifacts, styles)
    else:
        elements = _build_portfolio_elements(artifacts, styles)

    model_card = artifacts["model_card"]
    artifact_file = str(model_card.get("artifact_file", "ml/model_artifacts/scope3_xgboost_clean.pkl"))
    training_samples = model_card.get("training_samples", len(artifacts["df"]))
    commit_hash = get_commit_hash()
    generated_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

    provenance_line1 = (
        f"Data: {DATA_PATH} | Model: {artifact_file} | Training samples: {training_samples}"
    )
    provenance_line2 = f"Commit: {commit_hash} | Generated: {generated_utc}"
    draw_footer = _build_footer_drawer(provenance_line1, provenance_line2)

    doc = SimpleDocTemplate(
        output_path,
        pagesize=A4,
        topMargin=1.5 * cm,
        bottomMargin=1.9 * cm,
        leftMargin=1.6 * cm,
        rightMargin=1.6 * cm,
    )
    doc.build(elements, onFirstPage=draw_footer, onLaterPages=draw_footer)
    return output_path


def main():
    print(f"Data file: {DATA_PATH}")
    parser = argparse.ArgumentParser(description="Generate a decision-support Scope 3 PDF report.")
    parser.add_argument("--company", type=str, default=None, help="Company name to spotlight.")
    parser.add_argument("--output", type=str, default=None, help="Optional output PDF path.")
    args = parser.parse_args()

    resolved_data = _resolve_path(DATA_PATH)
    if not os.path.exists(resolved_data):
        print(f"ERROR: {DATA_PATH} not found. Run the data pipeline first.")
        sys.exit(1)

    output_path = build_report(company_filter=args.company, output_path=args.output)
    print(f"Report saved to: {output_path}")


if __name__ == "__main__":
    main()
