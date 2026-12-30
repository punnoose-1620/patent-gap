"""
Report builders — public entry points that assemble processors + components
into PDF bytes.
"""

from __future__ import annotations

from datetime import datetime
from io import BytesIO
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

try:
    from PyPDF2 import PdfMerger, PdfReader, PdfWriter
except Exception:  # pragma: no cover
    PdfMerger = None
    PdfReader = None
    PdfWriter = None

from reports import styles as S
from reports.components import (
    Marker,
    ReportState,
    SetHeaderTitle,
    attorney_notes_section,
    available_content_width,
    build_pdf,
    case_report_label,
    claim_chart_section,
    claim_matrix_section,
    claims_section,
    cover_page_portfolio_report,
    cover_page_whats_new,
    documents_section,
    hit_info_section,
    index_section,
    overview_statistics_section,
    patent_info_section,
)
from reports.data_processors import (
    IndexEntry,
    InfringementHit,
    build_claim_chart,
    build_matrix,
    case_report_bundle,
    case_report_identity,
    case_report_relevance,
    collect_infringement_document_pdfs,
    extract_claims,
    extract_hit,
    extract_patent_id,
    extract_patent_info,
    filter_hits_by_kind,
    find_infringement_entry,
    format_generated_date,
    format_header_date,
    header_title_hit_kind,
    header_title_patent_vs,
    load_case_bundle,
    load_patent_report_cases,
    load_patent_report_notes,
    mixed_kind_label,
    plan_whats_new_chapters,
    resolve_patent_report_cases,
    build_overview_stats,
)
from reportlab.platypus import NextPageTemplate, PageBreak, Paragraph, Spacer


# ---------------------------------------------------------------------------
# Document appendix helpers (collect once — never twice on two-pass TOC builds)
# ---------------------------------------------------------------------------

def _collect_appendices_for_hits(
    hits: Sequence[InfringementHit],
    *,
    include_html_listings: bool = True,
) -> Tuple[List[bytes], Dict[str, List[str]]]:
    """
    Load PDF / Chromium listing pages for each hit once.

    Returns ``(pdf_parts_in_hit_order, notes_by_entry_id)``.
    """
    parts: List[bytes] = []
    notes_by_id: Dict[str, List[str]] = {}
    for hit in hits:
        hit_parts, hit_notes = collect_infringement_document_pdfs(
            hit,
            include_html_listings=include_html_listings,
        )
        parts.extend(hit_parts)
        notes_by_id[hit.entry_id] = hit_notes
    return parts, notes_by_id


# ---------------------------------------------------------------------------
# Internal story helpers
# ---------------------------------------------------------------------------

def _story_patent_block(patent, styles, state: ReportState, marker: str) -> List:
    story: List = [Marker(marker, state)]
    story.extend(patent_info_section(patent, styles))
    return story


def _story_ref_claims(patent, case, styles) -> List:
    claims = extract_claims(case)
    # attach notes from patent.claim_notes
    return claims_section(
        claims,
        styles,
        title='Reference Patent Claims',
        claim_notes=patent.claim_notes,
    )


def _story_single_hit_body(
    case,
    entry: dict,
    notes_map: dict,
    styles,
    state: ReportState,
    *,
    hit_marker: str,
    chart_marker: str,
    include_matrix: bool = True,
    appendix_notes: Optional[Sequence[str]] = None,
) -> Tuple[List, InfringementHit]:
    hit = extract_hit(entry, notes_map=notes_map)
    story: List = [Marker(hit_marker, state)]
    story.extend(hit_info_section(hit, styles))
    story.extend(claims_section(
        hit.claims,
        styles,
        title=('Infringing Product Claims' if hit.kind == 'product' else 'Infringing Patent Claims'),
        claim_notes=hit.claim_notes,
    ))

    if include_matrix:
        matrix = build_matrix(
            case,
            [entry],
            notes_map,
            single_hit_notes_column=True,
        )
        # Claim Matrix always landscape; title + table start together on a new page.
        story.append(NextPageTemplate('landscape'))
        story.append(PageBreak())
        width = available_content_width(S.PAGE_LANDSCAPE)
        story.extend(claim_matrix_section(matrix, styles, available_width=width))
        # When notes are in-column we skip the under-matrix attorney block for single-hit;
        # otherwise (no notes column) still emit under-matrix notes if any.
        if not matrix.include_notes_column and matrix.attorney_notes:
            story.extend(attorney_notes_section(matrix.attorney_notes, styles))
        story.append(NextPageTemplate('portrait'))
        story.append(PageBreak())

    width = available_content_width(S.PAGE_PORTRAIT)
    story.append(Marker(chart_marker, state))
    chart = build_claim_chart(case, entry, notes_map)
    story.extend(claim_chart_section(chart, styles, available_width=width))
    story.extend(documents_section(hit, styles, appendix_notes=appendix_notes))
    return story, hit


def _story_full_matrix(
    case,
    entries: Sequence[dict],
    notes_map: dict,
    styles,
    state: ReportState,
    *,
    matrix_marker: str,
) -> List:
    matrix = build_matrix(case, entries, notes_map, single_hit_notes_column=False)
    story: List = []
    notes_flowables = attorney_notes_section(matrix.attorney_notes, styles)

    # Full claim matrix always landscape; starts on its own page with title.
    story.append(NextPageTemplate('landscape'))
    story.append(PageBreak())
    story.append(Marker(matrix_marker, state))
    width = available_content_width(S.PAGE_LANDSCAPE)
    story.extend(claim_matrix_section(matrix, styles, available_width=width))
    # Switch back to portrait for following content. Only force a page break
    # when there are attorney notes to show — otherwise the next chapter's
    # PageBreak would leave a blank portrait page after the matrix.
    story.append(NextPageTemplate('portrait'))
    if notes_flowables:
        story.append(PageBreak())
        story.extend(notes_flowables)
    return story


def _story_multi_hit_report(
    case,
    patent,
    entries: Sequence[dict],
    notes_map: dict,
    state: ReportState,
    *,
    index_entries: List[IndexEntry],
    marker_prefix: str = '',
    header_title: Optional[str] = None,
    patent_info_in_content: bool = True,
    appendix_notes_by_id: Optional[Dict[str, List[str]]] = None,
) -> List:
    """
    Multi-hit body.

    When ``patent_info_in_content`` is False (Products/Patents report), the
    reference patent block is omitted here — callers put it on an unnumbered
    cover, then Index, then this story starting at reference claims.
    """
    styles = state.styles
    appendix_notes_by_id = appendix_notes_by_id or {}
    story: List = []
    if header_title:
        story.append(SetHeaderTitle(state, header_title))

    claims_marker = f'{marker_prefix}claims'
    if patent_info_in_content:
        ref_marker = f'{marker_prefix}ref'
        index_entries.append(IndexEntry(
            entry_id=patent.patent_id,
            title=patent.title,
            level=0,
            marker=ref_marker,
        ))
        story.extend(_story_patent_block(patent, styles, state, ref_marker))
        story.append(Marker(claims_marker, state))
        story.extend(_story_ref_claims(patent, case, styles))
    else:
        # Cover already showed patent info; index points patent id/title at claims.
        index_entries.append(IndexEntry(
            entry_id=patent.patent_id,
            title=patent.title,
            level=0,
            marker=claims_marker,
        ))
        story.append(Marker(claims_marker, state))
        story.extend(_story_ref_claims(patent, case, styles))

    matrix_marker = f'{marker_prefix}matrix'
    index_entries.append(IndexEntry(
        entry_id='',  # no patent id on the Full Claim Matrix index row
        title='Full Claim Matrix',
        level=0,
        marker=matrix_marker,
    ))
    story.extend(_story_full_matrix(
        case, entries, notes_map, styles, state, matrix_marker=matrix_marker,
    ))

    for i, entry in enumerate(entries):
        hit = extract_hit(entry, notes_map=notes_map)
        hit_marker = f'{marker_prefix}hit:{hit.entry_id}:{i}'
        chart_marker = f'{marker_prefix}chart:{hit.entry_id}:{i}'
        index_entries.append(IndexEntry(
            entry_id=hit.entry_id,
            title=hit.title,
            level=0,
            marker=hit_marker,
        ))
        index_entries.append(IndexEntry(
            entry_id='',
            title='Claim Chart',
            level=1,
            marker=chart_marker,
        ))
        story.append(PageBreak())
        body, _ = _story_single_hit_body(
            case, entry, notes_map, styles, state,
            hit_marker=hit_marker,
            chart_marker=chart_marker,
            include_matrix=False,  # full matrix already above
            appendix_notes=appendix_notes_by_id.get(hit.entry_id),
        )
        story.extend(body)

    return story


def _story_single_hit_report(
    case,
    patent,
    entry: dict,
    notes_map: dict,
    state: ReportState,
    *,
    index_entries: Optional[List[IndexEntry]] = None,
    marker_prefix: str = '',
    include_in_index: bool = False,
    header_title: Optional[str] = None,
    appendix_notes_by_id: Optional[Dict[str, List[str]]] = None,
    patent_info_in_content: bool = True,
) -> List:
    """
    Single-hit body.

    When ``patent_info_in_content`` is False, the reference patent block is
    omitted — callers put it on an unnumbered cover, then this story starts
    at reference claims.
    """
    styles = state.styles
    appendix_notes_by_id = appendix_notes_by_id or {}
    story: List = []
    if header_title:
        story.append(SetHeaderTitle(state, header_title))
    ref_marker = f'{marker_prefix}ref'
    claims_marker = f'{marker_prefix}claims'
    if patent_info_in_content:
        if include_in_index and index_entries is not None:
            index_entries.append(IndexEntry(
                entry_id=patent.patent_id,
                title=patent.title,
                level=0,
                marker=ref_marker,
            ))
        story.extend(_story_patent_block(patent, styles, state, ref_marker))
        story.extend(_story_ref_claims(patent, case, styles))
    else:
        if include_in_index and index_entries is not None:
            index_entries.append(IndexEntry(
                entry_id=patent.patent_id,
                title=patent.title,
                level=0,
                marker=claims_marker,
            ))
        story.append(Marker(claims_marker, state))
        story.extend(_story_ref_claims(patent, case, styles))

    hit = extract_hit(entry, notes_map=notes_map)
    hit_marker = f'{marker_prefix}hit:{hit.entry_id}'
    chart_marker = f'{marker_prefix}chart:{hit.entry_id}'
    if include_in_index and index_entries is not None:
        index_entries.append(IndexEntry(
            entry_id=hit.entry_id,
            title=hit.title,
            level=0,
            marker=hit_marker,
        ))
        index_entries.append(IndexEntry(
            entry_id='',
            title='Claim Chart',
            level=1,
            marker=chart_marker,
        ))

    story.append(PageBreak())
    body, _ = _story_single_hit_body(
        case, entry, notes_map, styles, state,
        hit_marker=hit_marker,
        chart_marker=chart_marker,
        include_matrix=True,
        appendix_notes=appendix_notes_by_id.get(hit.entry_id),
    )
    story.extend(body)
    return story


def _pdf_page_count(pdf_bytes: bytes) -> int:
    if not pdf_bytes or PdfReader is None:
        return 0
    return len(PdfReader(BytesIO(pdf_bytes)).pages)


def _page_content_stream_len(page) -> int:
    """Byte length of a page's content stream(s) — cheap blank-page signal."""
    try:
        contents = page.get('/Contents')
        if contents is None:
            return 0
        if hasattr(contents, 'get_object'):
            contents = contents.get_object()
        if isinstance(contents, list):
            total = 0
            for c in contents:
                obj = c.get_object() if hasattr(c, 'get_object') else c
                data = obj.get_data() if hasattr(obj, 'get_data') else b''
                total += len(data or b'')
            return total
        data = contents.get_data() if hasattr(contents, 'get_data') else b''
        return len(data or b'')
    except Exception:
        return -1


def _page_looks_blank(page) -> bool:
    """
    True when a page has header/footer chrome only (no real body content).
    Uses content-stream size + image count (avoids slow/hanging extract_text).
    """
    stream_len = _page_content_stream_len(page)
    img_count = 0
    try:
        resources = page.get('/Resources')
        if resources is not None:
            resources = resources.get_object() if hasattr(resources, 'get_object') else resources
            xobj = resources.get('/XObject') if resources else None
            if xobj is not None:
                xobj = xobj.get_object() if hasattr(xobj, 'get_object') else xobj
                for _k, v in (xobj or {}).items():
                    obj = v.get_object() if hasattr(v, 'get_object') else v
                    if str(obj.get('/Subtype', '')) == '/Image':
                        img_count += 1
    except Exception:
        pass

    # Real body pages have meaningful drawing ops and/or multiple images.
    # Chrome-only pages: tiny header/footer operators + at most the footer logo.
    # Keep threshold low — a single paragraph page can be well under 2KB.
    if stream_len < 0:
        return False  # unknown — keep the page
    if img_count > 1:
        return False
    return stream_len < 600 and img_count <= 1


def _strip_blank_pages(pdf_bytes: bytes) -> bytes:
    """Remove pages that have no real body content (post-build safety net)."""
    if not pdf_bytes or PdfReader is None or PdfWriter is None:
        return pdf_bytes
    try:
        reader = PdfReader(BytesIO(pdf_bytes))
    except Exception:
        return pdf_bytes
    if len(reader.pages) <= 1:
        return pdf_bytes

    writer = PdfWriter()
    kept = 0
    for page in reader.pages:
        if _page_looks_blank(page):
            continue
        writer.add_page(page)
        kept += 1
    if kept == 0 or kept == len(reader.pages):
        return pdf_bytes
    out = BytesIO()
    writer.write(out)
    return out.getvalue()


def _merge_pdfs(parts: Sequence[bytes], *, strip_blank: bool = True) -> bytes:
    if PdfMerger is None:
        # Fallback: return last non-empty part
        for p in reversed(parts):
            if p:
                return _strip_blank_pages(p)
        return b''
    merger = PdfMerger()
    for part in parts:
        if not part:
            continue
        merger.append(BytesIO(part))
    out = BytesIO()
    merger.write(out)
    merger.close()
    combined = out.getvalue()
    return _strip_blank_pages(combined) if strip_blank else combined


def _build_index_pdf(
    entries: Sequence[IndexEntry],
    page_map: Dict[str, int],
    state: ReportState,
    *,
    page_shift: int = 0,
) -> bytes:
    """
    Build index pages. ``page_shift`` is added to recorded content page numbers
    so index labels match the final merged pagination (index pages themselves
    occupy pages 1..N; content starts at N+1).
    """
    shifted = {k: v + page_shift for k, v in page_map.items()}
    index_state = ReportState()
    index_state.header_title = state.header_title
    index_state.header_date = state.header_date
    index_state.show_header = True
    index_state.show_page_number = True
    index_state.page_offset = 0
    story = index_section(
        entries,
        shifted,
        index_state.styles,
        available_width=available_content_width(S.PAGE_PORTRAIT),
    )
    return build_pdf(story, index_state, first_template='portrait')


def _build_patent_info_cover_pdf(
    patent,
    header_title: str,
    header_date: str,
    *,
    report_title: Optional[str] = None,
) -> bytes:
    """Unnumbered cover with reference patent information + cover logo."""
    state = ReportState()
    state.header_title = header_title
    state.header_date = header_date
    state.show_header = False
    state.show_page_number = False
    story = list(patent_info_section(
        patent,
        state.styles,
        report_title=report_title,
        include_cover_logo=True,
    ))
    return build_pdf(story, state, first_template='cover')


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def build_patent_vs_infringement_report(
    case_id: str,
    infringement_id: str,
    *,
    user_id: Optional[str] = None,
) -> bytes:
    """
    Report type 1 — Patent vs Infringement Report.

    Header: ``<patent id> vs <infringement id> Infringement Report``
    """
    del user_id  # reserved for future ACL checks at the API layer
    case, patent, notes_map = load_case_bundle(case_id)
    entry = find_infringement_entry(case, infringement_id)
    if entry is None:
        raise ValueError(f'Infringement not found on case {case_id}: {infringement_id}')

    hit = extract_hit(entry, notes_map=notes_map)
    appendix_parts, appendix_notes_by_id = _collect_appendices_for_hits([hit])

    state = ReportState()
    state.header_title = header_title_patent_vs(patent.patent_id, hit.entry_id)
    state.header_date = format_header_date()
    state.show_header = True
    state.show_page_number = True
    state.page_offset = 0

    # Cover (unnumbered): report title + reference patent information + logo
    cover_pdf = _build_patent_info_cover_pdf(
        patent,
        state.header_title,
        state.header_date,
        report_title='Individual Analysis Report',
    )

    story = _story_single_hit_report(
        case, patent, entry, notes_map, state,
        appendix_notes_by_id=appendix_notes_by_id,
        patent_info_in_content=False,
    )
    body_pdf = build_pdf(story, state)
    parts = [cover_pdf, body_pdf, *appendix_parts]
    return _merge_pdfs(parts)


def build_products_patents_infringements_report(
    case_id: str,
    hit_kind: str = 'products',
    *,
    infringement_ids: Optional[Sequence[str]] = None,
    user_id: Optional[str] = None,
) -> bytes:
    """
    Report type 2 — Products / Patents Infringements Report.

    ``hit_kind``: ``products`` | ``patents`` | ``mixed`` (products+patents together).

    Optional ``infringement_ids`` restricts the hit set (used by What's New
    multi-hit chapters). When omitted, all hits of ``hit_kind`` on the case
    are included.

    Header examples:
      ``<patent id> Products Infringements Report``
      ``<patent id> Patents Infringements Report``
      ``<patent id> Product And Patent Infringement Report``
    """
    del user_id
    case, patent, notes_map = load_case_bundle(case_id)
    all_entries = [e for e in (case.get('infringements') or []) if isinstance(e, dict)]

    if infringement_ids:
        wanted = {str(x).strip() for x in infringement_ids}
        entries = []
        for e in all_entries:
            hit = extract_hit(e, notes_map=notes_map)
            if hit.entry_id in wanted:
                entries.append(e)
    else:
        entries = filter_hits_by_kind(all_entries, hit_kind)

    if not entries:
        raise ValueError(
            f'No infringements of kind={hit_kind!r} on case {case_id}'
            + (f' matching ids={list(infringement_ids)}' if infringement_ids else '')
        )

    hits = [extract_hit(e, notes_map=notes_map) for e in entries]
    kind_for_header = hit_kind if hit_kind in ('products', 'patents', 'product', 'patent') else mixed_kind_label(hits)
    if hit_kind in ('mixed', 'all'):
        kind_for_header = 'mixed'

    # Collect document/listing PDFs once (shared across both TOC passes)
    appendix_parts, appendix_notes_by_id = _collect_appendices_for_hits(hits)

    state = ReportState()
    state.header_title = header_title_hit_kind(patent.patent_id, kind_for_header)
    state.header_date = format_header_date()

    kind_key = str(hit_kind or '').strip().lower()
    if kind_key in ('patent', 'patents'):
        cover_report_title = 'Patent Analysis Report'
    elif kind_key in ('product', 'products'):
        cover_report_title = 'Product Analysis Report'
    else:
        cover_report_title = 'Product Analysis Report'

    # Cover (unnumbered): report title + reference patent information + logo
    cover_pdf = _build_patent_info_cover_pdf(
        patent,
        state.header_title,
        state.header_date,
        report_title=cover_report_title,
    )

    # Content starts at reference claims (patent info already on cover)
    index_entries: List[IndexEntry] = []
    content_story = _story_multi_hit_report(
        case, patent, entries, notes_map, state,
        index_entries=index_entries,
        header_title=state.header_title,
        patent_info_in_content=False,
        appendix_notes_by_id=appendix_notes_by_id,
    )

    # Pass 1 — content, collect page map
    build_pdf(content_story, state)
    page_map = dict(state.page_map)

    draft_index = _build_index_pdf(index_entries, page_map, state, page_shift=0)
    index_len = _pdf_page_count(draft_index) or 1

    # Pass 2 — content page numbers continue after the index
    state2 = ReportState()
    state2.header_title = state.header_title
    state2.header_date = state.header_date
    state2.page_offset = -index_len
    index_entries_2: List[IndexEntry] = []
    content_story_2 = _story_multi_hit_report(
        case, patent, entries, notes_map, state2,
        index_entries=index_entries_2,
        header_title=state2.header_title,
        patent_info_in_content=False,
        appendix_notes_by_id=appendix_notes_by_id,
    )
    content_pdf_2 = build_pdf(content_story_2, state2)
    final_index = _build_index_pdf(index_entries_2, state2.page_map, state2, page_shift=0)

    # Cover (unnumbered) → Index (page 1…) → claims / matrix / hits → document pages
    return _merge_pdfs([cover_pdf, final_index, content_pdf_2, *appendix_parts])


def build_whats_new_report(
    user_id: str,
    folder_id: str = 'unsorted',
    *,
    since: Optional[datetime] = None,
) -> bytes:
    """
    Report type 3 — What's New in portfolio.

    Cover (unnumbered) → Index (page 1…) → chapters:
      - exactly 1 new hit → Patent vs Infringement chapter
      - >1 new hits → multi-hit chapter (mixed products+patents in one matrix)
      - 0 new → skipped

    ``since`` overrides the newness baseline (default:
    each case's ``last_infringement_analysis_date``).
    """
    if not user_id or not str(user_id).strip():
        raise ValueError('user_id is required')

    portfolio_name, chapters = plan_whats_new_chapters(
        str(user_id).strip(), folder_id, since=since,
    )
    if not chapters:
        from reportlab.platypus import Paragraph
        cover_pdf = _build_cover_pdf(portfolio_name)
        notice_state = ReportState()
        notice_state.header_title = f'What is new in {portfolio_name}'
        notice_state.header_date = format_header_date()
        notice_pdf = build_pdf(
            [Paragraph(
                'No new patent or product infringements found for this portfolio.',
                notice_state.styles['body_center'],
            )],
            notice_state,
        )
        return _merge_pdfs([cover_pdf, notice_pdf])

    # Collect all chapter document/listing PDFs once (shared across both TOC passes)
    all_hits: List[InfringementHit] = []
    for chapter in chapters:
        all_hits.extend(chapter.hits)
    appendix_parts, appendix_notes_by_id = _collect_appendices_for_hits(all_hits)

    # Assemble all chapter content into one story with index entries
    content_state = ReportState()
    content_state.header_title = f'What is new in {portfolio_name}'
    content_state.header_date = format_header_date()
    index_entries: List[IndexEntry] = []
    content_story: List = []

    for ci, chapter in enumerate(chapters):
        case, patent, notes_map = load_case_bundle(chapter.case_id)
        # Restrict to the planned new hits only
        wanted_ids = {h.entry_id for h in chapter.hits}
        entries = []
        for e in case.get('infringements') or []:
            if not isinstance(e, dict):
                continue
            if extract_hit(e, notes_map=notes_map).entry_id in wanted_ids:
                entries.append(e)

        prefix = f'ch{ci}:'
        if ci > 0:
            content_story.append(PageBreak())

        if chapter.mode == 'single' and entries:
            hit = extract_hit(entries[0], notes_map=notes_map)
            content_story.extend(_story_single_hit_report(
                case, patent, entries[0], notes_map, content_state,
                index_entries=index_entries,
                marker_prefix=prefix,
                include_in_index=True,
                header_title=header_title_patent_vs(patent.patent_id, hit.entry_id),
                appendix_notes_by_id=appendix_notes_by_id,
            ))
        else:
            hits = [extract_hit(e, notes_map=notes_map) for e in entries]
            content_story.extend(_story_multi_hit_report(
                case, patent, entries, notes_map, content_state,
                index_entries=index_entries,
                marker_prefix=prefix,
                header_title=header_title_hit_kind(patent.patent_id, mixed_kind_label(hits)),
                appendix_notes_by_id=appendix_notes_by_id,
            ))

    # Pass 1 content
    build_pdf(content_story, content_state)
    page_map = dict(content_state.page_map)

    draft_index = _build_index_pdf(index_entries, page_map, content_state, page_shift=0)
    index_len = _pdf_page_count(draft_index) or 1

    # Pass 2 content with page numbers continuing after index
    content_state2 = ReportState()
    content_state2.header_title = content_state.header_title
    content_state2.header_date = content_state.header_date
    content_state2.page_offset = -index_len
    index_entries2: List[IndexEntry] = []
    content_story2: List = []

    for ci, chapter in enumerate(chapters):
        case, patent, notes_map = load_case_bundle(chapter.case_id)
        wanted_ids = {h.entry_id for h in chapter.hits}
        entries = []
        for e in case.get('infringements') or []:
            if not isinstance(e, dict):
                continue
            if extract_hit(e, notes_map=notes_map).entry_id in wanted_ids:
                entries.append(e)
        prefix = f'ch{ci}:'
        if ci > 0:
            content_story2.append(PageBreak())
        if chapter.mode == 'single' and entries:
            hit = extract_hit(entries[0], notes_map=notes_map)
            content_story2.extend(_story_single_hit_report(
                case, patent, entries[0], notes_map, content_state2,
                index_entries=index_entries2,
                marker_prefix=prefix,
                include_in_index=True,
                header_title=header_title_patent_vs(patent.patent_id, hit.entry_id),
                appendix_notes_by_id=appendix_notes_by_id,
            ))
        else:
            hits = [extract_hit(e, notes_map=notes_map) for e in entries]
            content_story2.extend(_story_multi_hit_report(
                case, patent, entries, notes_map, content_state2,
                index_entries=index_entries2,
                marker_prefix=prefix,
                header_title=header_title_hit_kind(patent.patent_id, mixed_kind_label(hits)),
                appendix_notes_by_id=appendix_notes_by_id,
            ))

    content_pdf2 = build_pdf(content_story2, content_state2)
    final_index = _build_index_pdf(index_entries2, content_state2.page_map, content_state2, page_shift=0)
    cover_pdf = _build_cover_pdf(portfolio_name)

    return _merge_pdfs([cover_pdf, final_index, content_pdf2, *appendix_parts])


class PatentReportsNotFound(LookupError):
    """None of the supplied identifiers resolved to a reportable case."""


_PATENT_REPORT_CHUNK = 24


def patent_report_groups(candidates: Sequence[dict]) -> List[Dict[str, Any]]:
    """Keep same-patent cases adjacent, in the order the candidates arrive."""
    groups: Dict[tuple, List[dict]] = {}
    for candidate in candidates:
        patent_id, _ = case_report_identity(candidate)
        key = ('patent', patent_id) if patent_id else ('case', str(candidate['_id']))
        groups.setdefault(key, []).append(candidate)
    ordered: List[Dict[str, Any]] = []
    for (kind, patent_id), group in groups.items():
        ordered.append({
            'patent_id': patent_id if kind == 'patent' else '',
            'case_ids': [str(case['_id']) for case in group],
        })
    return ordered


def rank_patent_report_groups(groups: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Order patent groups by the strongest product finding, then patent finding."""
    case_ids = [case_id for group in groups for case_id in group.get('case_ids') or []]
    loaded = load_patent_report_cases(case_ids) if case_ids else {}

    def group_key(item: Tuple[int, Dict[str, Any]]) -> tuple:
        index, group = item
        scores = [
            case_report_relevance(loaded[case_id])
            for case_id in group.get('case_ids') or []
            if case_id in loaded
        ]
        tier, score = max(scores) if scores else (0, 0.0)
        return (-tier, -score, index)

    return [group for _, group in sorted(enumerate(groups), key=group_key)]


def build_patent_reports(
    case_ids: Sequence[str], patent_ids: Sequence[str],
) -> Tuple[bytes, str]:
    """Build a portfolio-style report from selected cases, returning PDF and title."""
    candidates = resolve_patent_report_cases(case_ids, patent_ids)
    if not candidates:
        raise PatentReportsNotFound('No cases matched the supplied IDs')
    return render_patent_report_groups(patent_report_groups(candidates))


def _build_overview_pdf(
    stats,
    note: str,
    header_title: str,
    header_date: str,
    *,
    page_offset: int,
) -> Tuple[bytes, Dict[str, int]]:
    state = ReportState()
    state.header_title = header_title
    state.header_date = header_date
    state.show_header = True
    state.show_page_number = True
    state.page_offset = page_offset
    story = overview_statistics_section(
        stats,
        state.styles,
        note=note,
        marker=Marker('overview', state),
        available_width=available_content_width(S.PAGE_PORTRAIT),
    )
    return build_pdf(story, state, first_template='portrait'), dict(state.page_map)


def render_patent_report_groups(
    groups: Sequence[Dict[str, Any]],
    *,
    title: Optional[str] = None,
    subtitle: str = 'Patent and product findings for the selected cases.',
    next_report_url: Optional[str] = None,
    next_report_label: Optional[str] = None,
    overview_groups: Optional[Sequence[Dict[str, Any]]] = None,
    overview_note: Optional[str] = None,
    include_overview: bool = True,
    slice_note: Optional[str] = None,
) -> Tuple[bytes, str]:
    """Render an already ordered set of patent groups into one PDF."""
    if PdfMerger is None or PdfReader is None:
        raise RuntimeError('Batch reports require PyPDF2')

    case_ids = [case_id for group in groups for case_id in group.get('case_ids') or []]
    loaded_cases = load_patent_report_cases(case_ids) if case_ids else {}
    chapters: List[Tuple[dict, str]] = []
    index_entries: List[IndexEntry] = []
    if include_overview:
        index_entries.append(IndexEntry(
            entry_id='',
            title='Overview Statistics',
            marker='overview',
        ))
    for group in groups:
        patent_id = str(group.get('patent_id') or '')
        present = [
            loaded_cases[case_id]
            for case_id in group.get('case_ids') or []
            if case_id in loaded_cases
        ]
        if not present:
            continue
        first = present[0]
        index_entries.append(IndexEntry(
            entry_id=patent_id or extract_patent_id(first),
            title=extract_patent_info(first, {}).title,
            marker=f'ch{len(chapters)}:group',
        ))
        chapters.extend((case, patent_id) for case in present)

    if not chapters:
        raise PatentReportsNotFound('No cases matched the supplied IDs')
    title = title or f'{len(chapters)} patent reports'
    cover = _build_portfolio_cover(lambda styles: cover_page_portfolio_report(
        title, subtitle, format_generated_date(), styles,
    ))
    state = ReportState()
    state.header_title = title
    state.header_date = format_header_date()
    # Page numbers fit on a single line in the index column, so the draft
    # index determines the final index length without rendering all cases twice.
    index_pages = _pdf_page_count(_build_index_pdf(index_entries, {}, state))
    markers = {entry.marker for entry in index_entries}
    page_map: Dict[str, int] = {}
    overview_pdf = None
    overview_pages = 0
    if include_overview:
        overview_source = list(overview_groups) if overview_groups is not None else list(groups)
        overview_ids = [
            case_id
            for group in overview_source
            for case_id in group.get('case_ids') or []
        ]
        overview_loaded = dict(loaded_cases)
        missing_ids = [case_id for case_id in overview_ids if case_id not in overview_loaded]
        if missing_ids:
            overview_loaded.update(load_patent_report_cases(missing_ids))
        stats = build_overview_stats(overview_source, overview_loaded)
        note = overview_note if overview_note is not None else (
            'The patent chapters below are ordered by relevance.'
        )
        draft_pdf, _draft_map = _build_overview_pdf(
            stats, note, title, format_header_date(), page_offset=0,
        )
        overview_pages = _pdf_page_count(draft_pdf)
        overview_pdf, overview_map = _build_overview_pdf(
            stats, note, title, format_header_date(), page_offset=-index_pages,
        )
        if _pdf_page_count(overview_pdf) != overview_pages:
            raise RuntimeError('Patent report overview pagination changed')
        page_map.update(overview_map)
    content_parts: List[bytes] = []
    appendix_parts: List[bytes] = []
    pages_so_far = index_pages + overview_pages
    for start in range(0, len(chapters), _PATENT_REPORT_CHUNK):
        batch = chapters[start:start + _PATENT_REPORT_CHUNK]
        notes_by_case = load_patent_report_notes([case['_id'] for case, _ in batch])
        state = ReportState()
        state.header_title = title
        state.header_date = format_header_date()
        state.page_offset = -pages_so_far
        story: List = []
        if slice_note and start == 0:
            story.append(Paragraph(slice_note, state.styles['body']))
            story.append(Spacer(1, 12))
        for i, (case, patent_id) in enumerate(batch):
            case, patent, notes_map = case_report_bundle(case, notes_by_case.get(case['_id'], {}))
            if patent_id:
                patent.patent_id = patent_id
            entries = [entry for entry in case.get('infringements') or [] if isinstance(entry, dict)]
            parts, appendix_notes = _collect_appendices_for_hits([
                extract_hit(entry, notes_map=notes_map) for entry in entries
            ])
            appendix_parts.extend(parts)
            prefix = f'ch{start + i}:'
            if i:
                story.append(PageBreak())
            if f'{prefix}group' in markers:
                story.append(Marker(f'{prefix}group', state))
            story.append(case_report_label(str(case['_id']), state.styles))
            if len(entries) == 1:
                story.extend(_story_single_hit_report(
                    case, patent, entries[0], notes_map, state, marker_prefix=prefix,
                    appendix_notes_by_id=appendix_notes,
                ))
            elif entries:
                story.extend(_story_multi_hit_report(
                    case, patent, entries, notes_map, state, marker_prefix=prefix,
                    index_entries=[], appendix_notes_by_id=appendix_notes,
                ))
            else:
                story.extend(_story_patent_block(patent, state.styles, state, f'{prefix}ref'))
                story.extend(_story_ref_claims(patent, case, state.styles))
                story.append(Paragraph('No patent or product findings for this case.', state.styles['body']))
        content_pdf = build_pdf(story, state)
        page_map.update(state.page_map)
        pages_so_far += _pdf_page_count(content_pdf)
        content_parts.append(content_pdf)

    index_pdf = _build_index_pdf(index_entries, page_map, state)
    if _pdf_page_count(index_pdf) != index_pages:
        raise RuntimeError('Patent report index pagination changed')
    parts = [cover, index_pdf]
    if overview_pdf is not None:
        parts.append(overview_pdf)
    parts.extend(content_parts)
    parts.extend(appendix_parts)
    if next_report_url and next_report_label:
        appendix_pages = sum(_pdf_page_count(part) for part in appendix_parts)
        parts.append(_build_next_report_pdf(
            next_report_label,
            next_report_url,
            title,
            page_offset=-(pages_so_far + appendix_pages),
        ))
    # Do not strip pages after numbering the index and chapters.
    return _merge_pdfs(parts, strip_blank=False), title


def _build_next_report_pdf(
    label: str, url: str, header_title: str, *, page_offset: int = 0,
) -> bytes:
    from xml.sax.saxutils import escape

    state = ReportState()
    state.header_title = header_title
    state.header_date = format_header_date()
    state.page_offset = page_offset
    safe_url = escape(url, {'"': '&quot;'})
    safe_label = escape(label)
    story = [
        Paragraph(safe_label, state.styles['section_title']),
        Paragraph(
            f'<link href="{safe_url}" color="blue">{safe_label}</link>',
            state.styles['body'],
        ),
        Paragraph(safe_url, state.styles['body']),
    ]
    return build_pdf(story, state)


def _build_cover_pdf(portfolio_name: str) -> bytes:
    return _build_portfolio_cover(
        lambda styles: cover_page_whats_new(portfolio_name, format_generated_date(), styles)
    )


def _build_portfolio_cover(build_story: Callable[[dict], List]) -> bytes:
    state = ReportState()
    state.show_header = False
    state.show_page_number = False
    story = build_story(state.styles)
    # A portfolio cover occupies one page.
    if story and isinstance(story[-1], PageBreak):
        story = story[:-1]
    return build_pdf(story, state, first_template='cover')
