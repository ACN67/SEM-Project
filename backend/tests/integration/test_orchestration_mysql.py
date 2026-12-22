from pathlib import Path
from datetime import datetime, timezone
from uuid import uuid4
import unittest
import os
import pymysql
from backend.app.database.mysql import MySqlStore
from backend.app.database.store import ChapterRecord, IdempotencyRequest, MemoryStore, ReportRecord, JobRecord
from backend.app.contracts.models import ReportDocument, ErrorInfo
from backend.app.contracts.services import ServiceError


def _snapshot(report_id, version_id, run_id):
    doc = ReportDocument.model_validate_json(Path('shared/contracts/fixtures/report_document.json').read_text(encoding='utf8'))
    return doc.model_copy(update={'report_id': report_id, 'version_id': version_id, 'run_id': run_id})


def _rewrite(store, now, *, key, job_id, base, report_id='rw-r', chapter='market', body='same'):
    guard = IdempotencyRequest(operation='chapter_rewrite', target_id=f'{report_id}/{chapter}', key=key, hash=body)
    job = JobRecord(job_id=job_id, report_id=report_id, run_id='run-' + job_id, base_version_id=base,
                    rewrite_scope='chapter', target_chapter_id=chapter,
                    chapters=[ChapterRecord(chapter_id=chapter, status='PENDING')])
    return guard, store.begin_rewrite(guard, job, {'job_id': job_id}, now)

@unittest.skipUnless(os.getenv('W1_MYSQL_PORT'), 'isolated MySQL required')
class StoreMySQLTests(unittest.TestCase):
    def setUp(self):
        self.db='review_'+uuid4().hex
        self.now=datetime.now(timezone.utc)
        self.connect=lambda: pymysql.connect(host='127.0.0.1',port=int(os.environ['W1_MYSQL_PORT']),user='root',database=self.db,autocommit=True,cursorclass=pymysql.cursors.DictCursor)
        with pymysql.connect(host='127.0.0.1',port=int(os.environ['W1_MYSQL_PORT']),user='root',autocommit=True) as c,c.cursor() as q:
            q.execute('CREATE DATABASE '+self.db)
        self.addCleanup(self.cleanup)
        with self.connect() as c,c.cursor() as q:
            for name in ['010*','011*','012*','020*','021*']:
                for statement in next(Path('backend/migrations').glob(name)).read_text().split(';'):
                    if statement.strip():
                        q.execute(statement)
        self.store=MySqlStore(self.connect)
    def cleanup(self):
        with self.connect() as c,c.cursor() as q:
            q.execute('DROP DATABASE '+self.db)
    def test_immutable_and_nullable_fields(self):
        for store in [self.store,MemoryStore()]:
            report=ReportRecord(report_id='r',title='test',report_type='industry_analysis',template_id='industry_analysis_v1',template_version=1)
            store.create_report(report,self.now)
            job=JobRecord(job_id='j',report_id='r',run_id='run')
            store.create_job(job,self.now)
            store.update_job('j',stage='GENERATING',error=ErrorInfo(code='TEST',message='old',retryable=False,details={}))
            store.update_job('j',status='COMPLETED',stage=None,error=None)
            actual=store.get_job('j')
            self.assertIsNone(actual.stage)
            self.assertIsNone(actual.error)
            d=ReportDocument.model_validate_json(Path('shared/contracts/fixtures/report_document.json').read_text(encoding='utf8')).model_copy(update={'report_id':'r','version_id':'v'})
            store.save_version(d,make_current=True,now=self.now)
            store.save_version(d,make_current=True,now=self.now)
            with self.assertRaises(ValueError):
                store.save_version(d.model_copy(update={'exportable':not d.exportable}),make_current=True,now=self.now)
            self.assertEqual(store.get_version('r','v'),d)

    def test_budget_survives_store_recreation(self):
        from decimal import Decimal
        self.assertTrue(self.store.reserve_budget(Decimal('60'),Decimal('100')))
        self.assertFalse(MySqlStore(self.connect).reserve_budget(Decimal('50'),Decimal('100')))

    def test_concurrent_budget_reservations_stop_at_limit(self):
        from concurrent.futures import ThreadPoolExecutor
        from decimal import Decimal
        from threading import Barrier

        for store in (self.store, MemoryStore()):
            with self.subTest(store=type(store).__name__):
                barrier = Barrier(3, timeout=5)

                def reserve():
                    barrier.wait()
                    return store.reserve_budget(Decimal("1"), Decimal("2"))

                with ThreadPoolExecutor(max_workers=3) as pool:
                    results = [pool.submit(reserve) for _ in range(3)]
                    self.assertEqual(sum(result.result() for result in results), 2)
                self.assertFalse(store.reserve_budget(Decimal("1"), Decimal("2")))
                self.assertTrue(store.reserve_budget(Decimal("1"), Decimal("3")))

    def test_edit_keeps_original_snapshot_after_reopening_store(self):
        from tempfile import TemporaryDirectory
        from backend.app.contracts.models import Edit, Fact
        from backend.app.contracts.validation import check_snapshot
        from backend.tests.unit.orchestration_helpers import build_stack

        base = _snapshot('edit-r', 'edit-base', 'edit-run')
        chapter = base.chapters[0]
        paragraph = chapter.blocks[0]
        old = Fact(text=paragraph.text, evidence_ids=paragraph.evidence_ids,
                   metric_ids=paragraph.metric_ids)
        chapter.fact_candidates = [old]
        base.facts = [old]
        self.store.create_report(ReportRecord(
            report_id=base.report_id, title='edit', report_type=base.spec.report_type,
            template_id=base.template_ref.template_id, template_version=base.template_ref.version,
        ), self.now)
        self.store.save_version(base, make_current=True, now=self.now)
        with TemporaryDirectory() as root:
            service = build_stack(Path(root)).orchestration
            service.store = self.store
            revised = paragraph.model_copy(update={'text': '修订后的判断是需求趋稳。'})
            edited = service.edit_chapter(base.report_id, chapter.chapter_id,
                                         Edit(base_version_id=base.version_id, blocks=[revised]))
        reopened = MySqlStore(self.connect)
        self.assertEqual(reopened.get_version(base.report_id, base.version_id), base)
        document = reopened.get_version(base.report_id, edited.new_version_id)
        check_snapshot(document)
        self.assertEqual(document.chapters[0].summary, revised.text)
        self.assertEqual(document.facts, [old.model_copy(update={'text': revised.text})])
        self.assertEqual(document.chapters[0].fact_candidates, document.facts)
        self.assertNotEqual(document.facts_version, base.facts_version)

    def test_atomic_idempotency_and_claims(self):
        from concurrent.futures import ThreadPoolExecutor
        from backend.app.database.store import IdempotencyRequest
        from backend.app.contracts.services import ServiceError
        guard=IdempotencyRequest(operation='create',target_id='',key='same',hash='same')
        def submit(i):
            report=ReportRecord(report_id='r'+str(i),title='test',report_type='industry_analysis',template_id='industry_analysis_v1',template_version=1)
            job=JobRecord(job_id='j'+str(i),report_id=report.report_id,run_id='run'+str(i))
            return self.store.begin_report(guard,report,job,{'job_id':job.job_id},self.now)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(submit,range(2)))
        self.assertEqual(results[0],results[1])
        self.assertEqual(self.store.list_reports(1,20)[0],1)
        with self.assertRaises(ServiceError):
            self.store.begin_report(IdempotencyRequest(operation='create',target_id='',key='same',hash='other'),None,None,{},self.now)
        with ThreadPoolExecutor(max_workers=2) as pool:
            claims=list(pool.map(lambda _:self.store.claim_next_queued(self.now),range(2)))
        self.assertEqual(sum(x is not None for x in claims),1)

    def test_report_insert_rolls_back_on_invalid_job(self):
        from backend.app.database.store import IdempotencyRequest
        report=ReportRecord(report_id='rollback',title='test',report_type='industry_analysis',template_id='industry_analysis_v1',template_version=1)
        job=JobRecord(job_id='bad',report_id='missing',run_id='run')
        with self.assertRaises(Exception):
            self.store.begin_report(IdempotencyRequest(operation='create',target_id='',key='bad',hash='h'),report,job,{},self.now)
        self.assertIsNone(self.store.get_report('rollback'))

    def test_cancelled_and_stale_attempts_cannot_commit(self):
        from backend.app.database.store import ChapterRecord
        for store in [self.store,MemoryStore()]:
            store.create_report(ReportRecord(report_id='guard-r',title='test',report_type='industry_analysis',template_id='industry_analysis_v1',template_version=1),self.now)
            store.create_job(JobRecord(job_id='guard-j',report_id='guard-r',run_id='run',status='RUNNING',chapters=[ChapterRecord(chapter_id='chapter',status='RUNNING',attempt_id='current')]),self.now)
            self.assertFalse(store.finish_attempt('guard-j','chapter','old',context={'invalid':1}))
            store.update_chapter('guard-j', 'chapter', retries=1, expected_attempt_id='current')
            store.update_chapter('guard-j', 'chapter', retries=2, expected_attempt_id='old')
            self.assertEqual(store.get_job('guard-j').chapters[0].retries, 1)
            store.cancel_job('guard-j',self.now)
            self.assertFalse(store.finish_attempt('guard-j','chapter','current',context={'invalid':1}))
            actual=store.get_job('guard-j')
            self.assertEqual(actual.status,'CANCELLED')
            self.assertEqual(actual.chapters[0].status,'RUNNING')
            self.assertIsNone(actual.context)

    def test_budget_rejects_invalid_amounts(self):
        from decimal import Decimal
        for store in [self.store,MemoryStore()]:
            for amount in ['-1','0','NaN','Infinity']:
                with self.assertRaises(ValueError):
                    store.reserve_budget(Decimal(amount),Decimal('100'))
            self.assertTrue(store.reserve_budget(Decimal('100'),Decimal('100')))
            self.assertFalse(store.reserve_budget(Decimal('0.01'),Decimal('100')))

    def test_retry_replay_is_atomic_with_report_pointer(self):
        from concurrent.futures import ThreadPoolExecutor
        from backend.app.database.store import IdempotencyRequest
        report=ReportRecord(report_id='retry-r',title='test',report_type='industry_analysis',template_id='industry_analysis_v1',template_version=1)
        self.store.create_report(report,self.now)
        guard=IdempotencyRequest(operation='retry',target_id='old',key='same',hash='same')
        def retry(i):
            job=JobRecord(job_id='retry'+str(i),report_id=report.report_id,run_id='run')
            return self.store.begin_retry(guard,job,{'job_id':job.job_id},self.now)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(retry,range(2)))
        self.assertEqual(results[0],results[1])
        actual=results[0]['job_id']
        self.store.set_report_job(report.report_id,actual,'COMPLETED',self.now)
        retry(3)
        self.assertEqual(self.store.get_report(report.report_id).latest_job_id,actual)
        self.assertEqual(self.store.get_report(report.report_id).job_status,'COMPLETED')

    def test_finalization_is_guarded_atomic_and_immutable(self):
        for store in [self.store, MemoryStore()]:
            report = ReportRecord(report_id='final-r', title='test', report_type='industry_analysis', template_id='industry_analysis_v1', template_version=1)
            store.create_report(report, self.now)
            doc = ReportDocument.model_validate_json(Path('shared/contracts/fixtures/report_document.json').read_text(encoding='utf8')).model_copy(update={'report_id':'final-r', 'version_id':'final-v', 'run_id':'run'})
            store.create_job(JobRecord(job_id='final-j', report_id='final-r', run_id='run', status='RUNNING'), self.now)
            store.set_report_job('final-r', 'final-j', 'RUNNING', self.now)
            self.assertFalse(store.finalize_job('final-j', 'old-run', status='COMPLETED', document=doc, now=self.now))
            store.cancel_job('final-j', self.now)
            for status in ['FAILED', 'COMPLETED', 'COMPLETED_WITH_WARNINGS']:
                self.assertFalse(store.finalize_job('final-j', 'run', status=status, document=doc, now=self.now))
            self.assertIsNone(store.get_version('final-r', 'final-v'))
            self.assertIsNone(store.get_report('final-r').current_version_id)
            self.assertEqual(store.get_job('final-j').status, 'CANCELLED')
            store.create_job(JobRecord(job_id='new-j', report_id='final-r', run_id='run', status='RUNNING'), self.now)
            self.assertFalse(store.finalize_job('new-j', 'run', status='COMPLETED', document=doc, now=self.now))
            store.set_report_job('final-r', 'new-j', 'RUNNING', self.now)
            store.save_version(doc, make_current=False, now=self.now)
            with self.assertRaises(ValueError):
                store.finalize_job('new-j', 'run', status='COMPLETED', document=doc.model_copy(update={'exportable':not doc.exportable}), now=self.now)
            self.assertEqual(store.get_job('new-j').status, 'RUNNING')
            self.assertIsNone(store.get_report('final-r').current_version_id)
            self.assertTrue(store.finalize_job('new-j', 'run', status='COMPLETED', document=doc, now=self.now))
            self.assertEqual(store.get_job('new-j').result_version_id, 'final-v')
            self.assertEqual(store.get_report('final-r').current_version_id, 'final-v')
            self.assertEqual(store.get_report('final-r').job_status, 'COMPLETED')
            self.assertIsNone(store.cancel_job('new-j', self.now))

    def test_cancel_races_finalization_without_partial_publication(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        for store in [self.store, MemoryStore()]:
            for i in range(4):
                rid, jid = 'race-r'+str(i), 'race-j'+str(i)
                store.create_report(ReportRecord(report_id=rid, title='test', report_type='industry_analysis', template_id='industry_analysis_v1', template_version=1), self.now)
                store.create_job(JobRecord(job_id=jid, report_id=rid, run_id='run', status='RUNNING'), self.now)
                store.set_report_job(rid, jid, 'RUNNING', self.now)
                doc = ReportDocument.model_validate_json(Path('shared/contracts/fixtures/report_document.json').read_text(encoding='utf8')).model_copy(update={'report_id':rid, 'version_id':'race-v'+str(i), 'run_id':'run'})
                barrier = Barrier(2)
                def finish():
                    barrier.wait()
                    return store.finalize_job(jid, 'run', status='COMPLETED', document=doc, now=self.now)
                def cancel():
                    barrier.wait()
                    return store.cancel_job(jid, self.now)
                with ThreadPoolExecutor(max_workers=2) as pool:
                    a, b = pool.submit(finish), pool.submit(cancel)
                    published, cancelled = a.result(), b.result()
                self.assertNotEqual(published, cancelled is not None)
                job, report = store.get_job(jid), store.get_report(rid)
                if published:
                    self.assertEqual(job.status, 'COMPLETED')
                    self.assertEqual(report.current_version_id, doc.version_id)
                else:
                    self.assertEqual(job.status, 'CANCELLED')
                    self.assertIsNone(report.current_version_id)
                    self.assertIsNone(store.get_version(rid, doc.version_id))

    def test_rewrite_guards_hold_on_mysql_and_memory(self):
        report = ReportRecord(report_id='rw-r', title='test', report_type='industry_analysis', template_id='industry_analysis_v1', template_version=1)
        for store in [self.store, MemoryStore()]:
            store.create_report(report, self.now)
            store.save_version(_snapshot('rw-r', 'rw-v1', 'run-a'), make_current=True, now=self.now)
            # Same key and body replays the first response without a second job.
            guard, accepted = _rewrite(store, self.now, key='k1', job_id='rw-j1', base='rw-v1')
            self.assertEqual((accepted, store.replay(guard)), ({'job_id': 'rw-j1'}, {'job_id': 'rw-j1'}))
            self.assertEqual(_rewrite(store, self.now, key='k1', job_id='rw-j2', base='rw-v1')[1], {'job_id': 'rw-j1'})
            self.assertIsNone(store.get_job('rw-j2'))
            job = store.get_job('rw-j1')
            self.assertEqual((job.status, job.base_version_id, job.rewrite_scope, job.target_chapter_id, job.chapters[0].chapter_id),
                             ('QUEUED', 'rw-v1', 'chapter', 'market', 'market'))
            self.assertEqual((store.get_report('rw-r').latest_job_id, store.get_report('rw-r').job_status), ('rw-j1', 'QUEUED'))
            # Same key, different body.
            with self.assertRaises(ServiceError) as error:
                _rewrite(store, self.now, key='k1', job_id='rw-j3', base='rw-v1', body='other')
            self.assertEqual(error.exception.error.code, 'IDEMPOTENCY_CONFLICT')
            # The report still has an active job.
            with self.assertRaises(ServiceError) as error:
                _rewrite(store, self.now, key='k2', job_id='rw-j4', base='rw-v1', chapter='trend')
            self.assertEqual(error.exception.error.code, 'INVALID_JOB_STATE')
            self.assertIsNone(store.get_job('rw-j4'))
            self.assertEqual(store.get_report('rw-r').latest_job_id, 'rw-j1')
            store.cancel_job('rw-j1', self.now)
            # Plain runs keep the rewrite columns empty.
            store.create_report(ReportRecord(report_id='plain-r', title='test', report_type='industry_analysis', template_id='industry_analysis_v1', template_version=1), self.now)
            store.create_job(JobRecord(job_id='plain', report_id='plain-r', run_id='run-p', status='COMPLETED'), self.now)
            plain = store.get_job('plain')
            self.assertEqual((plain.base_version_id, plain.rewrite_scope, plain.target_chapter_id), (None, None, None))
            # The base is no longer current.
            store.save_version(_snapshot('rw-r', 'rw-v2', 'run-b'), make_current=True, now=self.now)
            with self.assertRaises(ServiceError) as error:
                _rewrite(store, self.now, key='k3', job_id='rw-j5', base='rw-v1')
            self.assertEqual((error.exception.error.code, error.exception.error.details), ('REPORT_VERSION_CONFLICT', {'current_version_id': 'rw-v2'}))
            self.assertIsNone(store.get_job('rw-j5'))
            # An edit is a compare-and-swap on the same condition.
            with self.assertRaises(ServiceError) as error:
                store.save_version(_snapshot('rw-r', 'rw-v3', 'run-c'), make_current=True, now=self.now, base_version_id='rw-v1')
            self.assertEqual(error.exception.error.code, 'REPORT_VERSION_CONFLICT')
            self.assertIsNone(store.get_version('rw-r', 'rw-v3'))
            store.save_version(_snapshot('rw-r', 'rw-v3', 'run-c'), make_current=True, now=self.now, base_version_id='rw-v2')
            self.assertEqual(store.get_report('rw-r').current_version_id, 'rw-v3')
            # A rewrite publishes only while its base is still the current version.
            _rewrite(store, self.now, key='k4', job_id='rw-j6', base='rw-v3')
            self.assertEqual(store.claim_next_queued(self.now).job_id, 'rw-j6')
            store.save_version(_snapshot('rw-r', 'rw-v4', 'run-d'), make_current=True, now=self.now)
            with self.assertRaises(ServiceError) as error:
                store.finalize_job('rw-j6', 'run-rw-j6', status='COMPLETED', document=_snapshot('rw-r', 'rw-final', 'run-rw-j6'), now=self.now)
            self.assertEqual((error.exception.error.code, error.exception.error.details), ('REPORT_VERSION_CONFLICT', {'current_version_id': 'rw-v4'}))
            job = store.get_job('rw-j6')
            self.assertEqual((job.status, job.result_version_id), ('RUNNING', None))
            self.assertIsNone(store.get_version('rw-r', 'rw-final'))
            self.assertEqual(store.get_report('rw-r').current_version_id, 'rw-v4')
            # Closing the job as failed needs no base and leaves the edit in place.
            self.assertTrue(store.finalize_job('rw-j6', 'run-rw-j6', status='FAILED', error=ErrorInfo(code='REPORT_VERSION_CONFLICT', message='x', retryable=False, details={}), now=self.now))
            self.assertEqual((store.get_job('rw-j6').status, store.get_report('rw-r').job_status, store.get_report('rw-r').current_version_id), ('FAILED', 'FAILED', 'rw-v4'))
        # Migration 021: a rewrite must name a version of its own report.
        with self.assertRaises(Exception):
            self.store.create_job(JobRecord(job_id='fk', report_id='rw-r', run_id='run-fk', base_version_id='missing'), self.now)
        self.assertIsNone(self.store.get_job('fk'))

    def test_rewrite_finalization_races_an_edit(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        for store in [self.store, MemoryStore()]:
            for i in range(4):
                rid, jid, run = 'race-rw-r' + str(i), 'race-rw-j' + str(i), 'run-race-rw-j' + str(i)
                base, final, edited = 'race-base' + str(i), 'race-final' + str(i), 'race-edit' + str(i)
                store.create_report(ReportRecord(report_id=rid, title='test', report_type='industry_analysis', template_id='industry_analysis_v1', template_version=1), self.now)
                store.save_version(_snapshot(rid, base, 'run'), make_current=True, now=self.now)
                _rewrite(store, self.now, key='k', job_id=jid, base=base, report_id=rid)
                self.assertEqual(store.claim_next_queued(self.now).job_id, jid)
                barrier = Barrier(2)

                def finish():
                    barrier.wait()
                    try:
                        return store.finalize_job(jid, run, status='COMPLETED', document=_snapshot(rid, final, run), now=self.now)
                    except ServiceError as error:
                        self.assertEqual(error.error.code, 'REPORT_VERSION_CONFLICT')
                        return False

                def edit():
                    barrier.wait()
                    try:
                        store.save_version(_snapshot(rid, edited, 'run'), make_current=True, now=self.now, base_version_id=base)
                        return True
                    except ServiceError as error:
                        self.assertEqual(error.error.code, 'REPORT_VERSION_CONFLICT')
                        return False

                with ThreadPoolExecutor(max_workers=2) as pool:
                    first, second = pool.submit(finish), pool.submit(edit)
                    published, saved = first.result(), second.result()
                # Exactly one wins and the report never ends up with both.
                self.assertNotEqual(published, saved)
                self.assertEqual(store.get_report(rid).current_version_id, final if published else edited)
                self.assertEqual(store.get_job(jid).status, 'COMPLETED' if published else 'RUNNING')
                self.assertIsNone(store.get_version(rid, edited if published else final))
