"""Render an immutable report snapshot to a basic DOCX document."""
from io import BytesIO
from pathlib import Path
import re
from PIL import Image
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Cm, Pt, RGBColor

from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from ..contracts import models as m
from ..contracts.validation import check_snapshot
from ..contracts.services import ServiceError
from .layout import field, load_layout
from .assets import AssetResolver, resolve_chart
from .citations import Citations, require_chart_sources

REPORT_NAMES = {
    "industry_analysis": "产业分析报告",
    "enterprise_comparison": "企业对标报告",
    "industry_prosperity": "产业景气报告",
    "investment_attraction": "招商报告",
    "overseas_assessment": "出海研判报告",
}

_NUMERIC_CELL = re.compile(
    r"[-—–]|[+−-]?\s*(?:[¥￥$€£]|人民币|USD|CNY)?\s*[+−-]?\d[\d,]*(?:\.\d+)?"
    r"\s*(?:[%％]|个百分点|[a-zA-Z]+|[万亿千百]?(?:美元|欧元|人民币|元|辆|台|吨|件|人|家|套|个|股))?"
)


def _tighten_cell(cell):
    margins = OxmlElement("w:tcMar")
    for edge in ("left", "right"):
        margin = OxmlElement("w:" + edge)
        margin.set(qn("w:w"), "55")
        margin.set(qn("w:type"), "dxa")
        margins.append(margin)
    cell._tc.get_or_add_tcPr().append(margins)


def _display_width(text: str) -> float:
    return sum(1.0 if ord(ch) < 128 else 1.9 for ch in text.strip())


def _compute_column_widths(columns: list[str], rows: list[list[m.Fact]], total_twips: int) -> list[int]:
    count = len(columns)
    if count == 0:
        return []
    weights: list[float] = []
    for index, title in enumerate(columns):
        header_w = _display_width(title)
        if rows:
            cell_ws = [_display_width(row[index].text) for row in rows]
            body_avg = sum(cell_ws) / len(cell_ws)
            body_ref = min(max(cell_ws), body_avg * 1.4)
            # Let verbose headers wrap to 2 lines instead of starving long-text columns.
            header_ref = min(header_w, max(body_ref * 1.45, 13.0))
            raw = max(8.0, header_ref, body_ref)
        else:
            raw = max(8.0, header_w)
        weights.append(raw ** 0.72)
    min_col = min(total_twips // count, int(1.65 * 567))
    remaining = max(0, total_twips - min_col * count)
    weight_sum = sum(weights) or 1.0
    widths = [min_col + int(remaining * (w / weight_sum)) for w in weights]
    widths[-1] += total_twips - sum(widths)
    return widths


def _set_cell_width_dxa(cell, width_twips: int) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    for existing in tc_pr.findall(qn("w:tcW")):
        tc_pr.remove(existing)
    tc_w = OxmlElement("w:tcW")
    tc_w.set(qn("w:w"), str(width_twips))
    tc_w.set(qn("w:type"), "dxa")
    tc_pr.append(tc_w)


def _error(code, message):
    return ServiceError(m.ErrorInfo(code=code, message=message, retryable=False, details={}))

def _append_citation(paragraph, markers):
    if markers:
        run = paragraph.add_run(markers)
        run.font.superscript = True
        run.font.color.rgb = RGBColor.from_string("42657F")


def _style_summary(paragraph):
    properties = paragraph._p.get_or_add_pPr()
    borders = OxmlElement("w:pBdr")
    left = OxmlElement("w:left")
    for name, value in (("val", "single"), ("sz", "24"), ("space", "8"), ("color", "1F4E79")):
        left.set(qn(f"w:{name}"), value)
    borders.append(left)
    properties.append(borders)
    shading = OxmlElement("w:shd")
    shading.set(qn("w:val"), "clear")
    shading.set(qn("w:fill"), "F4F8FB")
    properties.append(shading)
    fmt = paragraph.paragraph_format
    fmt.first_line_indent = Pt(0)
    fmt.left_indent = fmt.right_indent = Cm(0.65)
    fmt.space_before = fmt.space_after = Pt(9)

def render_docx(snapshot: m.ReportDocument, *, asset_resolver: AssetResolver | None = None, layout_root: Path | None = None) -> bytes:
    try:
        snapshot = m.ReportDocument.model_validate(snapshot.model_dump(by_alias=True))
        if snapshot.exportable:
            referenced = {block.chart_id for chapter in snapshot.chapters for block in chapter.blocks
                          if isinstance(block, m.ChartRef)}
            for chart in snapshot.charts:
                if chart.chart_id in referenced:
                    require_chart_sources(snapshot, chart)
        check_snapshot(snapshot)
    except (ValueError, AttributeError) as exc:
        raise _error("INVALID_SNAPSHOT", str(exc)) from exc
    if not snapshot.exportable:
        raise _error("REPORT_NOT_EXPORTABLE", "Snapshot cannot be exported")
    try:
        citations = Citations(snapshot)
    except (ValueError, KeyError) as exc:
        raise _error("EXPORT_FAILED", str(exc)) from exc
    charts = {chart.chart_id: chart for chart in snapshot.charts}
    assets = {}
    for chapter in snapshot.chapters:
        for block in chapter.blocks:
            if isinstance(block, m.ChartRef):
                chart = charts[block.chart_id]
                if chart.chapter_id != chapter.chapter_id or chart.block_id != block.block_id:
                    raise ServiceError(m.ErrorInfo(code="EXPORT_FAILED", message="Chart block mismatch",
                        retryable=False, details={"chart_id":chart.chart_id,"asset_id":chart.asset_id}))
                assets[chart.chart_id] = resolve_chart(snapshot, chart, asset_resolver)
    try:
        document = load_layout(snapshot.layout_version, root=layout_root)
    except ValueError as exc:
        raise _error("UNKNOWN_LAYOUT", str(exc)) from exc
    spec = snapshot.spec
    report_name = REPORT_NAMES[spec.report_type]
    subject = f"{spec.region}{spec.industry}"
    if report_name.startswith("产业") and subject.endswith("产业"):
        subject = subject[:-2]
    document.add_paragraph(subject + "\n" + report_name, "Report Cover Title")
    document.add_paragraph(f"{spec.period.from_} – {spec.period.to} 年", "Report Cover Period")
    if isinstance(spec, m.Comparison):
        document.add_paragraph("对标企业  " + "、".join(spec.companies), "Report Cover Details")
    document.add_paragraph(f"报告版本  {snapshot.version_id}", "Report Cover Details")
    document.add_paragraph(f"编制日期  {snapshot.created_at.date().isoformat()}", "Report Cover Details")
    document.add_page_break()
    document.add_paragraph("目录", "Report Contents")
    chapters = {chapter.chapter_id: chapter for chapter in snapshot.chapters}
    ordered = [chapters[task.chapter_id] for task in sorted(snapshot.outline.chapters, key=lambda task: task.order)
               if task.chapter_id in chapters]
    contents = document.add_paragraph()
    contents.paragraph_format.first_line_indent = Pt(0)
    # A simple field contains its cached result and can be replaced by Word on update.
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    toc = OxmlElement("w:fldSimple")
    toc.set(qn("w:instr"), ' TOC \\o "1-2" \\h \\z \\u ')
    for index, chapter in enumerate(ordered):
        run = OxmlElement("w:r")
        if index:
            run.append(OxmlElement("w:br"))
        text = OxmlElement("w:t")
        text.text = chapter.title
        run.append(text)
        toc.append(run)
    contents._p.append(toc)
    document.add_page_break()
    figure_number = 0
    for task in sorted(snapshot.outline.chapters, key=lambda item: item.order):
        chapter = chapters.get(task.chapter_id)
        if chapter is None:
            continue
        document.add_heading(chapter.title, level=1)
        for block in chapter.blocks:
            if isinstance(block, m.Paragraph):
                paragraph = document.add_paragraph(block.text)
                if chapter.chapter_id == "summary" or chapter.title == "摘要":
                    _style_summary(paragraph)
                _append_citation(paragraph, citations.markers(block.evidence_ids,block.metric_ids))
            elif isinstance(block, m.ChartRef):
                chart = charts[block.chart_id]
                asset = assets[block.chart_id]
                picture = document.add_paragraph()
                picture.alignment = WD_ALIGN_PARAGRAPH.CENTER
                picture.paragraph_format.first_line_indent = Cm(0)
                picture.paragraph_format.keep_with_next = True
                section = document.sections[-1]
                # Crop only marked previews. Preserve unmarked assets and the frozen PNG bytes.
                with Image.open(BytesIO(asset.content)) as image:
                    heading = image.info.get("report-caption-height", "")
                crop = int(heading) if re.fullmatch(r"[0-9]{1,3}", heading) else 0
                if crop > asset.height // 3:
                    crop = 0
                height = asset.height - crop
                width = min(section.page_width-section.left_margin-section.right_margin,
                            Cm(13) * asset.width / height)
                shape = picture.add_run().add_picture(
                    BytesIO(asset.content), width=int(width), height=int(width * height / asset.width),
                )
                if crop:
                    rect = OxmlElement("a:srcRect")
                    rect.set("t", str(round(100000 * crop / asset.height)))
                    shape._inline.graphic.graphicData.pic.blipFill.insert(1, rect)
                figure_number += 1
                caption = document.add_paragraph(f"图 {figure_number}  {chart.title}（单位：{chart.unit}）", "Report Table Header")
                caption.alignment = WD_ALIGN_PARAGRAPH.CENTER
                caption.paragraph_format.keep_with_next = True
                source = document.add_paragraph("来源：" + citations.markers(metric_ids=chart.source_metric_ids), "Report Table Text")
                source.alignment = WD_ALIGN_PARAGRAPH.CENTER
            elif isinstance(block, m.Table):
                table = document.add_table(rows=1, cols=len(block.columns))
                table.style = "Table Grid"
                table.autofit = False
                section = document.sections[-1]
                content_width = section.page_width - section.left_margin - section.right_margin
                total_twips = int(round(content_width / 635))
                col_twips = _compute_column_widths(block.columns, block.rows, total_twips)
                tbl_pr = table._tbl.tblPr
                for tag in ("w:tblW", "w:tblLayout"):
                    for existing in tbl_pr.findall(qn(tag)):
                        tbl_pr.remove(existing)
                tbl_w = OxmlElement("w:tblW")
                tbl_w.set(qn("w:w"), str(total_twips))
                tbl_w.set(qn("w:type"), "dxa")
                tbl_pr.append(tbl_w)
                tbl_layout = OxmlElement("w:tblLayout")
                tbl_layout.set(qn("w:type"), "fixed")
                tbl_pr.append(tbl_layout)
                tbl_grid = table._tbl.tblGrid
                if tbl_grid is not None:
                    for existing in list(tbl_grid):
                        tbl_grid.remove(existing)
                    for width_twips in col_twips:
                        grid_col = OxmlElement("w:gridCol")
                        grid_col.set(qn("w:w"), str(width_twips))
                        tbl_grid.append(grid_col)
                for column, width_twips in zip(table.columns, col_twips, strict=True):
                    column.width = Pt(width_twips / 20)
                borders = OxmlElement("w:tblBorders")
                for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
                    border = OxmlElement("w:" + edge)
                    border.set(qn("w:val"), "single" if edge in ("top","bottom","insideH") else "nil")
                    border.set(qn("w:sz"), "4")
                    border.set(qn("w:color"), "D4DEE5")
                    borders.append(border)
                tbl_pr.append(borders)
                wide_table = len(block.columns) >= 6
                margins = OxmlElement("w:tblCellMar")
                for edge in ("top", "bottom", "left", "right"):
                    margin = OxmlElement("w:" + edge)
                    if edge in ("top", "bottom"):
                        margin.set(qn("w:w"), "80" if wide_table else "90")
                    else:
                        margin.set(qn("w:w"), "75" if wide_table else "120")
                    margin.set(qn("w:type"), "dxa")
                    margins.append(margin)
                tbl_pr.append(margins)
                for cell, title in zip(table.rows[0].cells, block.columns, strict=True):
                    cell.text = title
                header_tr_pr = table.rows[0]._tr.get_or_add_trPr()
                marker = OxmlElement("w:tblHeader")
                marker.set(qn("w:val"), "true")
                header_tr_pr.append(marker)
                for row in block.rows:
                    for cell, fact in zip(table.add_row().cells, row, strict=True):
                        cell.text = fact.text
                        _append_citation(cell.paragraphs[0], citations.markers(fact.evidence_ids,fact.metric_ids))
                for row_index, row in enumerate(table.rows):
                    tr_pr = row._tr.get_or_add_trPr()
                    texts = block.columns if row_index == 0 else [fact.text for fact in block.rows[row_index - 1]]
                    if not any(len(text) > 260 for text in texts):
                        tr_pr.append(OxmlElement("w:cantSplit"))
                    for index, cell in enumerate(row.cells):
                        _set_cell_width_dxa(cell, col_twips[index])
                        paragraph = cell.paragraphs[0]
                        paragraph.style = "Report Table Header" if row_index == 0 else "Report Table Text"
                        if row_index == 0:
                            paragraph.paragraph_format.keep_with_next = True
                        if wide_table:
                            for run in paragraph.runs:
                                if not run.font.superscript:
                                    run.font.size = Pt(8.5)
                        if row_index == 0:
                            if _display_width(texts[index]) <= 24:
                                paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
                        elif _NUMERIC_CELL.fullmatch(texts[index].strip()):
                            paragraph.alignment = WD_ALIGN_PARAGRAPH.RIGHT
                            _tighten_cell(cell)
                        else:
                            cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.TOP
                        if row_index == 0 or row_index % 2 == 0:
                            shading = OxmlElement("w:shd")
                            shading.set(qn("w:fill"), "E4EDF3" if row_index == 0 else "F5F8FA")
                            cell._tc.get_or_add_tcPr().append(shading)
    warnings = [issue for issue in snapshot.quality.issues if issue.severity == "WARN"]
    if warnings:
        document.add_heading("数据与证据说明", level=1)
        for issue in warnings:
            location = issue.location
            chapter_title = chapters[location.chapter_id].title if location.chapter_id in chapters else location.chapter_id
            block_label = None
            if location.chapter_id in chapters and location.block_id:
                for index, block in enumerate(chapters[location.chapter_id].blocks, 1):
                    if block.block_id == location.block_id:
                        if isinstance(block, m.ChartRef):
                            block_label = f"图表（{charts[block.chart_id].title}）"
                        elif isinstance(block, m.Table):
                            block_label = f"表格（第 {index} 个内容块）"
                        else:
                            block_label = f"正文（第 {index} 个内容块）"
                        break
            place = " · ".join(part for part in (chapter_title,block_label) if part) or "全文"
            document.add_paragraph(f"{place}：{issue.description}")
    if citations.numbers:
        document.add_heading("参考来源", level=1)
        for entry in citations.entries():
            paragraph = document.add_paragraph(entry, "Report Table Text")
            paragraph.paragraph_format.space_after = Pt(8)
    content = BytesIO()
    document.save(content)
    return content.getvalue()
