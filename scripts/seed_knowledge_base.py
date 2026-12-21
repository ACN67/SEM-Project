"""Seed a local MySQL + Chroma knowledge base from data/knowledge_seed/manifest.json.

Usage (from repository root):
    .venv/Scripts/python.exe scripts/seed_knowledge_base.py [--migrate] [--reset]

Reads DATABASE_URL and RUNTIME_DIR from the process environment or `.env`.
Runs completely offline for document content (no external HTTP fetches needed).
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

SEED_DIR = ROOT / "data" / "knowledge_seed"
MIGRATIONS_DIR = ROOT / "backend" / "migrations"


def load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    try:
        from dotenv import load_dotenv as _dotenv_load

        _dotenv_load(path, override=False)
    except ImportError:
        for raw in path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            cleaned = value.strip()
            if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in ("'", '"'):
                cleaned = cleaned[1:-1]
            os.environ.setdefault(key.strip(), cleaned)


def apply_migrations(connect) -> None:
    sql_files = sorted(MIGRATIONS_DIR.glob("*.sql"))
    with connect() as conn:
        with conn.cursor() as cur:
            for sql_file in sql_files:
                sql = sql_file.read_text(encoding="utf-8")
                for stmt in (part.strip() for part in sql.split(";") if part.strip()):
                    cur.execute(stmt)
        conn.commit()
    print(f"Applied {len(sql_files)} SQL migrations from {MIGRATIONS_DIR.relative_to(ROOT)}.")


def reset_kb_tables(connect, runtime_dir: Path) -> None:
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute("SET FOREIGN_KEY_CHECKS = 0")
            for table in (
                "metrics",
                "evidences",
                "chunks",
                "knowledge_labels",
                "document_filenames",
                "document_versions",
                "documents",
                "kb_candidates",
            ):
                cur.execute(f"TRUNCATE TABLE {table}")
            cur.execute("SET FOREIGN_KEY_CHECKS = 1")
        conn.commit()
    for sub in ("index", "knowledge"):
        target = runtime_dir / sub
        if target.exists():
            shutil.rmtree(target)
    print("Cleared existing KB tables and runtime index.")


def main() -> int:
    parser = argparse.ArgumentParser(description="Seed local MySQL + Chroma KB from data/knowledge_seed.")
    parser.add_argument("--migrate", action="store_true", help="Apply backend/migrations/*.sql before seeding.")
    parser.add_argument("--reset", action="store_true", help="Clear existing KB tables and Chroma index before seeding.")
    parser.add_argument("--offline-hf", action="store_true", help="Force HuggingFace offline cache mode.")
    args = parser.parse_args()

    load_dotenv(ROOT / ".env")
    if args.offline_hf:
        os.environ["HF_HUB_OFFLINE"] = "1"
        os.environ["TRANSFORMERS_OFFLINE"] = "1"

    manifest_path = SEED_DIR / "manifest.json"
    if not manifest_path.exists():
        print(f"Manifest not found: {manifest_path}", file=sys.stderr)
        return 1

    from backend.app.config import Settings
    from backend.app.contracts import models as m
    from backend.app.database.mysql import MySqlStore, connect_from_url
    from backend.app.knowledge.admin_service import AdminKnowledgeService
    from backend.app.knowledge.index import EvidenceIndex
    from backend.app.knowledge.service import KnowledgeService
    import pymysql

    settings = Settings.from_env()
    if not settings.database_url:
        print("DATABASE_URL is not configured. Copy .env.example to .env and set DATABASE_URL first.", file=sys.stderr)
        return 1

    connect = connect_from_url(settings.database_url)
    if args.migrate:
        apply_migrations(connect)
    if args.reset:
        reset_kb_tables(connect, settings.runtime_dir)

    settings.runtime_dir.mkdir(parents=True, exist_ok=True)
    store = MySqlStore(connect)

    def knowledge_connect():
        conn = connect()
        conn.cursorclass = pymysql.cursors.Cursor
        return conn

    index = EvidenceIndex(settings.runtime_dir / "index")
    knowledge = KnowledgeService(knowledge_connect, settings.runtime_dir, index)
    admin_kb = AdminKnowledgeService(store, knowledge)

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    for src in manifest.get("trusted_sources", []):
        store.upsert_trusted_source(src)
    print(f"Trusted sources synced: {len(manifest.get('trusted_sources', []))}")

    ok = 0
    skipped = 0
    failed = 0
    docs = manifest.get("documents", [])
    for idx, item in enumerate(docs, 1):
        file_path = SEED_DIR / item["file"]
        meta = m.Metadata.model_validate(item["metadata"])
        labels = item.get("labels") or {}
        try:
            accepted = knowledge.ingest_document(file_path, meta)
            store.set_document_labels(accepted.document_version_id, labels)
            processed = knowledge.pipeline.process(accepted.document_version_id, labels=labels)
            if processed:
                ok += 1
                status = "INGESTED"
            else:
                skipped += 1
                status = "EXISTS"
            print(f"[{idx:02d}/{len(docs):02d}] {status}  {meta.title}", flush=True)
        except Exception as exc:
            failed += 1
            print(f"[{idx:02d}/{len(docs):02d}] FAILED  {meta.title}: {exc}", file=sys.stderr, flush=True)

    for cand in manifest.get("pending_candidates", []):
        admin_kb.enqueue(cand)

    with connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) AS c FROM document_versions WHERE ingest_status='READY'")
        ready_cnt = cur.fetchone()["c"]
        cur.execute("SELECT COUNT(*) AS c FROM evidences")
        ev_cnt = cur.fetchone()["c"]
        cur.execute("SELECT COUNT(*) AS c FROM metrics")
        m_cnt = cur.fetchone()["c"]
        cur.execute("SELECT COUNT(*) AS c FROM kb_candidates WHERE status='PENDING'")
        cand_cnt = cur.fetchone()["c"]

    print(
        f"\nSeed complete: newly_ingested={ok}, already_ready={skipped}, failed={failed} | "
        f"DB totals: READY docs={ready_cnt}, evidences={ev_cnt}, metrics={m_cnt}, pending_candidates={cand_cnt}"
    )
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
