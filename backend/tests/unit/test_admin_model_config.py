"""Unit tests for admin-only runtime model & API configuration."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from backend.app.api.routes import AppServices
from backend.app.config import Settings
from backend.app.database.store import MemoryStore
from backend.app.export.service import ExportService
from backend.app.generation import GenerationService
from backend.app.knowledge.admin_service import AdminKnowledgeService
from backend.app.knowledge.model_config import RuntimeModelConfigManager, mask_api_key
from backend.app.main import create_app
from backend.app.orchestration import (
    FIXED_WRITER_MODEL_ID,
    DemoKnowledge,
    FixedWriter,
    OrchestrationService,
)
from backend.app.orchestration.fixture_knowledge import W5FixtureKnowledge
from backend.app.quality import QualityService
from backend.app.templates.catalog import TemplateCatalog


class _FakeClient:
    def __init__(self, base_url, model_name, api_key, *, timeout, reasoning_effort):
        self.base_url = base_url
        self.model_name = model_name
        self.api_key = api_key
        self.timeout = timeout
        self.reasoning_effort = reasoning_effort

    def complete(self, instructions: str, context: str) -> str:
        if "bad-key" in self.api_key:
            raise RuntimeError(f"401 Unauthorized for key {self.api_key}")
        return f"OK:{self.model_name}:{self.reasoning_effort}"


class AdminModelConfigTests(unittest.TestCase):
    def _build_client(self, tmpdir: Path, **env_overrides):
        env = {"RUNTIME_DIR": str(tmpdir), "ADMIN_CREDENTIAL": "secret-admin", **env_overrides}
        settings = Settings.from_env(env)
        store = MemoryStore()
        fixture = W5FixtureKnowledge()
        knowledge = DemoKnowledge(fixture, store)
        orchestration = OrchestrationService(
            store,
            TemplateCatalog(),
            knowledge,
            GenerationService(FixedWriter()),
            QualityService(),
            ExportService(tmpdir),
            runtime_root=tmpdir,
            model_id=FIXED_WRITER_MODEL_ID,
        )
        admin_kb = AdminKnowledgeService(store, knowledge)
        mgr = RuntimeModelConfigManager(
            runtime_dir=tmpdir,
            settings=settings,
            orchestration=orchestration,
            admin_knowledge=admin_kb,
            client_factory=lambda *a, **kw: _FakeClient(*a, **kw),
        )
        services = AppServices(
            store=store,
            catalog=TemplateCatalog(),
            knowledge=knowledge,
            orchestration=orchestration,
            settings=settings,
            admin_knowledge=admin_kb,
            model_config=mgr,
        )
        app = create_app(settings, services=services, start_worker=False)
        return TestClient(app), services

    def test_mask_api_key_hides_middle(self):
        self.assertEqual(mask_api_key(""), "")
        self.assertEqual(mask_api_key("short"), "****")
        self.assertEqual(mask_api_key("sk-1234567890abcd"), "sk-1****abcd")

    def test_requires_admin_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            client, _ = self._build_client(Path(tmp))
            self.assertEqual(client.get("/api/v1/admin/model-config").status_code, 401)
            self.assertEqual(
                client.put(
                    "/api/v1/admin/model-config",
                    json={"base_url": "https://api.example.com/v1", "model_name": "m1", "api_key": "sk-123456789"},
                ).status_code,
                401,
            )

    def test_update_preserve_key_test_and_reset(self):
        with tempfile.TemporaryDirectory() as tmp:
            client, services = self._build_client(Path(tmp))
            self.assertEqual(
                client.post("/api/v1/admin/session", json={"credential": "secret-admin"}).status_code,
                204,
            )
            # Initially demo mode
            initial = client.get("/api/v1/admin/model-config").json()
            self.assertEqual(initial["source"], "demo")
            self.assertFalse(initial["configured"])

            # First save without api_key fails
            missing_key = client.put(
                "/api/v1/admin/model-config",
                json={"base_url": "https://api.deepseek.com/v1", "model_name": "deepseek-flash"},
            )
            self.assertEqual(missing_key.status_code, 422)

            # Save full config -> hot-swaps orchestration model_id & persists file
            saved = client.put(
                "/api/v1/admin/model-config",
                json={
                    "base_url": "https://api.deepseek.com/v1/",
                    "model_name": "deepseek-flash",
                    "api_key": "sk-test0000000000000000000000009999",
                    "reasoning_effort": "high",
                    "timeout_seconds": 180,
                },
            )
            self.assertEqual(saved.status_code, 200)
            data = saved.json()
            self.assertEqual(data["source"], "runtime")
            self.assertEqual(data["base_url"], "https://api.deepseek.com/v1")
            self.assertEqual(data["model_name"], "deepseek-flash")
            self.assertEqual(data["reasoning_effort"], "high")
            self.assertEqual(data["api_key_masked"], "sk-t****9999")
            self.assertNotIn("00000000", saved.text)
            self.assertEqual(services.orchestration.model_id, "deepseek-flash")
            self.assertTrue((Path(tmp) / "model_config.json").exists())

            # Update reasoning_effort without re-sending api_key preserves existing key
            updated = client.put(
                "/api/v1/admin/model-config",
                json={
                    "base_url": "https://api.deepseek.com/v1",
                    "model_name": "deepseek-chat",
                    "reasoning_effort": "medium",
                    "timeout_seconds": 120,
                },
            )
            self.assertEqual(updated.status_code, 200)
            self.assertEqual(updated.json()["api_key_masked"], "sk-t****9999")
            self.assertEqual(services.orchestration.model_id, "deepseek-chat")

            # Test connection succeeds and redacts key on failure
            ok_test = client.post("/api/v1/admin/model-config/test", json={}).json()
            self.assertTrue(ok_test["ok"])
            self.assertIn("deepseek-chat", ok_test["message"])

            bad_test = client.post(
                "/api/v1/admin/model-config/test",
                json={"api_key": "bad-key-secret-value"},
            ).json()
            self.assertFalse(bad_test["ok"])
            self.assertNotIn("bad-key-secret-value", bad_test["message"])

            # Reset restores demo mode and deletes persisted file
            reset = client.delete("/api/v1/admin/model-config")
            self.assertEqual(reset.status_code, 200)
            self.assertEqual(reset.json()["source"], "demo")
            self.assertEqual(services.orchestration.model_id, FIXED_WRITER_MODEL_ID)
            self.assertFalse((Path(tmp) / "model_config.json").exists())


if __name__ == "__main__":
    unittest.main()
