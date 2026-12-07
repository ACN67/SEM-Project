"""Validate the W8-W9 test evidence index against its schema and current files."""
from __future__ import annotations

import json
from pathlib import Path
import unittest

from jsonschema import Draft202012Validator, FormatChecker

ROOT = Path(__file__).resolve().parents[3]
EVIDENCE_DIR = ROOT / "doc/testing/W8-W9"


class W8W9EvidenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.document = json.loads(
            (EVIDENCE_DIR / "evidence.json").read_text(encoding="utf-8")
        )
        cls.schema = json.loads(
            (EVIDENCE_DIR / "evidence.schema.json").read_text(encoding="utf-8")
        )

    def test_document_matches_schema(self):
        Draft202012Validator(
            self.schema, format_checker=FormatChecker(),
        ).validate(self.document)

    def test_every_requirement_has_one_test_record(self):
        records = self.document["tests"]
        self.assertEqual(
            [record["test_id"] for record in records],
            [f"TC{number:02d}" for number in range(1, 18)],
        )
        covered = {
            requirement
            for record in records
            for requirement in record["requirements"]
        }
        self.assertEqual(
            covered,
            {*(f"R{number:02d}" for number in range(1, 14)),
             *(f"N{number:02d}" for number in range(1, 5))},
        )

    def test_local_evidence_paths_exist(self):
        for record in self.document["tests"]:
            for evidence in record["evidence"]:
                if evidence.startswith(("http://", "https://")):
                    continue
                with self.subTest(test_id=record["test_id"], evidence=evidence):
                    self.assertTrue((ROOT / evidence).exists(), evidence)

    def test_latest_regression_matches_the_baseline(self):
        latest = self.document["runs"][-1]
        self.assertEqual(latest["commit"], self.document["baseline"]["main_commit"])
        self.assertEqual(latest["result"], "PASS")
        self.assertGreaterEqual(latest["unit_tests"], 194)
        self.assertGreaterEqual(latest["contract_tests"], 6)
        self.assertEqual(latest["contract_schema_check"], "PASS")
        self.assertEqual(latest["static_check"], "PASS")

    def test_known_blockers_remain_visible(self):
        by_id = {record["test_id"]: record for record in self.document["tests"]}
        self.assertEqual(by_id["TC12"]["status"], "BLOCKED")
        self.assertEqual(by_id["TC14"]["status"], "NOT_RUN")
        self.assertEqual(
            {blocker["blocker_id"] for blocker in self.document["blockers"]},
            {
                "R12-STALE-SUMMARY",
                "R04-EVIDENCE",
                "REAL-MODEL",
                "DEPLOYMENT-ACCEPTANCE",
            },
        )
        declared = " ".join(
            item
            for blocker in self.document["blockers"]
            for item in [blocker["blocker_id"], blocker["description"]]
        )
        self.assertIn("summary", declared)


if __name__ == "__main__":
    unittest.main()
