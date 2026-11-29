"""
tests/test_reliability_tier.py

Unit tests for Round 6 reliability tier fix:
Tier is chosen strictly by the weakest matched segment R2 (or extrapolation warning / sub-0.10 segment),
not by the arithmetic mean (composite_r2).

Calls the prediction function directly without network requests.
Reads expected segment R2 values dynamically from data/processed/model_reliability_by_segment_clean.csv.
"""

import os
import sys
import unittest
import pandas as pd

# Ensure project root is in sys.path
PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from backend.routes.predict import _calculate_single_prediction, REVENUE_95TH_PERCENTILE_USD, SCOPE12_95TH_PERCENTILE_TCO2E
from backend.schemas.scope3_schema import Scope3PredictionRequest


class TestReliabilityTier(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        csv_path = os.path.join(PROJECT_ROOT, "data/processed/model_reliability_by_segment_clean.csv")
        cls.df_rel = pd.read_csv(csv_path)

    def _get_segment_r2(self, segment_type: str, segment_name: str) -> float:
        row = self.df_rel[
            (self.df_rel["segment_type"] == segment_type) &
            (self.df_rel["segment"].str.lower() == segment_name.strip().lower())
        ]
        self.assertFalse(row.empty, f"Segment '{segment_name}' of type '{segment_type}' not found in CSV")
        return float(row.iloc[0]["r2"])

    def test_case_1_transportation_japan_no_financials(self):
        """
        Sector Transportation, Japan, no financials:
        weakest = min(0.531, 0.530) = 0.530 >= 0.50 -> expect 'high'.
        """
        sec_r2 = self._get_segment_r2("Sector", "Transportation")
        jur_r2 = self._get_segment_r2("Jurisdiction", "Japan")
        weakest = min(sec_r2, jur_r2)
        self.assertGreaterEqual(weakest, 0.50, f"Expected weakest >= 0.50, got {weakest}")

        req = Scope3PredictionRequest(
            company_name="Japan Transport Co",
            scope_1=10000.0,
            scope_2=5000.0,
            sics_sector="Transportation",
            jurisdiction="Japan",
        )
        resp = _calculate_single_prediction(req)

        self.assertEqual(resp.reliability_tier, "high")
        self.assertEqual(resp.segment_reliability.reliability_tier, "high")
        self.assertIn("weakest matched segment is", resp.reliability_tier_basis)

    def test_case_2_extractives_france_no_financials(self):
        """
        Sector Extractives & Minerals Processing, France, no financials:
        weakest = min(0.273, 0.699) = 0.273 < 0.30 -> expect 'low'.
        (Previously was 'medium' under composite mean 0.486).
        """
        sec_r2 = self._get_segment_r2("Sector", "Extractives & Minerals Processing")
        jur_r2 = self._get_segment_r2("Jurisdiction", "France")
        weakest = min(sec_r2, jur_r2)
        self.assertLess(weakest, 0.30, f"Expected weakest < 0.30, got {weakest}")

        req = Scope3PredictionRequest(
            company_name="French Mining Corp",
            scope_1=50000.0,
            scope_2=20000.0,
            sics_sector="Extractives & Minerals Processing",
            jurisdiction="France",
        )
        resp = _calculate_single_prediction(req)

        self.assertEqual(resp.reliability_tier, "low")
        self.assertEqual(resp.segment_reliability.reliability_tier, "low")
        self.assertIn("weakest matched segment is", resp.reliability_tier_basis)
        self.assertIn("Extractives & Minerals Processing", resp.reliability_tier_basis)

    def test_case_3_infrastructure_germany_large_revenue(self):
        """
        Sector Infrastructure, Germany, revenue 25e9 (Large quartile, R2 -0.047):
        Matched segment R2 (-0.047) is below 0.10 -> expect 'low'.
        (Previously was 'medium' under composite mean 0.374 despite no_better_than_average: true).
        """
        large_r2 = self._get_segment_r2("Company Size (Revenue Quartile)", "Large")
        self.assertLess(large_r2, 0.10, f"Expected Large quartile R2 < 0.10, got {large_r2}")

        req = Scope3PredictionRequest(
            company_name="German Infra Giant",
            scope_1=80000.0,
            scope_2=30000.0,
            sics_sector="Infrastructure",
            jurisdiction="Germany",
            revenue=25_000_000_000.0,
            employees=80000.0,
            market_cap=20_000_000_000.0,
            ebitda=3_000_000_000.0,
        )
        resp = _calculate_single_prediction(req)

        self.assertTrue(resp.no_better_than_average)
        self.assertEqual(resp.reliability_tier, "low")
        self.assertEqual(resp.segment_reliability.reliability_tier, "low")
        self.assertEqual(resp.reliability_tier_basis, "segment R2 below 0.10")

    def test_case_4_resource_transformation_usa_no_financials(self):
        """
        Sector Resource Transformation, USA, no financials:
        weakest = min(0.444, 0.246) = 0.246 < 0.30 -> expect 'low'.
        """
        sec_r2 = self._get_segment_r2("Sector", "Resource Transformation")
        jur_r2 = self._get_segment_r2("Jurisdiction", "United States of America")
        weakest = min(sec_r2, jur_r2)
        self.assertLess(weakest, 0.30, f"Expected weakest < 0.30, got {weakest}")

        req = Scope3PredictionRequest(
            company_name="US Resource Co",
            scope_1=25000.0,
            scope_2=10000.0,
            sics_sector="Resource Transformation",
            jurisdiction="United States of America",
        )
        resp = _calculate_single_prediction(req)

        self.assertEqual(resp.reliability_tier, "low")
        self.assertEqual(resp.segment_reliability.reliability_tier, "low")
        self.assertIn("weakest matched segment is", resp.reliability_tier_basis)
        self.assertIn("United States of America", resp.reliability_tier_basis)

    def test_case_5_extrapolation_above_95th_percentile(self):
        """
        Any company above the 95th percentile of revenue or Scope 1+2:
        Rule 1 triggers -> expect 'low'.
        """
        # Test 5a: Revenue > 95th percentile
        req_rev = Scope3PredictionRequest(
            company_name="Mega Cap Global",
            scope_1=10000.0,
            scope_2=5000.0,
            sics_sector="Transportation",
            jurisdiction="Japan",
            revenue=REVENUE_95TH_PERCENTILE_USD * 1.5,
            employees=300000.0,
            market_cap=250_000_000_000.0,
            ebitda=30_000_000_000.0,
        )
        resp_rev = _calculate_single_prediction(req_rev)
        self.assertTrue(resp_rev.extrapolation_warning)
        self.assertEqual(resp_rev.reliability_tier, "low")
        self.assertEqual(resp_rev.segment_reliability.reliability_tier, "low")
        self.assertEqual(resp_rev.reliability_tier_basis, "extrapolation warning")

        # Test 5b: Scope 1+2 > 95th percentile
        req_emiss = Scope3PredictionRequest(
            company_name="Mega Emitter",
            scope_1=SCOPE12_95TH_PERCENTILE_TCO2E * 0.8,
            scope_2=SCOPE12_95TH_PERCENTILE_TCO2E * 0.4,
            sics_sector="Transportation",
            jurisdiction="Japan",
        )
        resp_emiss = _calculate_single_prediction(req_emiss)
        self.assertTrue(resp_emiss.extrapolation_warning)
        self.assertEqual(resp_emiss.reliability_tier, "low")
        self.assertEqual(resp_emiss.segment_reliability.reliability_tier, "low")
        self.assertEqual(resp_emiss.reliability_tier_basis, "extrapolation warning")


if __name__ == "__main__":
    unittest.main()
