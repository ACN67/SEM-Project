"""Report orchestration: schedules jobs, runs the chapter DAG and exports.

Owns task state, retries, budget reservations, idempotency and immutable
version snapshots, plus the chapter edits and rewrites that derive new
versions from them (R12). Domain modules stay callable through the shared
service protocols; this module is the only writer of job/version/report state.
"""
from __future__ import annotations

import inspect
import logging
import re
from collections import Counter
import time
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from graphlib import TopologicalSorter
from pathlib import Path
from threading import RLock

from ..contracts import models as m
from ..contracts.services import ServiceError
from ..contracts.validation import check_snapshot
from ..database.store import (
    ChapterRecord,
    ExportRecord,
    IdempotencyRequest,
    JobRecord,
    ReportRecord,
    Store,
    new_id,
    request_hash,
    version_conflict,
)
from ..generation import summarize_chapter
from ..quality import render_chart_png

logger = logging.getLogger(__name__)

_UTC = timezone.utc
JOB_URL = "/api/v1/jobs/{}"
EXPORT_URL = "/api/v1/exports/{}"
WORKER_LOST_AFTER = timedelta(seconds=90)
MAX_ATTEMPTS = 3
TRANSIENT_EXTRA = 2
FORMAT_EXTRA = 2
FORMAT_CODES = {"INVALID_MODEL_OUTPUT", "INVALID_EVIDENCE_REF", "QUALITY_BLOCK"}
RETRYABLE_QUALITY_CODES = {
    "METRIC_VALUE_MISMATCH",
    "METRIC_UNIT_MISMATCH",
    "METRIC_PERIOD_MISMATCH",
    "INVALID_EVIDENCE_REF",
    "INVALID_METRIC_REF",
    "MISSING_CHART_REQUEST",
    "TABLE_WIDTH_MISMATCH",
}
ENTITY_ALIASES = {
    "byd": "byd",
    "比亚迪": "byd",
    "比亚迪股份有限公司": "byd",
    "saic": "saic",
    "上汽": "saic",
    "上汽集团": "saic",
    "上海汽车集团股份有限公司": "saic",
}
ENTITY_DISPLAY_NAMES = {
    "byd": ("比亚迪", "byd"),
    "saic": ("上汽集团", "上汽", "saic"),
}


def _normalize_entity_id(name: str) -> str:
    cleaned = name.strip()
    return ENTITY_ALIASES.get(cleaned.lower(), ENTITY_ALIASES.get(cleaned, cleaned))


def _normalize_entity_ids(companies: Iterable[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for item in companies:
        canonical = _normalize_entity_id(item)
        if canonical and canonical not in seen:
            seen.add(canonical)
            result.append(canonical)
    return result


def _entity_match_keywords(raw_companies: Iterable[str], entity_ids: Iterable[str]) -> tuple[str, ...]:
    keywords: list[str] = []
    for item in raw_companies:
        cleaned = item.strip()
        if cleaned and cleaned not in keywords:
            keywords.append(cleaned)
    for eid in entity_ids:
        for alias in ENTITY_DISPLAY_NAMES.get(eid, (eid,)):
            if alias not in keywords:
                keywords.append(alias)
    return tuple(keywords)


_INDICATOR_LABELS = {
    "sales": "销量",
    "rd_investment": "研发投入",
    "bev_registrations": "纯电动乘用车新注册量",
    "nev_output": "新能源汽车产量",
}
_GRANULARITY_LABELS = {"quarter": "季度", "year": "年度", "month": "月度"}


def _build_chapter_terms(spec: m.Spec, task: m.Task) -> tuple[list[str], tuple[str, ...]]:
    """Build domain-aware retrieval queries from report spec parameters and chapter task."""
    terms: list[str] = [task.title]
    # Include clean research questions; strip raw English spec placeholder noise if present.
    for q in task.research_questions:
        cleaned = re.sub(
            r"依据本次报告的\s*[a-zA-Z_、,，\s和]+，?",
            "",
            q,
        ).strip()
        if cleaned:
            terms.append(cleaned)

    focus_items = [f.strip() for f in (getattr(spec, "focus", None) or []) if f.strip()]
    period_span = f"{spec.period.from_}-{spec.period.to}年"
    fallback: list[str] = [f"{spec.region}{spec.industry}", spec.industry, spec.region]

    if spec.report_type == "industry_analysis":
        terms.append(f"{spec.region}{spec.industry}{task.title} {period_span}")
        if focus_items:
            terms.append(f"{spec.industry} {' '.join(focus_items)}")
        if spec.industry == "新能源汽车":
            if task.chapter_id == "policy":
                terms.append("节能降碳行动方案 新能源汽车购买限制 充电基础设施建设")
            elif task.chapter_id == "chain":
                terms.append("宁德时代年度报告 动力电池系统销量 电芯质量能量密度")
    elif spec.report_type == "industry_prosperity":
        ind_label = _INDICATOR_LABELS.get(getattr(spec, "indicator", ""), getattr(spec, "indicator", ""))
        gran_label = _GRANULARITY_LABELS.get(getattr(spec, "granularity", ""), getattr(spec, "granularity", ""))
        terms.append(f"{spec.region}{spec.industry}{gran_label}{ind_label}走势 同比变化 {period_span}")
        fallback.insert(0, f"{spec.region}{spec.industry}{gran_label}{ind_label}")
    elif spec.report_type == "investment_attraction":
        segment = (getattr(spec, "target_segment", "") or "").strip()
        terms.append(f"{spec.region}{spec.industry} {segment} {task.title}".strip())
        if focus_items:
            terms.append(f"{spec.region}{spec.industry} {' '.join(focus_items)}")
        if task.chapter_id in ("demand", "constraints", "contact"):
            terms.append(f"{spec.region}新能源汽车产业规划 整车产能 动力电池配套 招商政策")
        elif task.chapter_id == "capability":
            terms.append(f"{spec.industry} {segment} 动力电池企业 年报 产能布局 核心零部件".strip())
        fallback.insert(0, f"{spec.region}{spec.industry}{segment}")
    elif spec.report_type == "overseas_assessment":
        origin = (getattr(spec, "origin", "") or "").strip()
        market = (getattr(spec, "target_market", "") or spec.region).strip()
        product = (getattr(spec, "product", "") or spec.industry).strip()
        terms.append(f"{origin}{product}出口{market} {task.title}")
        is_eu_nev = spec.industry == "新能源汽车" and market in ("欧洲", "德国", "欧盟")
        if task.chapter_id == "scope":
            terms.append(f"{origin}{product}出口{market} 关税 市场准入 统计边界")
            if is_eu_nev:
                terms.append(f"{origin}{product}出口{market}反补贴税 整车型式批准 市场准入")
                terms.append(f"{market}纯电动乘用车新注册量 补贴退坡 统计公报")
        elif task.chapter_id == "market":
            terms.append(f"{market}{product} 销量 注册量 统计 同比")
            if is_eu_nev:
                terms.append(f"{market}纯电动乘用车新注册量 KBA 德国 BEV 注册量 同比")
        elif task.chapter_id == "policy":
            terms.append(f"{market} {product} 关税 贸易政策 市场准入 补贴政策")
            if is_eu_nev:
                terms.append("欧盟对华纯电动汽车反补贴税 关税 2024/2754 型式批准 2018/858 补贴终止")
        elif task.chapter_id in ("risk", "entry", "summary"):
            terms.append(f"{origin}{product}出口{market} 贸易壁垒 政策风险 准入建议")
            if is_eu_nev:
                terms.append(f"{origin}{product}出口{market}反补贴税 补贴终止 市场准入风险")
        fallback.insert(0, f"{origin}{product}出口{market}")
        if is_eu_nev:
            fallback.insert(1, f"{origin}{product}出口{market}反补贴税")
            fallback.insert(2, f"{market}纯电动乘用车新注册量")

    return terms, tuple(dict.fromkeys(f for f in fallback if f))


def _error(code: str, message: str, *, retryable: bool = False, **details) -> ServiceError:
    return ServiceError(m.ErrorInfo(
        code=code, message=message, retryable=retryable, details=details,
    ))


def _resource_not_found(what: str) -> ServiceError:
    return _error("RESOURCE_NOT_FOUND", f"未找到对应的{what}。")


def report_title(spec: m.Spec, template: m.Template) -> str:
    period = spec.period
    return f"{template.title}：{spec.industry}（{spec.region}，{period.from_}–{period.to}）"


def _outline_order(outline: m.Outline) -> list[m.Task]:
    return sorted(outline.chapters, key=lambda task: task.order)


def _reachable(tasks: dict[str, m.Task], start: Iterable[str], *, downstream: bool) -> set[str]:
    """Chapters reachable from `start` through the frozen dependency graph."""
    edges: dict[str, list[str]] = {}
    for task in tasks.values():
        for other in task.depends_on:
            source, target = (other, task.chapter_id) if downstream else (task.chapter_id, other)
            edges.setdefault(source, []).append(target)
    found: set[str] = set()
    frontier = list(start)
    while frontier:
        for chapter_id in edges.get(frontier.pop(), ()):
            if chapter_id not in found:
                found.add(chapter_id)
                frontier.append(chapter_id)
    return found


def _verified_facts(chapters: Iterable[m.Chapter], stale: set[str]) -> list[m.Fact]:
    """Shared facts carried by the given chapters, in chapter order."""
    return [
        fact for chapter in chapters if chapter.chapter_id not in stale
        for fact in chapter.fact_candidates
        if fact.evidence_ids or fact.metric_ids
    ]


def _facts_version(previous: m.FrozenRun, facts: list[m.Fact]) -> str:
    if facts == previous.facts:
        return previous.facts_version
    return "f-" + request_hash([fact.model_dump(mode="json") for fact in facts])


def _summarize_edit(chapter: m.Chapter) -> m.Chapter:
    """Extract an opening excerpt and cited statements from checked editor blocks."""
    titles = {request.chart_id: request.title for request in chapter.chart_requests}
    excerpts: list[str] = []
    facts: list[m.Fact] = []

    def add_text(text: str, source: m.Fact) -> None:
        excerpts.append(text)
        if source.evidence_ids or source.metric_ids:
            facts.append(m.Fact(text=text, evidence_ids=source.evidence_ids,
                                metric_ids=source.metric_ids))

    for block in chapter.blocks:
        if isinstance(block, m.Paragraph):
            add_text(block.text, block)
        elif isinstance(block, m.Table):
            excerpts.append("表格：" + "、".join(block.columns))
            for row in block.rows:
                for column, cell in zip(block.columns, row):
                    add_text(f"{column}：{cell.text}", cell)
        else:
            excerpts.append("图表：" + titles.get(block.chart_id, block.chart_id))
    return chapter.model_copy(update={
        "summary": " ".join(excerpts)[:500], "fact_candidates": facts,
    })


def _stale_ids(outline: m.Outline, stale: set[str]) -> list[str]:
    return [task.chapter_id for task in _outline_order(outline) if task.chapter_id in stale]


def _edit_errors(blocks: Iterable[m.Block], issues: list[m.Issue]) -> list[dict]:
    """Block-level messages in the {path, message} shape the editor renders."""
    positions = {block.block_id: index for index, block in enumerate(blocks)}
    errors: list[dict] = []
    for issue in issues:
        block_id = issue.location.block_id
        path = f"/blocks/{positions[block_id]}" if block_id in positions else "/blocks"
        if {"path": path, "message": issue.description} not in errors:
            errors.append({"path": path, "message": issue.description})
    return errors


@dataclass
class _ChapterResult:
    content: m.Chapter
    context: m.ChapterInput
    assets: dict[str, bytes]


class OrchestrationService:
    """Implements the Orchestration protocol plus the worker-side operations."""

    def __init__(
        self,
        store: Store,
        templates,
        knowledge,
        generation,
        quality,
        export,
        *,
        runtime_root: Path,
        model_id: str = "unconfigured",
        top_k: int = 15,
        max_parallel_chapters: int = 2,
        budget_cny: Decimal = Decimal("100.00"),
        per_call_reserve_cny: Decimal = Decimal("0.10"),
        worker_lost_after: timedelta = WORKER_LOST_AFTER,
        ingest_runner: Callable[[str], object] | None = None,
        clock: Callable[[], datetime] | None = None,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        if type(max_parallel_chapters) is not int or not 1 <= max_parallel_chapters <= 3:
            raise ValueError("max_parallel_chapters must be an integer from 1 to 3")
        self.max_parallel_chapters = max_parallel_chapters
        self._lock = RLock()
        self.store = store
        self.templates = templates
        self.knowledge = knowledge
        self.generation = generation
        self.quality = quality
        self.export = export
        self.runtime_root = Path(runtime_root)
        self.model_id = model_id
        self.top_k = top_k
        self.budget_cny = budget_cny
        self.per_call_reserve_cny = per_call_reserve_cny
        self.worker_lost_after = worker_lost_after
        self.ingest_runner = ingest_runner
        self.clock = clock or (lambda: datetime.now(_UTC))
        self.sleeper = sleeper
        # Run-scoped packs: run_id -> evidence/metric objects and rendered PNGs.
        # Kept across retries of the same run so inherited evidence stays resolvable.
        self._packs: dict[str, dict] = {}
        self._assets: dict[str, dict[str, bytes]] = {}

    # ------------------------------------------------------------------
    # Scheduling (Orchestration protocol)
    # ------------------------------------------------------------------
    def schedule_report(self, payload: object, idempotency_key: str) -> m.JobAccepted:
        spec, template = self.templates.validate_request(payload)
        guard = IdempotencyRequest(
            operation="report_create", target_id="",
            key=idempotency_key,
            hash=request_hash(spec.model_dump(mode="json", by_alias=True)),
        )
        now = self.clock()
        job_id = new_id()
        accepted = {
            "job_id": job_id,
            "report_id": new_id(),
            "previous_job_id": None,
            "status_url": JOB_URL.format(job_id),
        }
        report = ReportRecord(
            report_id=accepted["report_id"], title=report_title(spec, template),
            report_type=template.report_type, template_id=template.template_id,
            template_version=template.version, latest_job_id=job_id, job_status="QUEUED",
        )
        job = JobRecord(
            job_id=job_id, report_id=report.report_id, run_id=new_id(), spec=spec,
            frozen=m.FrozenRun(run_id='pending',spec=spec,template_ref=m.TemplateRef(template_id=template.template_id,version=template.version),source_version_ids=self.store.ready_version_ids(),facts_version='f0',facts=[]),
        )
        job.frozen=job.frozen.model_copy(update={'run_id':job.run_id})
        response = self.store.begin_report(guard, report, job, accepted, now)
        return m.JobAccepted.model_validate(response)

    def assess_coverage(
        self, task: m.Task, evidences: list[m.Evidence], metrics: list[m.Metric]
    ) -> m.Coverage:
        gaps: list[m.Gap] = []
        if not evidences:
            gaps.append(m.Gap(
                question=task.title, code="COVERAGE_INSUFFICIENT",
                reason="冻结资料范围内没有检索到可用证据。", required=task.required,
            ))
        available = {item.indicator for item in metrics if item.value is not None}
        for indicator in task.required_metrics:
            if indicator not in available:
                gaps.append(m.Gap(
                    question=indicator, code="MISSING_REQUIRED_METRIC",
                    reason=f"缺少可用指标「{indicator}」。", required=task.required,
                ))
        if not gaps:
            status = "SUFFICIENT"
        elif evidences:
            status = "PARTIAL"
        else:
            status = "INSUFFICIENT"
        return m.Coverage(status=status, gaps=gaps)

    def prepare_chapter_context(
        self, task: m.Task, frozen_run: m.FrozenRun, predecessors: list[m.Summary]
    ) -> m.ChapterInput:
        spec = frozen_run.spec
        raw_companies = list(getattr(spec, "companies", []) or [])
        entity_ids = _normalize_entity_ids(raw_companies)
        filters = m.Filters(
            entity_ids=entity_ids,
            regions=[spec.region],
            industries=[spec.industry],
            as_of=spec.as_of,
        )
        terms, fallback_terms = _build_chapter_terms(spec, task)
        evidences = self._retrieve_union(
            terms, filters, frozen_run.source_version_ids,
            fallback_terms=fallback_terms,
        )
        raw_metrics = self.knowledge.get_metrics(filters, frozen_run.source_version_ids)
        if (
            spec.report_type == "investment_attraction"
            and task.chapter_id == "capability"
            and spec.region != "中国"
            and (evidences or raw_metrics)
        ):
            # Region demand is anchored on spec.region; enterprise capability may also
            # draw on national public annual reports for candidate suppliers.
            national_filters = m.Filters(
                entity_ids=filters.entity_ids,
                regions=["中国"],
                industries=filters.industries,
                as_of=filters.as_of,
            )
            segment = (getattr(spec, "target_segment", "") or "").strip()
            cap_terms = [
                f"{spec.industry} {segment} 动力电池 企业年报 产能与技术".strip(),
                "宁德时代年度报告 动力电池系统销量 电芯",
                "比亚迪年度报告 新能源汽车 动力电池",
            ]
            extra_cap = self._retrieve_union(
                cap_terms,
                national_filters,
                frozen_run.source_version_ids,
                fallback_terms=(f"{spec.industry}{segment}",),
            )
            existing_ids = {ev.evidence_id for ev in evidences}
            for ev in extra_cap[:6]:
                if ev.evidence_id not in existing_ids:
                    evidences.append(ev)
                    existing_ids.add(ev.evidence_id)
        if (
            spec.report_type == "enterprise_comparison"
            and entity_ids
            and (raw_metrics or evidences)
        ):
            keywords = _entity_match_keywords(raw_companies, entity_ids)
            broad_filters = m.Filters(
                entity_ids=[],
                regions=filters.regions,
                industries=filters.industries,
                as_of=filters.as_of,
            )
            entity_terms = [f"{kw} {task.title}" for kw in keywords if len(kw) >= 2][:4]
            extra_hits = self._retrieve_union(
                [*entity_terms, *terms],
                broad_filters,
                frozen_run.source_version_ids,
                fallback_terms=tuple(kw for kw in keywords if len(kw) >= 2),
            )
            existing_ids = {ev.evidence_id for ev in evidences}
            for ev in extra_hits:
                if ev.evidence_id in existing_ids:
                    continue
                haystack = f"{ev.title} {ev.excerpt}".lower()
                if any(kw.lower() in haystack for kw in keywords):
                    evidences.append(ev)
                    existing_ids.add(ev.evidence_id)
        calculation = self.quality.calculate_metrics(raw_metrics, task)
        evidences, metrics = self._merge_package(
            frozen_run.run_id, evidences, calculation.metrics,
            predecessors, frozen_run.facts, frozen_run.source_version_ids,
        )
        return m.ChapterInput(
            run_id=frozen_run.run_id, spec=spec, template_ref=frozen_run.template_ref,
            source_version_ids=frozen_run.source_version_ids,
            facts_version=frozen_run.facts_version, facts=frozen_run.facts,
            task=task, predecessors=predecessors, evidences=evidences,
            metrics=metrics, gaps=calculation.gaps,
        ).model_copy(deep=True)

    def _retrieve_union(
        self,
        terms: list[str],
        filters: m.Filters,
        source_version_ids: list[str],
        *,
        fallback_terms: tuple[str, ...] = (),
    ) -> list[m.Evidence]:
        """Fuse all focused queries, using broad queries only to fill gaps."""
        merged: dict[str, m.Evidence] = {}
        scores: Counter[str] = Counter()
        queried = set()
        for index, term in enumerate([*terms, *fallback_terms]):
            if index >= len(terms) and len(merged) >= self.top_k:
                break
            text = term.strip()
            if not text or text in queried:
                continue
            queried.add(text)
            hits = self.knowledge.retrieve(text, filters, self.top_k, source_version_ids)
            seen = set()
            for rank, evidence in enumerate(hits, 1):
                key = evidence.evidence_id
                if key not in seen:
                    seen.add(key)
                    merged.setdefault(key, evidence)
                    scores[key] += 1.0 / (60 + rank)

        def relevance(item: m.Evidence) -> float:
            excerpt = "".join(item.excerpt.split())
            metadata = re.match(r"^(目录|索引|主题分类|分类号|发文字号|信息分类|发布日期|发布机构)", excerpt)
            heading = (metadata or re.search(r"(?:\.{3,}|…{2,})\d+", excerpt)) and not re.search(r"[。！？；]", excerpt)
            if any(word in excerpt for word in ("新能源汽车购买限制", "交通基础设施建设", "动力电池系统销量", "Wh/kg")):
                return scores[item.evidence_id] * 1.6
            weight = 0.8 if len(excerpt) < 35 or heading else 1.0
            return scores[item.evidence_id] * weight

        # Stable ties follow query order and then the original rank.
        counts: Counter[str] = Counter()
        selected, deferred = [], []
        for item in sorted(merged.values(), key=relevance, reverse=True):
            if counts[item.document_version_id] >= 4:
                deferred.append(item)
                continue
            counts[item.document_version_id] += 1
            selected.append(item)
            if len(selected) == self.top_k:
                return selected
        return selected + deferred[:self.top_k - len(selected)]

    def _merge_package(
        self,
        run_id: str,
        evidences: list[m.Evidence],
        metrics: list[m.Metric],
        predecessors: list[m.Summary],
        facts: list[m.Fact],
        source_version_ids: list[str],
    ) -> tuple[list[m.Evidence], list[m.Metric]]:
        """Merge retrieved items with everything referenced inside the package."""
        # Stage retrieval results locally until finish_attempt accepts the chapter.
        with self._lock:
            previous = self._packs.get(run_id, {"evidences": {}, "metrics": {}})
            pack = {kind: items.copy() for kind, items in previous.items()}
        for evidence in evidences:
            pack["evidences"][evidence.evidence_id] = evidence
        for metric in metrics:
            pack["metrics"][metric.metric_id] = metric
        self._resolve_metric_sources(pack, metrics, source_version_ids)
        wanted_evidence = {item.evidence_id for item in evidences}
        wanted_metric = {item.metric_id for item in metrics}
        for metric in metrics:
            # Metric sources and formula inputs must resolve inside the package.
            wanted_evidence.update(metric.source_evidence_ids)
            wanted_metric.update(metric.input_metric_ids)
        for fact in [*predecessors, *facts]:
            wanted_evidence.update(fact.evidence_ids)
            wanted_metric.update(fact.metric_ids)
        missing = wanted_evidence.difference(pack["evidences"])
        missing_metric = wanted_metric.difference(pack["metrics"])
        if missing or missing_metric:
            raise _error(
                "INVALID_CHAPTER_INPUT",
                "章节证据包存在未解析的证据或指标引用。",
                evidence_ids=sorted(missing), metric_ids=sorted(missing_metric),
            )
        merged_evidence = [pack["evidences"][key] for key in sorted(wanted_evidence)]
        merged_metric = [pack["metrics"][key] for key in sorted(wanted_metric)]
        return merged_evidence, merged_metric

    def _resolve_metric_sources(
        self, pack: dict, metrics: list[m.Metric], source_version_ids: list[str]
    ) -> None:
        """Fetch evidence objects that metrics reference but retrieval missed."""
        referenced = {
            evidence_id
            for metric in metrics
            for evidence_id in metric.source_evidence_ids
        }
        unresolved = referenced.difference(pack["evidences"])
        if not unresolved:
            return
        resolver = getattr(self.knowledge, "get_evidences", None)
        if resolver is None:
            raise _error(
                "INVALID_CHAPTER_INPUT",
                "知识库不支持按 ID 解析指标来源证据。",
                evidence_ids=sorted(unresolved),
            )
        for evidence in resolver(sorted(unresolved), source_version_ids):
            pack["evidences"][evidence.evidence_id] = evidence
        still_missing = referenced.difference(pack["evidences"])
        if still_missing:
            raise _error(
                "INVALID_CHAPTER_INPUT",
                "指标来源证据不在冻结资料范围内。",
                evidence_ids=sorted(still_missing),
            )

    def _load_pack(self, job: JobRecord) -> dict:
        with self._lock:
            pack = self._packs.setdefault(job.run_id, {"evidences": {}, "metrics": {}})
            if job.context and not pack["evidences"] and not pack["metrics"]:
                for key, payload in job.context.get("evidences", {}).items():
                    pack["evidences"][key] = m.Evidence.model_validate(payload)
                for key, payload in job.context.get("metrics", {}).items():
                    pack["metrics"][key] = m.Metric.model_validate(payload)
            return pack

    # ------------------------------------------------------------------
    # Worker pass
    # ------------------------------------------------------------------
    def run_cycle(self) -> dict:
        """One worker pass: recovery, ingest processing, one job, one export."""
        now = self.clock()
        lost = self.store.fail_stale_jobs(now - self.worker_lost_after, now)
        for job_id in lost:
            logger.warning("job %s marked WORKER_LOST", job_id)
            job = self.store.get_job(job_id)
            if job is not None:
                self._mirror_job_status(job.report_id, job_id, "FAILED", now)
        result = {"job": None, "export": None, "ingest": 0, "lost": lost}
        result["ingest"] = self._process_ingests()
        job = self.store.claim_next_queued(now)
        if job is not None:
            result["job"] = job.job_id
            self._execute_job(job)
        export = self.store.claim_next_export(self.clock())
        if export is not None:
            result["export"] = export.export_id
            self._execute_export(export)
        return result

    def _process_ingests(self) -> int:
        if self.ingest_runner is None:
            return 0
        processed = 0
        for version in self.store.queued_ingest_version_ids():
            try:
                if self.ingest_runner(version):
                    processed += 1
            except ServiceError as exc:
                logger.error("ingest %s failed: %s", version, exc.error.code)
        return processed

    # ------------------------------------------------------------------
    # Job lifecycle
    # ------------------------------------------------------------------
    def _execute_job(self, claimed: JobRecord) -> None:
        job_id = claimed.job_id
        self.store.heartbeat_job(job_id, self.clock())
        self._mirror_job_status(claimed.report_id, job_id, "RUNNING", self.clock())
        self._load_pack(claimed)
        if claimed.frozen is None or not claimed.chapters:
            planned = self._plan_job(claimed)
            if planned is None:
                return
            frozen, outline = planned
        elif claimed.base_version_id is not None:
            # A rewrite keeps the frozen outline of its base version.
            frozen = claimed.frozen
            outline = self._start_rewrite(claimed)
            if outline is None:
                return
        else:
            frozen = claimed.frozen
            outline = self._outline(frozen)
            self._reset_for_retry(claimed)
        tasks = {task.chapter_id: task for task in outline.chapters}
        failed: dict[str, m.ErrorInfo] = {}
        while True:
            job = self.store.get_job(job_id)
            assert job is not None
            if job.status != "RUNNING":
                return  # cancelled mid-flight; keep succeeded chapters
            succeeded = {
                record.chapter_id for record in job.chapters
                if record.status == "SUCCEEDED"
            }
            ready = [
                record for record in job.chapters
                if record.status in ("PENDING", "WAITING_DEPENDENCY")
                and set(tasks[record.chapter_id].depends_on) <= succeeded
            ]
            if not ready:
                break
            ready.sort(key=lambda record: tasks[record.chapter_id].order)
            batch = [tasks[record.chapter_id] for record in ready[:self.max_parallel_chapters]]
            if len(batch) == 1:
                results = [self._run_chapter(job_id, frozen, batch[0])]
            else:
                with ThreadPoolExecutor(max_workers=len(batch)) as pool:
                    futures = [pool.submit(self._run_chapter, job_id, frozen, task) for task in batch]
                    results = [future.result() for future in futures]

            # Commit in outline order, independently of worker completion order.
            lost_attempt = False
            for task, (attempt_id, result) in zip(batch, results):
                with self._lock:
                    if isinstance(result, _ChapterResult):
                        updated = self._commit_chapter(job_id, frozen, attempt_id, result)
                        if updated is not None:
                            frozen = updated
                            continue
                    elif result is not None and self.store.finish_attempt(
                        job_id, task.chapter_id, attempt_id, error=result,
                    ):
                        failed[task.chapter_id] = result
                        self._skip_dependents(job_id, tasks, task.chapter_id, result)
                        continue
                    lost_attempt = True
            if lost_attempt:
                return
        self._finalize_job(job_id, frozen, tasks, failed)

    def _outline(self, frozen: m.FrozenRun) -> m.Outline:
        template = self.templates.get_template(
            frozen.template_ref.template_id, frozen.template_ref.version,
        )
        return self.generation.plan_outline(frozen.spec, template)

    def _plan_job(self, claimed: JobRecord) -> tuple[m.FrozenRun, m.Outline] | None:
        job_id = claimed.job_id
        now = self.clock()
        report = self.store.get_report(claimed.report_id)
        assert report is not None
        template = self.templates.get_template(report.template_id, report.template_version)
        try:
            outline = self.generation.plan_outline(claimed.spec, template)
        except ServiceError as exc:
            self.store.update_job(
                job_id, status="FAILED", stage=None, error=exc.error, now=now,
            )
            self.store.set_report_job(claimed.report_id, job_id, "FAILED", now)
            return None
        frozen = m.FrozenRun(
            run_id=claimed.run_id, spec=claimed.spec, template_ref=m.TemplateRef(
                template_id=template.template_id, version=template.version,
            ),
            source_version_ids=claimed.frozen.source_version_ids if claimed.frozen else self.store.ready_version_ids(),
            facts_version="f0", facts=[],
        )
        chapters = [
            ChapterRecord(
                chapter_id=task.chapter_id,
                status="PENDING" if not task.depends_on else "WAITING_DEPENDENCY",
            )
            for task in sorted(outline.chapters, key=lambda item: item.order)
        ]
        self.store.update_job(
            job_id, frozen=frozen, stage="GENERATING", now=self.clock(),
        )
        self.store.replace_chapters(job_id, chapters)
        return frozen, outline

    def _reset_for_retry(self, claimed: JobRecord) -> None:
        """Re-queue failed and skipped chapters; keep verified results."""
        for record in claimed.chapters:
            if record.status in ("FAILED", "RUNNING"):
                self.store.update_chapter(
                    claimed.job_id, record.chapter_id, status="PENDING", error=None,
                )
            elif record.status == "SKIPPED":
                self.store.update_chapter(
                    claimed.job_id, record.chapter_id,
                    status="WAITING_DEPENDENCY", error=None,
                )
        self.store.update_job(
            claimed.job_id, stage="GENERATING", error=None,
            now=self.clock(),
        )
        self.store.heartbeat_job(claimed.job_id, self.clock())

    def _run_chapter(
        self,
        job_id: str,
        frozen: m.FrozenRun,
        task: m.Task,
    ) -> tuple[str, _ChapterResult | m.ErrorInfo | None]:
        chapter_id = task.chapter_id
        attempt_id = new_id()
        self.store.update_chapter(
            job_id, chapter_id, status="RUNNING", attempt_id=attempt_id,
        )
        self.store.heartbeat_job(job_id, self.clock())
        transient = 0
        format_retries = 0
        attempt = 0
        repair_feedback: list[dict] | None = None
        last_error_sig: tuple[str, ...] | None = None
        while True:
            current = self.store.get_job(job_id)
            chapter = next(c for c in current.chapters if c.chapter_id == chapter_id)
            if current.status != 'RUNNING' or chapter.status != 'RUNNING' or chapter.attempt_id != attempt_id:
                return attempt_id, None
            attempt += 1
            self.store.heartbeat_job(job_id, self.clock())
            try:
                if repair_feedback:
                    return attempt_id, self._generate_and_check(
                        job_id, frozen, task, repair_feedback=repair_feedback,
                    )
                return attempt_id, self._generate_and_check(job_id, frozen, task)
            except ServiceError as exc:
                error = exc.error
                if not error.retryable or attempt >= MAX_ATTEMPTS:
                    return attempt_id, error
                if error.code in FORMAT_CODES:
                    if format_retries >= FORMAT_EXTRA:
                        return attempt_id, error
                    details_list = error.details.get("issue_details") if isinstance(error.details, dict) else None
                    if isinstance(details_list, list) and details_list:
                        sig = tuple(sorted(
                            f"{d.get('code')}:{d.get('block_id')}:{d.get('description')}"
                            for d in details_list if isinstance(d, dict)
                        ))
                        if last_error_sig is not None and sig == last_error_sig:
                            return attempt_id, error
                        last_error_sig = sig
                        repair_feedback = details_list
                    else:
                        repair_feedback = [{
                            "code": error.code,
                            "chapter_id": chapter_id,
                            "description": error.message,
                        }]
                    format_retries += 1
                else:
                    if transient >= TRANSIENT_EXTRA:
                        return attempt_id, error
                    transient += 1
                self.store.update_chapter(
                    job_id, chapter_id, retries=attempt, expected_attempt_id=attempt_id,
                )
                self.sleeper(min(2.0 ** attempt, 5.0))
                continue
            except Exception as exc:  # infrastructure bug: fail fast, keep the rest
                logger.exception("chapter %s crashed", chapter_id)
                return attempt_id, m.ErrorInfo(
                    code="ORCHESTRATION_ERROR", message=str(exc), retryable=False, details={},
                )

    def _commit_chapter(
        self, job_id: str, frozen: m.FrozenRun, attempt_id: str, result: _ChapterResult,
    ) -> m.FrozenRun | None:
        content = result.content
        facts = [*frozen.facts, *_verified_facts([content], set())]
        updated = frozen.model_copy(update={
            "facts": facts, "facts_version": _facts_version(frozen, facts),
        })
        pack = {kind: items.copy() for kind, items in self._packs[frozen.run_id].items()}
        pack["evidences"].update((item.evidence_id, item) for item in result.context.evidences)
        pack["metrics"].update((item.metric_id, item) for item in result.context.metrics)
        context = {
            kind: {key: item.model_dump(mode="json", by_alias=True) for key, item in items.items()}
            for kind, items in pack.items()
        }
        if self.store.finish_attempt(job_id, content.chapter_id, attempt_id, content=content,
                                     frozen=updated, context=context):
            self._packs[frozen.run_id] = pack
            self._assets.setdefault(frozen.run_id, {}).update(result.assets)
            return updated
        return None

    def _skip_dependents(
        self,
        job_id: str,
        tasks: dict[str, m.Task],
        chapter_id: str,
        error: m.ErrorInfo,
    ) -> None:
        changed = True
        skipped = {chapter_id}
        while changed:
            changed = False
            job = self.store.get_job(job_id)
            assert job is not None
            for record in job.chapters:
                if record.chapter_id in skipped:
                    continue
                # Carried chapters of a rewrite keep their approved content.
                if record.status not in ("PENDING", "WAITING_DEPENDENCY", "RUNNING"):
                    continue
                deps = set(tasks[record.chapter_id].depends_on)
                if deps & skipped:
                    self.store.update_chapter(
                        job_id, record.chapter_id, status="SKIPPED",
                        error=m.ErrorInfo(
                            code="DEPENDENCY_FAILED",
                            message=f"依赖的章节「{chapter_id}」未成功，本章已跳过。",
                            retryable=False,
                            details={"failed_chapter_ids": sorted(deps & skipped)},
                        ),
                    )
                    skipped.add(record.chapter_id)
                    changed = True

    def _generate_and_check(
        self,
        job_id: str,
        frozen: m.FrozenRun,
        task: m.Task,
        *,
        repair_feedback: list[dict] | None = None,
    ) -> _ChapterResult:
        job = self.store.get_job(job_id)
        assert job is not None
        chapters = {record.chapter_id: record for record in job.chapters}
        predecessors = [
            summarize_chapter(chapters[dep].content)
            for dep in task.depends_on
            if dep in chapters and chapters[dep].content is not None
        ]
        context = self.prepare_chapter_context(task, frozen, predecessors)
        if context.evidences:
            self.store.heartbeat_job(job_id, self.clock())
            with self._lock:
                self._reserve_budget(job_id, task.chapter_id)
        gen_fn = self.generation.generate_synthesis if task.depends_on else self.generation.generate_chapter
        if repair_feedback and "repair_feedback" in inspect.signature(gen_fn).parameters:
            chapter = gen_fn(context, repair_feedback=repair_feedback)
        else:
            chapter = gen_fn(context)
        quality = self.quality.validate_chapter(chapter, context.evidences, context.metrics)
        blocking_issues = [
            issue for issue in quality.issues if issue.severity == "BLOCK"
        ]
        if blocking_issues:
            retryable = all(issue.code in RETRYABLE_QUALITY_CODES for issue in blocking_issues)
            raise _error(
                "QUALITY_BLOCK", "章节质量检查存在 BLOCK 问题。",
                retryable=retryable,
                issues=[issue.issue_id for issue in blocking_issues],
                issue_details=[
                    {
                        "issue_id": issue.issue_id,
                        "code": issue.code,
                        "chapter_id": issue.location.chapter_id if issue.location else task.chapter_id,
                        "block_id": issue.location.block_id if issue.location else None,
                        "related_ids": list(issue.related_ids),
                        "description": issue.description,
                    }
                    for issue in blocking_issues
                ],
            )
        charts = self.quality.build_charts(
            chapter.chapter_id, context.metrics, chapter.chart_requests,
        )
        blocking = [
            issue.issue_id for issue in charts.issues if issue.severity == "BLOCK"
        ]
        if blocking:
            raise _error(
                "QUALITY_BLOCK", "图表数据存在 BLOCK 问题。", issues=blocking,
            )
        assets = {chart.asset_id: render_chart_png(chart) for chart in charts.charts}
        return _ChapterResult(chapter, context, assets)

    # ------------------------------------------------------------------
    # Version snapshot
    # ------------------------------------------------------------------
    def _finalize_job(
        self,
        job_id: str,
        frozen: m.FrozenRun,
        tasks: dict[str, m.Task],
        failed: dict[str, m.ErrorInfo],
    ) -> None:
        job = self.store.get_job(job_id)
        assert job is not None
        if job.status != "RUNNING":
            return
        now = self.clock()
        required_failed = [
            chapter_id for chapter_id, error in failed.items()
            if tasks[chapter_id].required
        ]
        if required_failed:
            self.store.finalize_job(job_id, job.run_id, status="FAILED",
                                    error=failed[required_failed[0]], now=now)
            return
        # Chapters that never became ready (e.g. their dependencies failed).
        for record in job.chapters:
            if record.status in ("WAITING_DEPENDENCY", "RUNNING", "PENDING"):
                self.store.update_chapter(
                    job_id, record.chapter_id, status="SKIPPED",
                    error=m.ErrorInfo(
                        code="DEPENDENCY_FAILED", message="前置章节未成功，本章已跳过。",
                        retryable=False, details={},
                    ),
                )
        if job.base_version_id is None:
            self._save_snapshot(job, frozen, failed=bool(failed))
            return
        base = self.store.get_version(job.report_id, job.base_version_id)
        if base is None:
            self.store.finalize_job(
                job_id, job.run_id, status="FAILED",
                error=_resource_not_found("报告版本").error, now=now,
            )
            return
        self._save_rewrite(job, frozen, base, failed=bool(failed))

    def _save_snapshot(
        self, job: JobRecord, frozen: m.FrozenRun, *, failed: bool
    ) -> None:
        now = self.clock()
        template = self.templates.get_template(
            frozen.template_ref.template_id, frozen.template_ref.version,
        )
        pack = self._load_pack(job)
        outline = self._outline(frozen)
        chapters = [
            record.content for record in job.chapters if record.content is not None
        ]
        metrics = sorted(pack["metrics"].values(), key=lambda item: item.metric_id)
        charts: list[m.Chart] = []
        chart_issues: list[m.Issue] = []
        for chapter in chapters:
            result = self.quality.build_charts(
                chapter.chapter_id, metrics, chapter.chart_requests,
            )
            charts.extend(result.charts)
            chart_issues.extend(result.issues)
        document = m.ReportDocument(
            run_id=job.run_id, spec=frozen.spec, template_ref=frozen.template_ref,
            source_version_ids=frozen.source_version_ids,
            facts_version=frozen.facts_version, facts=frozen.facts,
            version_id=new_id(), parent_version_id=None, created_at=now,
            stale_chapter_ids=[], exportable=False,
            report_id=job.report_id, schema_version="1.0",
            layout_version=template.layout_version, model_id=self.model_id,
            outline=outline, chapters=chapters,
            evidences=sorted(pack["evidences"].values(), key=lambda item: item.evidence_id),
            metrics=metrics, charts=charts, quality=m.QualitySummary(rules=[], issues=[]),
        )
        quality = self.quality.validate_report(document)
        known = {issue.issue_id for issue in quality.issues}
        quality.issues.extend(
            issue for issue in chart_issues if issue.issue_id not in known
        )
        document.quality = quality
        blocked = any(issue.severity == "BLOCK" for issue in quality.issues)
        if blocked:
            self._fail_with_draft(job, document, now)
            return
        if not self._prepare_publication(job, document, now):
            return
        self.store.finalize_job(
            job.job_id, job.run_id, status=self._completion_status(job, document, failed),
            document=document, now=self.clock(),
        )

    def _exportable(self, document: m.ReportDocument) -> bool:
        """Formal export needs every required chapter, nothing stale and all required checks."""
        present = {chapter.chapter_id for chapter in document.chapters}
        return (
            not document.stale_chapter_ids
            and all(
                task.chapter_id in present
                for task in document.outline.chapters if task.required
            )
            and not any(
                rule.required and rule.result == "NOT_CHECKED"
                for rule in document.quality.rules
            )
        )

    def _prepare_publication(self, job: JobRecord, document: m.ReportDocument,
                             now: datetime) -> bool:
        """Write chart assets and settle exportability; FAIL the job on an invalid snapshot."""
        try:
            self._write_assets(document)
            document.exportable = self._exportable(document)
            check_snapshot(document)
            return True
        except (ValueError, OSError) as exc:
            logger.exception("snapshot for job %s failed validation", job.job_id)
            self.store.finalize_job(
                job.job_id, job.run_id, status="FAILED", document=document,
                error=m.ErrorInfo(code="INVALID_SNAPSHOT", message="报告快照未通过一致性检查。",
                                  retryable=False, details={"reason": str(exc)}), now=now,
            )
            return False

    @staticmethod
    def _completion_status(job: JobRecord, document: m.ReportDocument, failed: bool) -> str:
        if document.quality.issues or failed or any(
            record.status == "SKIPPED" for record in job.chapters
        ):
            return "COMPLETED_WITH_WARNINGS"
        return "COMPLETED"

    def _derive_document(
        self, base: m.ReportDocument, chapters: list[m.Chapter],
        evidences: Iterable[m.Evidence], metrics: Iterable[m.Metric], *,
        run_id: str, model_id: str,
        parent_version_id: str, stale_chapter_ids: list[str], now: datetime,
    ) -> m.ReportDocument:
        """Build a version derived from `base`, then run the whole-report checks."""
        metrics = sorted(metrics, key=lambda item: item.metric_id)
        charts: list[m.Chart] = []
        chart_issues: list[m.Issue] = []
        for chapter in chapters:
            result = self.quality.build_charts(
                chapter.chapter_id, metrics, chapter.chart_requests,
            )
            charts.extend(result.charts)
            chart_issues.extend(result.issues)
        facts = _verified_facts(chapters, set(stale_chapter_ids))
        document = base.model_copy(update={
            "run_id": run_id, "facts_version": _facts_version(base, facts), "facts": facts,
            "model_id": model_id,
            "version_id": new_id(), "parent_version_id": parent_version_id,
            "created_at": now, "stale_chapter_ids": stale_chapter_ids,
            "exportable": False, "chapters": chapters,
            "evidences": sorted(evidences, key=lambda item: item.evidence_id),
            "metrics": metrics, "charts": charts,
            "quality": m.QualitySummary(rules=[], issues=[]),
        })
        quality = self.quality.validate_report(document)
        known = {issue.issue_id for issue in quality.issues}
        quality.issues.extend(
            issue for issue in chart_issues if issue.issue_id not in known
        )
        document.quality = quality
        return document

    def _fail_with_draft(self, job: JobRecord, document: m.ReportDocument, now: datetime) -> None:
        self.store.finalize_job(
            job.job_id, job.run_id, status="FAILED", document=document,
            error=m.ErrorInfo(code="QUALITY_BLOCK", message="全文质量检查存在 BLOCK 问题，已保留草稿。",
                              retryable=False, details={}), now=now,
        )

    def _write_assets(self, document: m.ReportDocument) -> None:
        """Persist chart PNGs under the frozen version so exports can resolve them."""
        with self._lock:
            assets = self._assets.get(document.run_id, {}).copy()
        directory = self.runtime_root / "assets" / document.version_id
        directory.mkdir(parents=True, exist_ok=True)
        for chart in document.charts:
            payload = assets.get(chart.asset_id)
            if payload is None:
                payload = render_chart_png(chart)
            (directory / f"{chart.asset_id}.png").write_bytes(payload)

    def _reserve_budget(self, job_id: str, chapter_id: str) -> None:
        job = self.store.get_job(job_id)
        assert job is not None
        projected = job.estimated_cost_cny + self.per_call_reserve_cny
        if not self.store.reserve_budget(self.per_call_reserve_cny, self.budget_cny):
            raise _error(
                "BUDGET_LIMIT",
                "预计调用费用超过剩余预算，已停止模型调用。",
                budget_cny=str(self.budget_cny),
            )
        self.store.update_job(
            job_id, estimated_cost_cny=projected, now=self.clock(),
        )

    # ------------------------------------------------------------------
    # Chapter edits and rewrites (R12)
    # ------------------------------------------------------------------
    def edit_chapter(self, report_id: str, chapter_id: str, edit: m.Edit) -> m.Edited:
        """Replace one chapter's blocks with a derived version of `base_version_id`."""
        report = self.store.get_report(report_id)
        if report is None:
            raise _resource_not_found("报告")
        base = self.store.get_version(report_id, edit.base_version_id)
        if base is None:
            raise _resource_not_found("报告版本")
        previous = next(
            (item for item in base.chapters if item.chapter_id == chapter_id), None,
        )
        if previous is None:
            raise _resource_not_found("章节")
        if not edit.blocks:
            raise _error(
                "VALIDATION_ERROR", "章节修改未通过检查，未保存新版本。",
                errors=[{"path": "/blocks", "message": "章节至少保留一个内容块。"}],
            )
        kept = {block.block_id for block in edit.blocks if isinstance(block, m.ChartRef)}
        chapter = previous.model_copy(update={
            "blocks": edit.blocks, "summary": "", "fact_candidates": [],
            "chart_requests": [r for r in previous.chart_requests if r.block_id in kept],
        })
        # Edits may only cite evidence and metrics that the base version resolves.
        blocking = [
            issue for issue in self.quality.validate_chapter(
                chapter, base.evidences, base.metrics,
            ).issues if issue.severity == "BLOCK"
        ]
        if not blocking:
            chapter = _summarize_edit(chapter)
            tasks = {task.chapter_id: task for task in base.outline.chapters}
            stale = set(base.stale_chapter_ids) | _reachable(
                tasks, [chapter_id], downstream=True,
            )
            # A manual edit refreshes the chapter unless a predecessor is still stale.
            if not _reachable(tasks, [chapter_id], downstream=False) & stale:
                stale.discard(chapter_id)
            document = self._derive_document(
                base,
                [chapter if item.chapter_id == chapter_id else item for item in base.chapters],
                base.evidences, base.metrics,
                run_id=base.run_id,
                model_id=base.model_id, parent_version_id=base.version_id,
                stale_chapter_ids=_stale_ids(base.outline, stale), now=self.clock(),
            )
            # STALE_CHAPTER only withholds export; any other BLOCK rejects the edit.
            blocking = [
                issue for issue in document.quality.issues
                if issue.severity == "BLOCK" and issue.code != "STALE_CHAPTER"
            ]
        if blocking:
            raise _error(
                "VALIDATION_ERROR", "章节修改未通过检查，未保存新版本。",
                errors=_edit_errors(edit.blocks, blocking),
            )
        document.exportable = self._exportable(document)
        try:
            check_snapshot(document)
        except ValueError as exc:
            raise _error(
                "VALIDATION_ERROR", "章节修改未通过一致性检查，未保存新版本。",
                errors=[{"path": "/blocks", "message": str(exc)}],
            ) from exc
        self._write_assets(document)
        # Compare-and-swap: the base must still be the current version.
        self.store.save_version(
            document, make_current=True, now=self.clock(),
            base_version_id=base.version_id,
        )
        return m.Edited(
            new_version_id=document.version_id,
            stale_chapter_ids=document.stale_chapter_ids,
            exportable=document.exportable,
        )

    def regenerate_chapter(
        self, report_id: str, chapter_id: str, rewrite: m.Rewrite, idempotency_key: str,
    ) -> m.JobAccepted:
        """Queue a rewrite of one chapter, or of its stale dependents."""
        guard = IdempotencyRequest(
            operation="chapter_rewrite", target_id=f"{report_id}/{chapter_id}",
            key=idempotency_key, hash=request_hash(rewrite.model_dump(mode="json")),
            report_id=report_id,
        )
        # An accepted key replays its response even after the base version moved on.
        replay = self.store.replay(guard)
        if replay is not None:
            return m.JobAccepted.model_validate(replay)
        report = self.store.get_report(report_id)
        if report is None:
            raise _resource_not_found("报告")
        base = self.store.get_version(report_id, rewrite.base_version_id)
        if base is None:
            raise _resource_not_found("报告版本")
        tasks = {task.chapter_id: task for task in base.outline.chapters}
        if chapter_id not in tasks:
            raise _resource_not_found("章节")
        if report.current_version_id != base.version_id:
            raise version_conflict(report.current_version_id)
        stale = set(base.stale_chapter_ids)
        if rewrite.scope == "chapter":
            # Rewriting on stale predecessors would reproduce outdated conclusions.
            waiting = sorted(_reachable(tasks, [chapter_id], downstream=False) & stale)
            if waiting:
                raise _error(
                    "INVALID_JOB_STATE", "本章的前置章节已过期，请先更新这些章节。",
                    chapter_ids=waiting,
                )
            targets = {chapter_id}
        else:
            targets = _reachable(tasks, [chapter_id], downstream=True) & stale
            if not targets:
                raise _error("INVALID_JOB_STATE", "该章节没有需要更新的过期下游章节。")
            # Visit in dependency order. A chapter whose own predecessors stay
            # stale in this job cannot be refreshed yet and keeps its stale flag.
            blocked: set[str] = set()
            fresh = set(targets)
            pending = {
                target: [item for item in tasks[target].depends_on if item in targets]
                for target in targets
            }
            for target in TopologicalSorter(pending).static_order():
                waiting = _reachable(tasks, [target], downstream=False) & (stale - fresh)
                if waiting:
                    blocked |= waiting & (stale - targets)
                    fresh.discard(target)
            if not fresh:
                raise _error(
                    "INVALID_JOB_STATE", "待更新章节的前置章节已过期，请先重写这些前置章节。",
                    chapter_ids=sorted(blocked),
                )
            targets = fresh
        carried = {
            item.chapter_id: item for item in base.chapters
            if item.chapter_id not in targets
        }
        facts = _verified_facts(carried.values(), stale)
        job_id, run_id = new_id(), new_id()
        chapters: list[ChapterRecord] = []
        for task in _outline_order(base.outline):
            if task.chapter_id in carried:
                # Untouched chapters ride along as already approved content.
                chapters.append(ChapterRecord(
                    chapter_id=task.chapter_id, status="SUCCEEDED",
                    content=carried[task.chapter_id],
                ))
            elif task.chapter_id in targets:
                chapters.append(ChapterRecord(
                    chapter_id=task.chapter_id,
                    status=(
                        "WAITING_DEPENDENCY" if set(task.depends_on) & targets
                        else "PENDING"
                    ),
                ))
        job = JobRecord(
            job_id=job_id, report_id=report_id, run_id=run_id, spec=base.spec,
            frozen=m.FrozenRun(
                run_id=run_id, spec=base.spec, template_ref=base.template_ref,
                source_version_ids=base.source_version_ids,
                facts_version=_facts_version(base, facts), facts=facts,
            ),
            # The base version's evidence and metrics seed the run pack.
            context={
                "evidences": {
                    item.evidence_id: item.model_dump(mode="json", by_alias=True)
                    for item in base.evidences
                },
                "metrics": {
                    item.metric_id: item.model_dump(mode="json", by_alias=True)
                    for item in base.metrics
                },
            },
            chapters=chapters, base_version_id=base.version_id,
            rewrite_scope=rewrite.scope, target_chapter_id=chapter_id,
        )
        accepted = {
            "job_id": job_id, "report_id": report_id, "previous_job_id": None,
            "status_url": JOB_URL.format(job_id),
        }
        return m.JobAccepted.model_validate(
            self.store.begin_rewrite(guard, job, accepted, self.clock())
        )

    def _start_rewrite(self, claimed: JobRecord) -> m.Outline | None:
        """Claim-time base check: spend no model calls on a superseded version."""
        base = self.store.get_version(claimed.report_id, claimed.base_version_id)
        report = self.store.get_report(claimed.report_id)
        if base is None:
            error = _resource_not_found("报告版本").error
        elif report is None or report.current_version_id != base.version_id:
            error = version_conflict(
                report.current_version_id if report else None,
            ).error
        else:
            self._reset_for_retry(claimed)
            return base.outline
        self.store.finalize_job(
            claimed.job_id, claimed.run_id, status="FAILED", error=error,
            now=self.clock(),
        )
        return None

    def _save_rewrite(
        self, job: JobRecord, frozen: m.FrozenRun, base: m.ReportDocument, *, failed: bool,
    ) -> None:
        """Publish the rewritten version; the store refuses once its base is superseded."""
        now = self.clock()
        pack = self._load_pack(job)
        tasks = {task.chapter_id: task for task in base.outline.chapters}
        previous = {item.chapter_id: item for item in base.chapters}
        records = {record.chapter_id: record for record in job.chapters}
        chapters: list[m.Chapter] = []
        refreshed: set[str] = set()
        changed: set[str] = set()
        for task in _outline_order(base.outline):
            record = records.get(task.chapter_id)
            # A target that failed keeps the content it has in the base version.
            content = (
                record.content if record is not None and record.content is not None
                else previous.get(task.chapter_id)
            )
            if content is None:
                continue
            chapters.append(content)
            # Carried chapters have no attempt in this job.
            if (
                record is not None and record.status == "SUCCEEDED"
                and record.attempt_id is not None
            ):
                refreshed.add(task.chapter_id)
                if content != previous.get(task.chapter_id):
                    changed.add(task.chapter_id)
        # Only a chapter whose text actually changed makes its dependents stale,
        # and dependents refreshed later in this job have already seen the change.
        stale = (set(base.stale_chapter_ids) - refreshed) | (
            _reachable(tasks, changed, downstream=True) - refreshed
        )
        document = self._derive_document(
            base, chapters, pack["evidences"].values(), pack["metrics"].values(),
            run_id=job.run_id,
            model_id=self.model_id, parent_version_id=base.version_id,
            stale_chapter_ids=_stale_ids(base.outline, stale), now=now,
        )
        # STALE_CHAPTER only withholds export; any other BLOCK fails the job.
        if any(
            issue.severity == "BLOCK" and issue.code != "STALE_CHAPTER"
            for issue in document.quality.issues
        ):
            self._fail_with_draft(job, document, now)
            return
        if not self._prepare_publication(job, document, now):
            return
        try:
            self.store.finalize_job(
                job.job_id, job.run_id,
                status=self._completion_status(job, document, failed),
                document=document, now=self.clock(),
            )
        except ServiceError as exc:
            if exc.error.code != "REPORT_VERSION_CONFLICT":
                raise
            # An edit landed while the rewrite ran: keep it and close this job.
            self.store.finalize_job(
                job.job_id, job.run_id, status="FAILED", error=exc.error,
                now=self.clock(),
            )

    # ------------------------------------------------------------------
    # Retry / cancel
    # ------------------------------------------------------------------
    def retry_job(self, job_id: str, idempotency_key: str) -> m.JobAccepted:
        source = self.store.get_job(job_id)
        if source is None:
            raise _resource_not_found("任务")
        if source.status != "FAILED":
            raise _error(
                "INVALID_JOB_STATE", "只能重试失败的任务。",
                current_status=source.status,
            )
        guard = IdempotencyRequest(
            operation="job_retry", target_id=job_id, key=idempotency_key,
            hash=request_hash({"job_id": job_id}),
        )
        now = self.clock()
        new_job_id = new_id()
        accepted = {
            "job_id": new_job_id, "report_id": source.report_id,
            "previous_job_id": job_id, "status_url": JOB_URL.format(new_job_id),
        }
        chapters: list[ChapterRecord] = []
        for record in source.chapters:
            state = record.status
            if state in ("FAILED", "RUNNING"):
                state = "PENDING"
            elif state == "SKIPPED":
                state = "WAITING_DEPENDENCY"
            chapters.append(ChapterRecord(
                chapter_id=record.chapter_id, status=state,
                attempt_id=record.attempt_id if state == "SUCCEEDED" else None,
                retries=record.retries if state == "SUCCEEDED" else 0,
                content=record.content, error=None,
            ))
        retry = JobRecord(
            job_id=new_job_id, report_id=source.report_id, run_id=source.run_id,
            previous_job_id=job_id, spec=source.spec, frozen=source.frozen,
            context=source.context, chapters=chapters,
            base_version_id=source.base_version_id, rewrite_scope=source.rewrite_scope,
            target_chapter_id=source.target_chapter_id,
        )
        response = self.store.begin_retry(guard, retry, accepted, now)
        return m.JobAccepted.model_validate(response)

    def cancel_job(self, job_id: str) -> m.JobDetail:
        job = self.store.get_job(job_id)
        if job is None:
            raise _resource_not_found("任务")
        if job.status == "CANCELLED":
            return self.job_detail(job)
        cancelled = self.store.cancel_job(job_id, self.clock())
        if cancelled is None:
            raise _error(
                "INVALID_JOB_STATE", "任务已结束，不能取消。",
                current_status=job.status,
            )
        self._mirror_job_status(cancelled.report_id, job_id, "CANCELLED", self.clock())
        return self.job_detail(cancelled)

    def _mirror_job_status(self, report_id: str, job_id: str, status: str,
                           now: datetime) -> None:
        """Keep the report's status mirror in step with its latest job."""
        report = self.store.get_report(report_id)
        if report is not None and report.latest_job_id == job_id:
            self.store.set_report_job(report_id, job_id, status, now)

    # ------------------------------------------------------------------
    # Exports
    # ------------------------------------------------------------------
    def create_export(
        self, report_id: str, version_id: str, format: str, idempotency_key: str
    ) -> m.ExportAccepted:
        document = self.store.get_version(report_id, version_id)
        if document is None:
            raise _resource_not_found("报告版本")
        if not document.exportable:
            raise _error(
                "REPORT_NOT_EXPORTABLE",
                "该版本暂不可正式导出：存在未完成章节、过期章节或 BLOCK 问题。",
                current_version_id=version_id,
            )
        guard = IdempotencyRequest(
            operation="export_create", target_id=version_id, key=idempotency_key,
            hash=request_hash({"format": format}), report_id=report_id,
        )
        now = self.clock()
        export_id = new_id()
        accepted = {"export_id": export_id, "status_url": EXPORT_URL.format(export_id)}
        record = ExportRecord(
            export_id=export_id, report_id=report_id, version_id=version_id, format=format,
        )
        response = self.store.begin_export(guard, record, accepted, now)
        return m.ExportAccepted.model_validate(response)

    def _execute_export(self, export: ExportRecord) -> None:
        document = self.store.get_version(export.report_id, export.version_id)
        if document is None:
            self.store.update_export(
                export.export_id, status="FAILED",
                error=m.ErrorInfo(
                    code="RESOURCE_NOT_FOUND", message="报告版本不存在。",
                    retryable=False, details={},
                ),
                now=self.clock(),
            )
            return
        try:
            artifact = self.export.render_report(document, export.format)
        except ServiceError as exc:
            self.store.update_export(
                export.export_id, status="FAILED", error=exc.error, now=self.clock(),
            )
            return
        self.store.update_export(
            export.export_id, status="READY", storage_key=artifact.storage_key,
            checksum=artifact.sha256, size_bytes=artifact.size_bytes, now=self.clock(),
        )

    def export_file(self, export_id: str) -> tuple[Path, str, str]:
        export = self.store.get_export(export_id)
        if export is None:
            raise _resource_not_found("导出任务")
        if export.status != "READY" or export.storage_key is None:
            raise _error(
                "EXPORT_NOT_READY", "导出尚未完成，不能下载。",
                current_status=export.status,
            )
        path = (self.runtime_root / export.storage_key).resolve()
        if not path.is_relative_to(self.runtime_root.resolve()) or not path.is_file():
            raise _error(
                "EXPORT_FAILED", "导出文件缺失，请更换幂等键重新导出。",
                retryable=False,
            )
        media = (
            "application/pdf" if export.format == "pdf"
            else "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        )
        filename = f"report-{export.version_id}.{export.format}"
        return path, media, filename

    # ------------------------------------------------------------------
    # Read models used by the HTTP layer
    # ------------------------------------------------------------------
    def job_detail(self, job: JobRecord) -> m.JobDetail:
        return m.JobDetail(
            job_id=job.job_id, report_id=job.report_id, run_id=job.run_id,
            status=job.status, stage=job.stage,
            chapters=[
                m.ChapterRun(
                    chapter_id=chapter.chapter_id, status=chapter.status,
                    attempt_id=chapter.attempt_id, retries=chapter.retries,
                    error=chapter.error,
                )
                for chapter in job.chapters
            ],
            result_version_id=job.result_version_id,
            updated_at=job.updated_at or self.clock(),
            estimated_cost_cny=str(job.estimated_cost_cny),
            error=job.error,
        )

    def preview(self, job_id: str, chapter_id: str) -> m.Preview:
        job = self.store.get_job(job_id)
        if job is None:
            raise _resource_not_found("任务")
        for chapter in job.chapters:
            if chapter.chapter_id == chapter_id:
                return m.Preview(status=chapter.status, content=chapter.content)
        raise _resource_not_found("章节")

    def report_summary(self, report: ReportRecord) -> m.ReportSummary:
        return m.ReportSummary(
            report_id=report.report_id, title=report.title,
            report_type=report.report_type,
            current_version_id=report.current_version_id,
            latest_job_id=report.latest_job_id or report.report_id,
            status=report.job_status,
        )
