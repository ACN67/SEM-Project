"""HTTP layer tests via FastAPI TestClient (MemoryStore + fixture knowledge)."""
from __future__ import annotations

from decimal import Decimal
from io import BytesIO
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from pypdf import PdfReader, PdfWriter

from backend.app.api.routes import AppServices
from backend.app.config import Settings
from backend.app.export.pdf import PdfConverter
from backend.app.main import create_app
from backend.tests.unit.orchestration_helpers import build_stack, fixture_request


class ApiTestBase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        components = build_stack(self.root)
        settings = Settings(
            database_url=None, model_base_url=None, model_name=None,
            model_api_key=None, runtime_dir=self.root,
            admin_credential="test-credential", budget_cny=Decimal("100.00"),
            per_call_reserve_cny=Decimal("0.10"), top_k=10,
        )
        services = AppServices(
            store=components.store, catalog=components.catalog,
            knowledge=components.knowledge, orchestration=components.orchestration,
            settings=settings,
        )
        self.stack = services
        self.stack.clock = components.clock
        self.client = TestClient(create_app(settings, services=services, start_worker=False))


class AdminSessionTests(ApiTestBase):
    def test_login_requires_valid_credential(self):
        response = self.client.post(
            "/api/v1/admin/session", json={"credential": "wrong"},
        )
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["error"]["code"], "AUTH_REQUIRED")

    def test_session_roundtrip_and_logout(self):
        response = self.client.post(
            "/api/v1/admin/session", json={"credential": "test-credential"},
        )
        self.assertEqual(response.status_code, 204)
        cookie = response.headers.get("set-cookie") or ""
        self.assertIn("sem_admin", cookie)
        self.assertIn("HttpOnly", cookie)
        # Wrong-credential sessions never grant upload rights; the demo
        # knowledge refuses uploads with an explicit service error.
        upload = self.client.post(
            "/api/v1/documents",
            files={"file": ("资料.csv", "id,name\n1,示例\n".encode("utf-8"))},
            data={"metadata": '{"title":"资料","publisher":"机构","published_at":"2026-01-01"}'},
        )
        self.assertIn(upload.status_code, (503, 401))
        logout = self.client.delete("/api/v1/admin/session")
        self.assertEqual(logout.status_code, 204)


class TemplateAndDocumentTests(ApiTestBase):
    def test_template_listing_and_detail(self):
        listing = self.client.get("/api/v1/templates")
        self.assertEqual(listing.status_code, 200)
        body = listing.json()
        self.assertEqual(body["total"], 8)
        self.assertEqual(len({item["template_id"] for item in body["items"]}), 5)
        self.assertEqual(body["page"], 1)
        template = body["items"][0]
        detail = self.client.get(
            f"/api/v1/templates/{template['template_id']}/versions/{template['version']}",
        )
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.json()["template_id"], template["template_id"])
        missing = self.client.get("/api/v1/templates/none_v1/versions/1")
        self.assertEqual(missing.status_code, 404)
        self.assertEqual(missing.json()["error"]["code"], "TEMPLATE_NOT_FOUND")

    def test_documents_listing_and_missing_document(self):
        body = self.client.get("/api/v1/documents?limit=100").json()
        self.assertEqual(body["total"], len(body["items"]))
        self.assertGreater(body["total"], 0)  # demo documents seeded from the W5 pack
        missing = self.client.get("/api/v1/documents/doc_none")
        self.assertEqual(missing.status_code, 404)


class ReportLifecycleTests(ApiTestBase):
    def _create(self, key: str = "key-1", request: dict | None = None):
        response = self.client.post(
            "/api/v1/reports",
            json=request or fixture_request("R01"),
            headers={"Idempotency-Key": key},
        )
        self.assertEqual(response.status_code, 202, response.text)
        return response.json()

    def _run_to_completion(self, job_id: str) -> dict:
        for _ in range(40):
            self.stack.orchestration.run_cycle()
            body = self.client.get(f"/api/v1/jobs/{job_id}").json()
            if body["status"] in ("COMPLETED", "COMPLETED_WITH_WARNINGS", "FAILED", "CANCELLED"):
                return body
        raise AssertionError("job did not finish")

    def test_create_requires_idempotency_key_and_valid_payload(self):
        missing = self.client.post("/api/v1/reports", json=fixture_request("R01"))
        self.assertEqual(missing.status_code, 422)
        self.assertEqual(missing.json()["error"]["code"], "VALIDATION_ERROR")
        bad = fixture_request("R01")
        bad["period"] = {"from": "2025", "to": "2024"}
        invalid = self.client.post(
            "/api/v1/reports", json=bad, headers={"Idempotency-Key": "k"},
        )
        self.assertEqual(invalid.status_code, 422)
        self.assertTrue(invalid.json()["error"]["details"]["errors"])
        unknown = fixture_request("R01")
        unknown["template_id"] = "none_v1"
        response = self.client.post(
            "/api/v1/reports", json=unknown, headers={"Idempotency-Key": "k2"},
        )
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["error"]["code"], "TEMPLATE_NOT_FOUND")

    def test_idempotent_replay_returns_same_job(self):
        first = self._create("same")
        replay = self._create("same")
        self.assertEqual(first["job_id"], replay["job_id"])

    def test_full_lifecycle_with_polling_preview_and_export(self):
        created = self._create()
        job_id = created["job_id"]
        report_id = created["report_id"]
        self.assertEqual(created["status_url"], f"/api/v1/jobs/{job_id}")

        detail = self._run_to_completion(job_id)
        self.assertEqual(detail["status"], "COMPLETED", detail.get("error"))
        version_id = detail["result_version_id"]
        self.assertTrue(version_id)

        summary = self.client.get(f"/api/v1/reports/{report_id}").json()
        self.assertEqual(summary["current_version_id"], version_id)
        self.assertIn("产业分析", summary["title"])

        listing = self.client.get(
            f"/api/v1/reports/{report_id}/versions",
        ).json()
        self.assertEqual(listing["total"], 1)

        document = self.client.get(
            f"/api/v1/reports/{report_id}/versions/{version_id}",
        ).json()
        self.assertTrue(document["exportable"])
        self.assertEqual(document["schema_version"], "1.0")

        chapter_id = detail["chapters"][0]["chapter_id"]
        preview = self.client.get(f"/api/v1/jobs/{job_id}/chapters/{chapter_id}").json()
        self.assertEqual(preview["status"], "SUCCEEDED")
        self.assertIsNotNone(preview["content"])

        if document["charts"]:
            chart = document["charts"][0]
            asset = self.client.get(
                f"/api/v1/reports/{report_id}/versions/{version_id}/assets/{chart['asset_id']}",
            )
            self.assertEqual(asset.status_code, 200)
            self.assertEqual(asset.headers["content-type"], "image/png")

        export = self.client.post(
            f"/api/v1/reports/{report_id}/versions/{version_id}/exports",
            json={"format": "docx"},
            headers={"Idempotency-Key": "export-1"},
        )
        self.assertEqual(export.status_code, 202)
        # Not run yet: download must be rejected with EXPORT_NOT_READY.
        early = self.client.get(f"/api/v1/exports/{export.json()['export_id']}/download")
        self.assertEqual(early.status_code, 409)
        self.assertEqual(early.json()["error"]["code"], "EXPORT_NOT_READY")

        self.stack.orchestration.run_cycle()
        summary = self.client.get(f"/api/v1/exports/{export.json()['export_id']}").json()
        self.assertEqual(summary["status"], "READY")
        self.assertIn("download_url", summary)
        download = self.client.get(f"/api/v1/exports/{export.json()['export_id']}/download")
        self.assertEqual(download.status_code, 200)
        self.assertIn("wordprocessingml", download.headers["content-type"])

    def test_export_idempotency_replay_and_conflict(self):
        created = self._create()
        detail = self._run_to_completion(created["job_id"])
        version_id = detail["result_version_id"]
        url = f"/api/v1/reports/{created['report_id']}/versions/{version_id}/exports"
        first = self.client.post(
            url, json={"format": "docx"}, headers={"Idempotency-Key": "export-1"},
        )
        self.assertEqual(first.status_code, 202)
        # Same key and body: replay the first accepted response.
        replay = self.client.post(
            url, json={"format": "docx"}, headers={"Idempotency-Key": "export-1"},
        )
        self.assertEqual(replay.status_code, 202)
        self.assertEqual(replay.json()["export_id"], first.json()["export_id"])
        # Same key with a different body: 409 conflict.
        conflicting = self.client.post(
            url, json={"format": "pdf"}, headers={"Idempotency-Key": "export-1"},
        )
        self.assertEqual(conflicting.status_code, 409)
        self.assertEqual(conflicting.json()["error"]["code"], "IDEMPOTENCY_CONFLICT")

    def test_cancel_and_retry_routes(self):
        created = self._create("key-cancel")
        cancelled = self.client.post(f"/api/v1/jobs/{created['job_id']}/cancel")
        self.assertEqual(cancelled.status_code, 200)
        self.assertEqual(cancelled.json()["status"], "CANCELLED")
        # A cancelled job is not retryable; only FAILED jobs are.
        retry = self.client.post(
            f"/api/v1/jobs/{created['job_id']}/retry",
            headers={"Idempotency-Key": "retry-1"},
        )
        self.assertEqual(retry.status_code, 409)
        missing = self.client.post("/api/v1/jobs/job_none/cancel")
        self.assertEqual(missing.status_code, 404)


class ExportRouteTests(unittest.TestCase):
    def poll(self, url, terminal):
        for _ in range(40):
            self.orchestration.run_cycle()
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200, response.text)
            body = response.json()
            if body["status"] in terminal:
                return body
        self.fail(f"{url} did not finish")

    def export(self, version_url, fmt):
        response = self.client.post(
            f"{version_url}/exports", json={"format": fmt}, headers={"Idempotency-Key": fmt},
        )
        self.assertEqual(response.status_code, 202, response.text)
        return self.poll(f"/api/v1/exports/{response.json()['export_id']}", {"READY", "FAILED"})

    def check_exports(self, settings, pdf_available):
        app = create_app(settings, start_worker=False)
        self.orchestration = app.state.services.orchestration
        with TestClient(app) as self.client:
            response = self.client.post("/api/v1/reports", json=fixture_request("R01"),
                                        headers={"Idempotency-Key": "report"})
            self.assertEqual(response.status_code, 202, response.text)
            created = response.json()
            job = self.poll(created["status_url"], {"COMPLETED", "COMPLETED_WITH_WARNINGS", "FAILED"})
            self.assertEqual(job["status"], "COMPLETED", job.get("error"))
            version = job["result_version_id"]
            url = f"/api/v1/reports/{created['report_id']}/versions/{version}"
            snapshot = self.client.get(url).json()
            self.assertEqual(snapshot["version_id"], version)
            docx = self.export(url, "docx")
            self.assertEqual((docx["version_id"], docx["status"]), (version, "READY"))
            word = self.client.get(docx["download_url"])
            self.assertEqual(word.status_code, 200)
            self.assertIn("wordprocessingml", word.headers["content-type"])
            pdf = self.export(url, "pdf")
            self.assertEqual(pdf["version_id"], version)
            self.assertEqual(self.client.get(url).json(), snapshot)
            if pdf_available:
                self.assertEqual(pdf["status"], "READY", pdf["error"])
                download = self.client.get(pdf["download_url"])
                self.assertEqual(download.status_code, 200)
                self.assertEqual(download.headers["content-type"], "application/pdf")
                self.assertEqual(len(PdfReader(BytesIO(download.content), strict=True).pages), 1)
            else:
                self.assertEqual(pdf["status"], "FAILED")
                self.assertEqual(pdf["error"]["code"], "EXPORT_FAILED")
                self.assertEqual(pdf["error"]["details"]["reason"], "converter_missing")

    def test_exports_without_converter(self):
        with tempfile.TemporaryDirectory() as root, patch("backend.app.export.pdf.discover_libreoffice", return_value=None):
            self.check_exports(Settings.from_env({"RUNTIME_DIR": root}), pdf_available=False)

    def test_exports_with_converter(self):
        def convert(converter, document, work):
            self.assertTrue(document.is_file())
            output = work / document.with_suffix(".pdf").name
            writer = PdfWriter()
            writer.add_blank_page(width=612, height=792)
            writer.write(output)
            return output

        with tempfile.TemporaryDirectory() as root, patch.object(PdfConverter, "convert", convert):
            settings = Settings.from_env({"RUNTIME_DIR": root, "LIBREOFFICE_BIN": "test-soffice"})
            self.check_exports(settings, pdf_available=True)


class ChapterEditAndRewriteRoutesTests(ApiTestBase):
    """R12 routes: shapes follow the contract fixtures edit_response/conflict."""

    def setUp(self):
        super().setUp()
        created = self.client.post(
            "/api/v1/reports", json=fixture_request("R01"),
            headers={"Idempotency-Key": "key-1"},
        ).json()
        self.report_id = created["report_id"]
        job = self._run(created["job_id"])
        self.assertEqual(job["status"], "COMPLETED", job.get("error"))
        self.v1 = job["result_version_id"]
        document = self.client.get(
            f"/api/v1/reports/{self.report_id}/versions/{self.v1}",
        ).json()
        self.blocks = next(
            chapter["blocks"] for chapter in document["chapters"]
            if chapter["chapter_id"] == "market"
        )

    def _run(self, job_id: str) -> dict:
        for _ in range(40):
            self.stack.orchestration.run_cycle()
            body = self.client.get(f"/api/v1/jobs/{job_id}").json()
            if body["status"] in ("COMPLETED", "COMPLETED_WITH_WARNINGS", "FAILED", "CANCELLED"):
                return body
        raise AssertionError("job did not finish")

    def _reworded(self) -> list[dict]:
        blocks = [dict(block) for block in self.blocks]
        next(block for block in blocks if block["type"] == "paragraph")["text"] = (
            "本段为人工修订的市场规模分析。"
        )
        return blocks

    def _patch(self, chapter_id: str, body: dict):
        return self.client.patch(
            f"/api/v1/reports/{self.report_id}/chapters/{chapter_id}", json=body,
        )

    def _regenerate(self, chapter_id: str, body: dict, key: str):
        return self.client.post(
            f"/api/v1/reports/{self.report_id}/chapters/{chapter_id}/regenerate",
            json=body, headers={"Idempotency-Key": key},
        )

    def test_edit_route_matches_the_contract_examples(self):
        response = self._patch("market", {"base_version_id": self.v1, "blocks": self._reworded()})
        self.assertEqual(response.status_code, 200, response.text)
        edited = response.json()
        self.assertEqual(set(edited), {"new_version_id", "stale_chapter_ids", "exportable"})
        self.assertEqual(edited["stale_chapter_ids"], ["summary", "trend", "conclusion"])
        self.assertFalse(edited["exportable"])
        # A second edit against the superseded base mirrors conflict.json.
        stale = self._patch("market", {"base_version_id": self.v1, "blocks": self._reworded()})
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(
            stale.json()["error"],
            {"code": "REPORT_VERSION_CONFLICT", "message": "报告已有更新，请刷新后重新操作。",
             "retryable": False, "details": {"current_version_id": edited["new_version_id"]}},
        )
        base = edited["new_version_id"]
        missing = self._patch("missing", {"base_version_id": base, "blocks": self._reworded()})
        self.assertEqual((missing.status_code, missing.json()["error"]["code"]),
                         (404, "RESOURCE_NOT_FOUND"))
        malformed = self._patch("market", {
            "base_version_id": base, "blocks": [{"type": "paragraph", "block_id": "b1"}],
        })
        self.assertEqual((malformed.status_code, malformed.json()["error"]["code"]),
                         (422, "VALIDATION_ERROR"))
        unresolved = self._patch("market", {"base_version_id": base, "blocks": self._reworded() + [{
            "type": "paragraph", "block_id": "p_new", "text": "新增段落。",
            "evidence_ids": ["EV-NOT-IN-VERSION"], "metric_ids": [],
        }]})
        self.assertEqual(unresolved.status_code, 422)
        self.assertEqual(unresolved.json()["error"]["details"]["errors"][0]["path"], "/blocks/2")
        # Only the first edit produced a version; it is current and not exportable.
        summary = self.client.get(f"/api/v1/reports/{self.report_id}").json()
        self.assertEqual(summary["current_version_id"], base)
        versions = self.client.get(f"/api/v1/reports/{self.report_id}/versions").json()
        self.assertEqual((versions["total"], versions["items"][0]["parent_version_id"]),
                         (2, self.v1))
        refused = self.client.post(
            f"/api/v1/reports/{self.report_id}/versions/{base}/exports",
            json={"format": "docx"}, headers={"Idempotency-Key": "export-stale"},
        )
        self.assertEqual((refused.status_code, refused.json()["error"]["code"]),
                         (409, "REPORT_NOT_EXPORTABLE"))

    def test_regenerate_route_replays_its_key_and_accepts_one_job_per_report(self):
        body = {"base_version_id": self.v1, "scope": "chapter"}
        missing = self.client.post(
            f"/api/v1/reports/{self.report_id}/chapters/market/regenerate", json=body,
        )
        self.assertEqual((missing.status_code, missing.json()["error"]["code"]),
                         (422, "VALIDATION_ERROR"))
        accepted = self._regenerate("market", body, "rewrite-1")
        self.assertEqual(accepted.status_code, 202, accepted.text)
        self.assertEqual(set(accepted.json()),
                         {"job_id", "report_id", "previous_job_id", "status_url"})
        replay = self._regenerate("market", body, "rewrite-1")
        self.assertEqual((replay.status_code, replay.json()), (202, accepted.json()))
        conflict = self._regenerate(
            "market", {"base_version_id": self.v1, "scope": "dependents"}, "rewrite-1",
        )
        self.assertEqual((conflict.status_code, conflict.json()["error"]["code"]),
                         (409, "IDEMPOTENCY_CONFLICT"))
        busy = self._regenerate("trend", body, "rewrite-2")
        self.assertEqual((busy.status_code, busy.json()["error"]["code"]),
                         (409, "INVALID_JOB_STATE"))
        job = self._run(accepted.json()["job_id"])
        # Fixed answers reproduce the text, so no dependent turns stale.
        self.assertEqual((job["status"], job["result_version_id"] is not None),
                         ("COMPLETED", True))
        preview = self.client.get(
            f"/api/v1/jobs/{accepted.json()['job_id']}/chapters/trend",
        ).json()
        self.assertEqual(preview["status"], "SUCCEEDED")
        document = self.client.get(
            f"/api/v1/reports/{self.report_id}/versions/{job['result_version_id']}",
        ).json()
        self.assertEqual(
            (document["parent_version_id"], document["stale_chapter_ids"], document["exportable"]),
            (self.v1, [], True),
        )
        nothing = self._regenerate(
            "market", {"base_version_id": job["result_version_id"], "scope": "dependents"},
            "rewrite-3",
        )
        self.assertEqual((nothing.status_code, nothing.json()["error"]["code"]),
                         (409, "INVALID_JOB_STATE"))
        superseded = self._regenerate("market", body, "rewrite-4")
        self.assertEqual((superseded.status_code, superseded.json()["error"]["code"],
                          superseded.json()["error"]["details"]),
                         (409, "REPORT_VERSION_CONFLICT",
                          {"current_version_id": job["result_version_id"]}))
        summary = self.client.get(f"/api/v1/reports/{self.report_id}").json()
        self.assertEqual(
            (summary["current_version_id"], summary["latest_job_id"], summary["status"]),
            (job["result_version_id"], accepted.json()["job_id"], "COMPLETED"),
        )

    def test_edit_then_dependents_rewrite_restores_export(self):
        edited = self._patch(
            "market", {"base_version_id": self.v1, "blocks": self._reworded()},
        ).json()
        accepted = self._regenerate(
            "market", {"base_version_id": edited["new_version_id"], "scope": "dependents"},
            "rewrite-1",
        )
        self.assertEqual(accepted.status_code, 202, accepted.text)
        job = self._run(accepted.json()["job_id"])
        self.assertEqual(job["status"], "COMPLETED", job.get("error"))
        document = self.client.get(
            f"/api/v1/reports/{self.report_id}/versions/{job['result_version_id']}",
        ).json()
        self.assertEqual((document["stale_chapter_ids"], document["exportable"]), ([], True))
        export = self.client.post(
            f"/api/v1/reports/{self.report_id}/versions/{document['version_id']}/exports",
            json={"format": "docx"}, headers={"Idempotency-Key": "export-1"},
        )
        self.assertEqual(export.status_code, 202, export.text)
        self.stack.orchestration.run_cycle()
        download = self.client.get(f"/api/v1/exports/{export.json()['export_id']}/download")
        self.assertEqual(download.status_code, 200)
        self.assertIn("wordprocessing", download.headers["content-type"])


if __name__ == "__main__":
    unittest.main()
