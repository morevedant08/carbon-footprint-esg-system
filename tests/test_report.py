"""
tests/test_report.py

Offline integration tests for Round 7 PDF report rebuild (no network requests).
Uses FastAPI TestClient and the app's report/prediction code directly.
"""

import base64
import os
import re
import sys
import unittest
import zlib

import pandas as pd
from fastapi.testclient import TestClient

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from backend.main import app
from backend.routes.predict import (
    REVENUE_95TH_PERCENTILE_USD,
    SCOPE12_95TH_PERCENTILE_TCO2E,
    _calculate_single_prediction,
)
from backend.schemas.scope3_schema import Scope3PredictionRequest
from reports.report_generator import DATA_PATH, get_commit_hash, lookup_company


def _decode_pdf_literal(raw_bytes: bytes) -> str:
    """Decodes PDF string literal escape sequences including octal codes (e.g. \\262 -> ²)."""
    text = raw_bytes.decode("cp1252", errors="replace")
    text = re.sub(
        r"\\([0-7]{1,3})",
        lambda m: bytes([int(m.group(1), 8)]).decode("cp1252", errors="replace"),
        text,
    )
    return text.replace(r"\(", "(").replace(r"\)", ")").replace("\\\\", "\\")


def extract_pdf_pages_and_text(pdf_bytes: bytes) -> tuple[int, str]:
    """Counts pages and extracts text from ReportLab PDF content streams cleanly."""
    pages = len(re.findall(rb"/Type\s*/Page\b(?!s)", pdf_bytes))
    extracted_lines = []

    for obj in pdf_bytes.split(b"endobj"):
        m = re.search(rb"<<(.*)>>\s*stream\r?\n(.*)endstream", obj, re.DOTALL)
        if not m:
            continue
        hdr, body = m.group(1), m.group(2)
        if b"/Subtype /Image" in hdr or b"/SMask" in hdr:
            continue
        data = body.strip()
        if b"/ASCII85Decode" in hdr:
            if not data.startswith(b"<~"):
                data = b"<~" + data
            if not data.endswith(b"~>"):
                data = data + b"~>"
            data = base64.a85decode(data, adobe=True)
        if b"/FlateDecode" in hdr:
            data = zlib.decompress(data)

        for block in re.findall(rb"BT(.*?)ET", data, re.DOTALL):
            # Group by individual Tj or [...] TJ drawing commands so words stay intact across wrapping
            for op in re.finditer(rb"(\[(?:\\.|[^\]])*\]\s*TJ|\((?:\\.|[^\\)])*\)\s*Tj)", block):
                tokens = re.findall(rb"\((?:\\.|[^\\)])*\)", op.group(0))
                segment = "".join(_decode_pdf_literal(tok[1:-1]) for tok in tokens)
                if segment.strip():
                    extracted_lines.append(segment.strip())

    # Collapse whitespace to make phrase assertions immune to column line-wrapping
    normalized_text = " ".join(" ".join(extracted_lines).split())
    return pages, normalized_text


class TestReportGeneration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)
        cls.df = pd.read_csv(os.path.join(PROJECT_ROOT, DATA_PATH))
        cls.reports_output_dir = os.path.join(PROJECT_ROOT, "reports", "output")
        cls.initial_output_files = (
            sorted(os.listdir(cls.reports_output_dir))
            if os.path.exists(cls.reports_output_dir)
            else []
        )

    @classmethod
    def tearDownClass(cls):
        # Ensure report generation did not leave files behind in reports/output
        current = (
            sorted(os.listdir(cls.reports_output_dir))
            if os.path.exists(cls.reports_output_dir)
            else []
        )
        assert current == cls.initial_output_files, (
            f"Unexpected file accumulation in reports/output: {current} vs {cls.initial_output_files}"
        )

    def _predict_for_company(self, company_name: str):
        row = lookup_company(self.df, company_name)
        req = Scope3PredictionRequest(
            company_name=str(row["company_name"]),
            scope_1=float(row["scope_1"]),
            scope_2=float(row["scope_2"]),
            sics_sector=str(row["sics_sector"]),
            jurisdiction=str(row["jurisdiction"]),
            revenue=float(row["revenue"]) if pd.notna(row["revenue"]) else None,
            employees=float(row["employees"]) if pd.notna(row["employees"]) else None,
            market_cap=float(row["market_cap"]) if pd.notna(row["market_cap"]) else None,
            ebitda=float(row["ebitda"]) if pd.notna(row["ebitda"]) else None,
        )
        return _calculate_single_prediction(req)

    def test_1_engie_company_pdf(self):
        """ENGIE -> 2-page PDF containing name, '80%', tier word, commit hash/unknown, data file name."""
        resp = self.client.post("/reports/generate", json={"company_name": "ENGIE"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.headers["content-type"], "application/pdf")
        self.assertTrue(resp.content.startswith(b"%PDF"))

        pages, text = extract_pdf_pages_and_text(resp.content)
        self.assertEqual(pages, 2, f"Expected 2 pages for company report, got {pages}")

        pred = self._predict_for_company("ENGIE")
        commit_hash = get_commit_hash()

        self.assertIn("ENGIE", text)
        self.assertIn("80%", text)
        self.assertIn(pred.reliability_tier, text)
        self.assertTrue(
            commit_hash in text or "unknown" in text,
            f"Expected commit hash '{commit_hash}' or 'unknown' in extracted text",
        )
        self.assertIn(DATA_PATH, text)
        text_lower = text.lower()
        self.assertNotIn("verified", text_lower)
        self.assertNotIn("audit-ready", text_lower)
        self.assertNotIn("compliance", text_lower)
        self.assertNotIn("total scope", text_lower)

    def test_2_ambiguous_company_returns_409_without_pdf(self):
        """Substring matching multiple companies -> HTTP 409 with candidates list (max 10); no PDF."""
        resp = self.client.post("/reports/generate", json={"company_name": "corp"})
        self.assertEqual(resp.status_code, 409)
        self.assertFalse(resp.content.startswith(b"%PDF"))
        data = resp.json()
        self.assertIn("detail", data)
        self.assertIn("candidates", data)
        self.assertIsInstance(data["candidates"], list)
        self.assertGreater(len(data["candidates"]), 1)
        self.assertLessEqual(len(data["candidates"]), 10)

    def test_3_unknown_company_returns_404(self):
        """Company name with no matches -> HTTP 404."""
        resp = self.client.post(
            "/reports/generate",
            json={"company_name": "Nonexistent Synthetic Omega 99999 Corp"},
        )
        self.assertEqual(resp.status_code, 404)
        self.assertFalse(resp.content.startswith(b"%PDF"))
        self.assertIn("detail", resp.json())

    def test_4_portfolio_pdf_excludes_misleading_claims(self):
        """Portfolio PDF must not contain 'verified', 'audit-ready', 'Compliance', or 'Total Scope'."""
        resp = self.client.post("/reports/generate", json={})
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.content.startswith(b"%PDF"))

        pages, text = extract_pdf_pages_and_text(resp.content)
        self.assertIn(pages, (1, 2), f"Expected 1-2 pages for portfolio report, got {pages}")

        text_lower = text.lower()
        self.assertNotIn("verified", text_lower)
        self.assertNotIn("audit-ready", text_lower)
        self.assertNotIn("compliance", text_lower)
        self.assertNotIn("total scope", text_lower)
        self.assertIn(DATA_PATH, text)
        text_lower = text.lower()
        self.assertNotIn("verified", text_lower)
        self.assertNotIn("audit-ready", text_lower)
        self.assertNotIn("compliance", text_lower)
        self.assertNotIn("total scope", text_lower)

    def test_5_tier_and_basis_match_live_prediction(self):
        """Tier word and reliability_tier_basis in PDF must equal _calculate_single_prediction output."""
        for company in [
            "DERICHEBOURG",
            "Aarti Industries Ltd",
            "Japan Metropolitan Fund Investment",
        ]:
            with self.subTest(company=company):
                resp = self.client.post("/reports/generate", json={"company_name": company})
                self.assertEqual(resp.status_code, 200)
                pages, text = extract_pdf_pages_and_text(resp.content)
                self.assertEqual(pages, 2)

                pred = self._predict_for_company(company)
                self.assertIn(pred.reliability_tier, text)
                self.assertIsNotNone(pred.reliability_tier_basis)
                self.assertIn(" ".join(pred.reliability_tier_basis.split()), text)

    def test_6_above_95th_percentile_includes_extrapolation_note_and_low_tier(self):
        """A dataset company exceeding the 95th percentile must show extrapolation_note and tier 'low'."""
        above_95 = self.df[
            (self.df["revenue"] > REVENUE_95TH_PERCENTILE_USD)
            | ((self.df["scope_1"] + self.df["scope_2"]) > SCOPE12_95TH_PERCENTILE_TCO2E)
        ]
        self.assertFalse(above_95.empty, "Expected >95th percentile rows in clean dataset")
        # Pick a non-ENGIE >95th percentile company (or fallback to first row)
        non_engie = above_95[above_95["company_name"] != "ENGIE"]
        target_company = str(non_engie.iloc[0]["company_name"] if not non_engie.empty else above_95.iloc[0]["company_name"])

        resp = self.client.post("/reports/generate", json={"company_name": target_company})
        self.assertEqual(resp.status_code, 200)
        pages, text = extract_pdf_pages_and_text(resp.content)
        self.assertEqual(pages, 2)

        pred = self._predict_for_company(target_company)
        self.assertTrue(pred.extrapolation_warning)
        self.assertEqual(pred.reliability_tier, "low")
        self.assertIsNotNone(pred.extrapolation_note)
        self.assertIn(" ".join(pred.extrapolation_note.split()), text)
        self.assertIn("low", text)


if __name__ == "__main__":
    unittest.main()
