"""
Reusable PDF building blocks for Patent Gap reports.

Each function returns a list of Platypus flowables (or mutates a story list).
Components expect already-narrowed DTOs from data_processors — they do not
fetch from Mongo.
"""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from PIL import Image as PILImage
from reportlab.lib import colors
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.platypus import (
    BaseDocTemplate,
    Frame,
    Image as RLImage,
    KeepTogether,
    PageBreak,
    PageTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle,
    Flowable,
)

from reports import styles as S
from reports.data_processors import (
    ChartTable,
    ClaimItem,
    IndexEntry,
    InfringementHit,
    MatrixTable,
    PatentInfo,
)

_LOGO_PATH = Path(__file__).resolve().parent / 'assets' / 'full_logo_transparent_green.png'
_FOOTER_LOGO_PATH = Path(__file__).resolve().parent / 'assets' / 'flattened_logo_transparent_green.png'


def _escape_xml(text: str) -> str:
    """Escape user content for ReportLab Paragraph XML/HTML subset."""
    return (
        (text or '')
        .replace('&', '&amp;')
        .replace('<', '&lt;')
        .replace('>', '&gt;')
    )


def _p(text: str, style_name: str, styles: dict) -> Paragraph:
    """Plain-text paragraph: escapes markup, preserves newlines as <br/>."""
    safe = _escape_xml(text).replace('\n', '<br/>')
    return Paragraph(safe, styles[style_name])


def _p_markup(html: str, style_name: str, styles: dict) -> Paragraph:
    """
    Paragraph with intentional ReportLab markup already applied.
    Caller must escape any untrusted text fragments before embedding.
    """
    return Paragraph((html or '').replace('\n', '<br/>'), styles[style_name])


def _claim_label_paragraph(
    claim_index: int,
    claim_text: str,
    styles: dict,
    *,
    style_name: str = 'table_cell_left',
    compact: bool = False,
) -> Paragraph:
    """Bold claim label + full escaped claim body (no literal tags in output)."""
    body = _escape_xml(claim_text or '—').replace('\n', '<br/>')
    html = f'<b>Claim {claim_index + 1}</b><br/>{body}'
    if compact:
        compact_style = ParagraphStyle(
            'PGMatrixClaim',
            parent=styles[style_name],
            fontSize=6.5,
            leading=8,
        )
        return Paragraph(html, compact_style)
    return _p_markup(html, style_name, styles)


def _dash(value) -> str:
    if value is None:
        return '—'
    text = str(value).strip()
    return text if text else '—'


def _pct(score: Optional[float]) -> str:
    if score is None:
        return '—'
    return f'{score * 100:.0f}%' if score <= 1.0 else f'{score:.0f}%'


def _tick_cross(matched: bool, score: Optional[float]) -> str:
    mark = '✓' if matched else '✗'
    if score is None:
        return mark
    return f'{mark} {_pct(score)}'


def _score_cell_paragraph(
    matched: bool,
    score: Optional[float],
    styles: dict,
) -> Paragraph:
    """Tick/cross cell text; color comes from TableStyle BACKGROUND/TEXTCOLOR."""
    text = _tick_cross(matched, score) if score is not None else '✗'
    color = S.TICK_TEXT if (score is not None and matched) else S.CROSS_TEXT
    style = ParagraphStyle(
        'PGScoreCell',
        parent=styles['table_cell'],
        textColor=color,
        alignment=1,  # TA_CENTER
    )
    return Paragraph(_escape_xml(text), style)


def _brand_logo_reader() -> Optional[ImageReader]:
    """Full stacked logo (cover watermark / brand mark)."""
    if not _LOGO_PATH.is_file():
        return None
    try:
        return ImageReader(str(_LOGO_PATH))
    except Exception:
        return None


def _footer_logo_reader() -> Optional[ImageReader]:
    """Single-line flattened logo for page footers."""
    path = _FOOTER_LOGO_PATH if _FOOTER_LOGO_PATH.is_file() else _LOGO_PATH
    if not path.is_file():
        return None
    try:
        return ImageReader(str(path))
    except Exception:
        return None


def _footer_logo_draw_size() -> Tuple[float, float]:
    """Width matches former 'Patent Gap AI' text; height from flattened logo aspect."""
    target_w = stringWidth(
        S.WATERMARK_TEXT,
        S.FONTS['body_oblique'],
        S.FOOTER_LOGO_FONT_SIZE,
    )
    reader = _footer_logo_reader()
    if reader is None:
        return target_w, target_w * 0.12
    iw, ih = reader.getSize()
    if not iw or not ih:
        return target_w, target_w * 0.12
    return target_w, target_w * (float(ih) / float(iw))


def _draw_footer_logo(canvas, page_width: float, fy: float) -> None:
    reader = _footer_logo_reader()
    if reader is None:
        return
    logo_w, logo_h = _footer_logo_draw_size()
    x = page_width - S.MARGIN_RIGHT - logo_w
    # Vertically center single-line logo on the footer baseline band
    y = fy - (logo_h * 0.25)
    canvas.drawImage(
        reader,
        x,
        y,
        width=logo_w,
        height=logo_h,
        mask='auto',
        preserveAspectRatio=True,
    )


def _cover_faded_logo_png() -> Optional[BytesIO]:
    """PNG bytes of logo with alpha scaled to COVER_LOGO_OPACITY."""
    if not _LOGO_PATH.is_file():
        return None
    try:
        img = PILImage.open(_LOGO_PATH).convert('RGBA')
        r, g, b, a = img.split()
        opacity = float(S.COVER_LOGO_OPACITY)
        a = a.point(lambda p: int(p * opacity))
        faded = PILImage.merge('RGBA', (r, g, b, a))
        buf = BytesIO()
        faded.save(buf, format='PNG')
        buf.seek(0)
        return buf
    except Exception:
        return None


def cover_logo_block() -> List:
    """
    Cover brand mark: 2.5 body-lines of space, then logo at ~96% page width
    and COVER_LOGO_OPACITY. Placed after the last cover content item.
    """
    buf = _cover_faded_logo_png()
    if buf is None:
        return []
    try:
        with PILImage.open(buf) as probe:
            iw, ih = probe.size
        buf.seek(0)
    except Exception:
        return []
    if not iw or not ih:
        return []
    page_w, _page_h = S.PAGE_PORTRAIT
    target_w = page_w * 0.96
    target_h = target_w * (float(ih) / float(iw))
    # Keep inside the content frame if 0.96*page would overflow margins
    max_w = available_content_width(S.PAGE_PORTRAIT)
    if target_w > max_w:
        target_h *= max_w / target_w
        target_w = max_w
    img = RLImage(buf, width=target_w, height=target_h)
    img.hAlign = 'CENTER'
    # 2.5 lines at body leading (12pt)
    return [Spacer(1, 2.5 * 12), img]


def _page_orientation(pagesize) -> str:
    w, h = pagesize
    return 'landscape' if w > h else 'portrait'


def _current_pagesize(canvas, doc):
    """Prefer the active page template size (portrait vs landscape)."""
    try:
        tpl = getattr(doc, 'pageTemplate', None)
        if tpl is not None and getattr(tpl, 'pagesize', None):
            return tpl.pagesize
    except Exception:
        pass
    try:
        if getattr(canvas, '_pagesize', None):
            return canvas._pagesize
    except Exception:
        pass
    return doc.pagesize


# ---------------------------------------------------------------------------
# Page chrome
# ---------------------------------------------------------------------------

class ReportState:
    """Mutable state shared across page callbacks and builders."""

    def __init__(self):
        self.header_title: str = ''
        self.header_date: str = ''
        self.show_header: bool = True
        self.show_page_number: bool = True
        self.page_offset: int = 0  # subtract from canvas page for display
        self.page_map: Dict[str, int] = {}
        self.styles = S.build_paragraph_styles()


class Marker(Flowable):
    """Invisible flowable that records the current page into ReportState.page_map."""

    def __init__(self, key: str, state: ReportState):
        super().__init__()
        self.key = key
        self.state = state
        self.width = 0
        self.height = 0

    def draw(self):
        # canvas.getPageNumber() is 1-based within the current build
        page = self.canv.getPageNumber() - self.state.page_offset
        if page < 1:
            page = 1
        self.state.page_map[self.key] = page


class SetHeaderTitle(Flowable):
    """Update the running header title from the next page onward."""

    def __init__(self, state: ReportState, title: str):
        super().__init__()
        self.state = state
        self.title = title
        self.width = 0
        self.height = 0

    def draw(self):
        self.state.header_title = self.title


def draw_header(canvas, doc, state: ReportState, orientation: Optional[str] = None):
    """
    Draw report header for the current page.
    ``orientation`` is ``'portrait'`` or ``'landscape'`` (auto-detected if omitted).
    """
    width, height = _current_pagesize(canvas, doc)
    orientation = orientation or _page_orientation((width, height))
    # Same layout rules; geometry follows the active pagesize (landscape is wider).
    del orientation  # available for future orientation-specific tweaks

    if not state.show_header:
        return

    canvas.saveState()
    canvas.setStrokeColor(S.DEEP)
    canvas.setLineWidth(0.6)
    y = height - S.MARGIN_TOP + 4 * mm
    canvas.line(S.MARGIN_LEFT, y, width - S.MARGIN_RIGHT, y)

    canvas.setFont(S.FONTS['body'], 7.5)
    canvas.setFillColor(S.INK2)
    # Allow a longer title on landscape pages
    max_title = 160 if width > height else 110
    left = (state.header_title or '')[:max_title]
    right = state.header_date or ''
    canvas.drawString(S.MARGIN_LEFT, y + 2 * mm, left)
    canvas.drawRightString(width - S.MARGIN_RIGHT, y + 2 * mm, right)
    canvas.restoreState()


def draw_footer(canvas, doc, state: ReportState, orientation: Optional[str] = None):
    """
    Draw report footer (page number + brand logo) for the current page.
    Logo width matches the former 'Patent Gap AI' text width.
    ``orientation`` is ``'portrait'`` or ``'landscape'`` (auto-detected if omitted).
    """
    width, height = _current_pagesize(canvas, doc)
    orientation = orientation or _page_orientation((width, height))
    del orientation

    canvas.saveState()
    fy = S.MARGIN_BOTTOM - 6 * mm
    canvas.setStrokeColor(S.DEEP)
    canvas.setLineWidth(0.5)
    canvas.line(S.MARGIN_LEFT, fy + 5 * mm, width - S.MARGIN_RIGHT, fy + 5 * mm)

    canvas.setFillColor(S.INK3)
    canvas.setFont(S.FONTS['body'], 7.5)
    if state.show_page_number:
        display = canvas.getPageNumber() - state.page_offset
        if display >= 1:
            canvas.drawCentredString(width / 2.0, fy, str(display))

    _draw_footer_logo(canvas, width, fy)
    canvas.restoreState()


def _draw_header_footer(canvas, doc, state: ReportState):
    orientation = _page_orientation(_current_pagesize(canvas, doc))
    draw_header(canvas, doc, state, orientation=orientation)
    draw_footer(canvas, doc, state, orientation=orientation)


def make_doc_template(
    buffer: BytesIO,
    state: ReportState,
    *,
    pagesize=S.PAGE_PORTRAIT,
) -> BaseDocTemplate:
    doc = BaseDocTemplate(
        buffer,
        pagesize=pagesize,
        leftMargin=S.MARGIN_LEFT,
        rightMargin=S.MARGIN_RIGHT,
        topMargin=S.MARGIN_TOP,
        bottomMargin=S.MARGIN_BOTTOM,
        title=state.header_title or 'Patent Gap Report',
        author=S.BRAND_NAME,
    )

    def _frame(ps):
        w, h = ps
        # Zero frame padding so available_content_width matches the real usable area
        # (ReportLab defaults to 6pt padding per side, which was clipping landscape matrices).
        return Frame(
            S.MARGIN_LEFT,
            S.MARGIN_BOTTOM,
            w - S.MARGIN_LEFT - S.MARGIN_RIGHT,
            h - S.MARGIN_TOP - S.MARGIN_BOTTOM,
            id='normal',
            leftPadding=0,
            rightPadding=0,
            topPadding=0,
            bottomPadding=0,
        )

    def on_portrait(canvas, doc_):
        canvas.setPageSize(S.PAGE_PORTRAIT)
        draw_header(canvas, doc_, state, orientation='portrait')
        draw_footer(canvas, doc_, state, orientation='portrait')

    def on_landscape(canvas, doc_):
        # Force landscape page box so header/footer span the wide edge
        canvas.setPageSize(S.PAGE_LANDSCAPE)
        draw_header(canvas, doc_, state, orientation='landscape')
        draw_footer(canvas, doc_, state, orientation='landscape')

    def on_cover(canvas, doc_):
        # Cover: no header/footer chrome; logo is a flowable in the story.
        canvas.setPageSize(S.PAGE_PORTRAIT)

    portrait = PageTemplate(
        id='portrait',
        frames=[_frame(S.PAGE_PORTRAIT)],
        pagesize=S.PAGE_PORTRAIT,
        onPage=on_portrait,
    )
    landscape_tpl = PageTemplate(
        id='landscape',
        frames=[_frame(S.PAGE_LANDSCAPE)],
        pagesize=S.PAGE_LANDSCAPE,
        onPage=on_landscape,
    )
    cover = PageTemplate(
        id='cover',
        frames=[_frame(S.PAGE_PORTRAIT)],
        pagesize=S.PAGE_PORTRAIT,
        onPage=on_cover,
    )
    doc.addPageTemplates([portrait, landscape_tpl, cover])
    return doc


def build_pdf(story: List, state: ReportState, *, first_template: str = 'portrait') -> bytes:
    buf = BytesIO()
    doc = make_doc_template(buf, state)
    # NextPageTemplate only applies AFTER a page break — set the first page
    # template index explicitly so single-page covers actually use 'cover'.
    for i, tpl in enumerate(doc.pageTemplates):
        if tpl.id == first_template:
            doc._firstPageTemplateIndex = i
            break
    else:
        raise ValueError(f'Unknown page template: {first_template!r}')
    doc.build(list(story))
    return buf.getvalue()


# ---------------------------------------------------------------------------
# Section components
# ---------------------------------------------------------------------------

def hero_block(
    entity_id: str,
    title: str,
    styles: dict,
    *,
    report_title: Optional[str] = None,
) -> List:
    block: List = [Spacer(1, 6 * mm)]
    if report_title:
        block.append(_p(report_title, 'hero_id', styles))
    block.append(_p(_dash(entity_id), 'hero_id', styles))
    block.append(_p(_dash(title), 'hero_title', styles))
    return block


def meta_row(label: str, value: str, styles: dict) -> List:
    return [
        _p(label.upper(), 'meta_label', styles),
        _p(_dash(value), 'meta_value', styles),
        Spacer(1, 2 * mm),
    ]


def note_line(text: str, styles: dict, *, attorney: bool = False) -> Paragraph:
    style = 'attorney_note' if attorney else 'note'
    prefix = '*Note: ' if not attorney else ''
    return _p(f'{prefix}{text}', style, styles)


def _meta_pair_centered(label: str, value: str, styles: dict) -> List:
    """Label + value stack, center-aligned (ref-metadata-grid cells)."""
    return [
        _p(label.upper(), 'meta_label', styles),
        _p(_dash(value), 'meta_value', styles),
    ]


def _empty_meta_cell() -> List:
    return [Spacer(1, 1)]


def ref_metadata_grid(patent: PatentInfo, styles: dict, *, available_width: float) -> List:
    """
    Borderless 50/50 reference-patent metadata grid:

      Filing Date          |  Owners / Assignees
      <date>               |  <owners>
                           |
      Granted / Patented   |  Inventors     (omitted when both empty)
      <grant>              |  <inventors>
    """
    owners = ', '.join(patent.assignees) if patent.assignees else '—'
    filing = (patent.filing_date or '').strip() or '—'

    top = Table(
        [[
            _meta_pair_centered('Filing Date', filing, styles),
            _meta_pair_centered('Owners / Assignees', owners, styles),
        ]],
        colWidths=[available_width * 0.5, available_width * 0.5],
    )
    top.setStyle(TableStyle([
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
        ('LEFTPADDING', (0, 0), (-1, -1), 4),
        ('RIGHTPADDING', (0, 0), (-1, -1), 4),
        ('TOPPADDING', (0, 0), (-1, -1), 0),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 0),
        ('BOX', (0, 0), (-1, -1), 0, colors.Color(0, 0, 0, alpha=0)),
        ('INNERGRID', (0, 0), (-1, -1), 0, colors.Color(0, 0, 0, alpha=0)),
    ]))

    story: List = [top]

    has_grant = bool((patent.grant_date or '').strip())
    has_inventors = bool(patent.inventors)
    if has_grant or has_inventors:
        story.append(Spacer(1, 4 * mm))  # one blank line between pairs
        left = (
            _meta_pair_centered('Granted / Patented Date', patent.grant_date, styles)
            if has_grant else _empty_meta_cell()
        )
        right = (
            _meta_pair_centered('Inventors', ', '.join(patent.inventors), styles)
            if has_inventors else _empty_meta_cell()
        )
        bottom = Table(
            [[left, right]],
            colWidths=[available_width * 0.5, available_width * 0.5],
        )
        bottom.setStyle(TableStyle([
            ('VALIGN', (0, 0), (-1, -1), 'TOP'),
            ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
            ('LEFTPADDING', (0, 0), (-1, -1), 4),
            ('RIGHTPADDING', (0, 0), (-1, -1), 4),
            ('TOPPADDING', (0, 0), (-1, -1), 0),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 0),
            ('BOX', (0, 0), (-1, -1), 0, colors.Color(0, 0, 0, alpha=0)),
            ('INNERGRID', (0, 0), (-1, -1), 0, colors.Color(0, 0, 0, alpha=0)),
        ]))
        story.append(bottom)

    return story


def _entry_meta_line(label: str, value: str, styles: dict) -> Paragraph:
    label_style = ParagraphStyle(
        'PGEntryMetaLine',
        parent=styles['meta_value'],
        alignment=0,  # TA_LEFT
        textColor=S.INK,
    )
    safe_label = _escape_xml(label)
    safe_val = _escape_xml(_dash(value))
    return Paragraph(f'<b>{safe_label}</b> : {safe_val}', label_style)


def _entry_url_line(url: str, styles: dict) -> Paragraph:
    url_style = ParagraphStyle(
        'PGEntryMetaUrl',
        parent=styles['meta_value'],
        alignment=0,  # TA_LEFT
        textColor=S.INK2,
        fontSize=8,
        leading=10,
    )
    return Paragraph(f'({_escape_xml(_dash(url))})', url_style)


def _score_badge(score: Optional[float], styles: dict, *, badge_width: float) -> Table:
    """Rounded score pill for entry-metadata-structure (right column)."""
    if score is None:
        text = '—'
        border = S.INK3
        fill = S.SURF
        text_color = S.INK3
    else:
        text = _pct(score)
        high = float(score) >= S.ENTRY_SCORE_HIGHLIGHT_THRESHOLD
        # Font color matches border (green or red).
        if high:
            border = text_color = S.ACCENT
            fill = S.TICK_FILL
        else:
            border = text_color = S.RED
            fill = S.CROSS_FILL

    badge_style = ParagraphStyle(
        'PGEntryScoreBadge',
        parent=styles['meta_value'],
        fontName=S.FONTS['body_bold'],
        fontSize=S.ENTRY_SCORE_FONT_SIZE,
        leading=S.ENTRY_SCORE_FONT_SIZE + 4,
        textColor=text_color,
        alignment=1,  # TA_CENTER
    )
    inner = Table(
        [[Paragraph(_escape_xml(text), badge_style)]],
        colWidths=[badge_width],
    )
    r = S.ENTRY_SCORE_CORNER_RADIUS
    inner.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, -1), fill),
        ('BOX', (0, 0), (-1, -1), 1.2, border),
        ('ROUNDEDCORNERS', [r, r, r, r]),
        ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('LEFTPADDING', (0, 0), (-1, -1), 8),
        ('RIGHTPADDING', (0, 0), (-1, -1), 8),
        ('TOPPADDING', (0, 0), (-1, -1), 10),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 10),
    ]))
    return inner


def entry_metadata_structure(
    hit: InfringementHit,
    styles: dict,
    *,
    available_width: float,
) -> List:
    """
    Compact hit metadata clustered under the section title:
    left stack (left-aligned) + fixed gap + score badge, whole group centered.
    """
    gap = S.ENTRY_META_GAP
    badge_w = S.ENTRY_SCORE_BADGE_WIDTH
    # Left column sized so the cluster can sit centered (not full-bleed 70/30).
    left_w = min(available_width * 0.55, available_width - badge_w - gap)
    left_w = max(left_w, available_width * 0.35)

    left_rows: List = [_entry_meta_line('ID', hit.entry_id, styles)]
    if hit.posted_by:
        left_rows.append(Spacer(1, 1.5 * mm))
        left_rows.append(_entry_meta_line('Posted by', hit.posted_by, styles))
    left_rows.append(Spacer(1, 1.5 * mm))
    left_rows.append(_entry_meta_line('source (listing)', hit.source or '—', styles))
    left_rows.append(Spacer(1, 1 * mm))
    left_rows.append(_entry_url_line(hit.url or '', styles))

    right = _score_badge(hit.average_similarity, styles, badge_width=badge_w)

    grid = Table(
        [[left_rows, '', right]],
        colWidths=[left_w, gap, badge_w],
    )
    grid.hAlign = 'CENTER'
    grid.setStyle(TableStyle([
        ('VALIGN', (0, 0), (0, 0), 'TOP'),
        ('VALIGN', (2, 0), (2, 0), 'MIDDLE'),
        ('ALIGN', (0, 0), (0, 0), 'LEFT'),
        ('ALIGN', (2, 0), (2, 0), 'CENTER'),
        ('LEFTPADDING', (0, 0), (-1, -1), 0),
        ('RIGHTPADDING', (0, 0), (-1, -1), 0),
        ('TOPPADDING', (0, 0), (-1, -1), 0),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 0),
        ('BOX', (0, 0), (-1, -1), 0, colors.Color(0, 0, 0, alpha=0)),
        ('INNERGRID', (0, 0), (-1, -1), 0, colors.Color(0, 0, 0, alpha=0)),
    ]))
    return [grid]


def patent_info_section(
    patent: PatentInfo,
    styles: dict,
    *,
    report_title: Optional[str] = None,
    include_cover_logo: bool = False,
    available_width: Optional[float] = None,
) -> List:
    width = available_width if available_width is not None else available_content_width()
    story: List = []
    story.extend(hero_block(
        patent.patent_id, patent.title, styles, report_title=report_title,
    ))
    story.append(_p('Reference Patent Information', 'section_title', styles))
    story.extend(ref_metadata_grid(patent, styles, available_width=width))

    # Inventor notes (if any) sit under the grid — same omit rules as before.
    if patent.notes.get('inventors'):
        story.append(Spacer(1, 2 * mm))
        story.append(note_line(patent.notes['inventors'], styles))

    story.append(Spacer(1, 4 * mm))
    story.append(_p('Description', 'meta_label', styles))
    story.append(_p(_dash(patent.description), 'body_center', styles))
    if patent.notes.get('description'):
        story.append(note_line(patent.notes['description'], styles))
    story.append(Spacer(1, 3 * mm))

    # Keywords and search limitations are intentionally omitted from reports
    # (may be shared outside the client; must not expose search strategy).

    if patent.context:
        story.append(_p('Context', 'meta_label', styles))
        story.append(_p(patent.context, 'body_center', styles))
        if patent.notes.get('context'):
            story.append(note_line(patent.notes['context'], styles))

    if include_cover_logo:
        story.extend(cover_logo_block())

    return story


def claims_section(
    claims: Sequence[ClaimItem],
    styles: dict,
    *,
    title: str = 'Claims',
    claim_notes: Optional[Dict[int, str]] = None,
) -> List:
    title_par = _p(title, 'section_title', styles)
    claim_notes = claim_notes or {}
    if not claims:
        return [title_par, _p('No claims available.', 'body_center', styles)]

    story: List = []
    for i, c in enumerate(claims):
        note = c.note or claim_notes.get(c.index)
        # Bucket labels (asserted/pivotal/…) omitted from report claims lists.
        header = f'<b>Claim {c.index + 1}</b>'
        block = [
            Paragraph(header, styles['claim']),
            _p(c.text or '—', 'claim', styles),
        ]
        if note:
            block.append(note_line(note, styles))
        block.append(Spacer(1, 3 * mm))
        if i == 0:
            # Keep section title with the first claim so it never orphans alone.
            story.append(KeepTogether([title_par, *block]))
        else:
            story.append(KeepTogether(block))
    return story


def hit_info_section(
    hit: InfringementHit,
    styles: dict,
    *,
    available_width: Optional[float] = None,
) -> List:
    """Infringement opener: title as hero header + entry-metadata-structure."""
    width = available_width if available_width is not None else available_content_width()
    kind_label = 'Infringing Product' if hit.kind == 'product' else 'Infringing Patent'
    story: List = [
        Spacer(1, 6 * mm),
        _p(_dash(hit.title), 'hero_id', styles),
        _p(f'{kind_label} Details', 'section_title', styles),
    ]
    story.extend(entry_metadata_structure(hit, styles, available_width=width))
    if hit.notes.get('product'):
        story.append(Spacer(1, 2 * mm))
        story.append(note_line(hit.notes['product'], styles))
    return story


def attorney_notes_section(lines: Sequence[str], styles: dict, *, title: str = 'Attorney Notes') -> List:
    if not lines:
        return []
    story: List = [
        Spacer(1, 3 * mm),
        _p(title, 'section_title', styles),
    ]
    for line in lines:
        story.append(_p(line, 'attorney_note', styles))
        story.append(Spacer(1, 1 * mm))
    return story


def _matrix_table_style(cols: int, *, span_commands: Optional[list] = None) -> TableStyle:
    cmds = [
        ('BACKGROUND', (0, 0), (-1, 0), S.DEEP),
        ('TEXTCOLOR', (0, 0), (-1, 0), S.WHITE),
        ('FONTNAME', (0, 0), (-1, 0), S.FONTS['body_bold']),
        ('FONTSIZE', (0, 0), (-1, -1), 7.5),
        ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('GRID', (0, 0), (-1, -1), S.TABLE_BORDER_WIDTH, S.TABLE_BORDER),
        ('LEFTPADDING', (0, 0), (-1, -1), 4),
        ('RIGHTPADDING', (0, 0), (-1, -1), 4),
        ('TOPPADDING', (0, 0), (-1, -1), 4),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
        ('BACKGROUND', (0, 1), (1, -1), S.SURF),
        ('ALIGN', (0, 1), (1, -1), 'LEFT'),
        ('ALIGN', (2, 1), (2, -1), 'LEFT'),
    ]
    if span_commands:
        cmds.extend(span_commands)
    return TableStyle(cmds)


def _matrix_continuation_table_style(
    *,
    include_notes_column: bool = False,
    n_hits: int = 1,
    span_commands: Optional[list] = None,
) -> TableStyle:
    """
    Headerless continuation of a claim: same column geometry as the opening
    fragment (Claim # | Claim | Feature | scores [| notes]), with Claim # /
    Claim left empty so Feature / score columns stay aligned for reading.
    """
    cmds = [
        ('FONTSIZE', (0, 0), (-1, -1), 7.5),
        ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('GRID', (0, 0), (-1, -1), S.TABLE_BORDER_WIDTH, S.TABLE_BORDER),
        ('LEFTPADDING', (0, 0), (-1, -1), 4),
        ('RIGHTPADDING', (0, 0), (-1, -1), 4),
        ('TOPPADDING', (0, 0), (-1, -1), 4),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
        ('BACKGROUND', (0, 0), (1, -1), S.SURF),
        ('ALIGN', (0, 0), (1, -1), 'LEFT'),
        ('ALIGN', (2, 0), (2, -1), 'LEFT'),
    ]
    if include_notes_column:
        notes_col = 3 + max(n_hits, 1)
        cmds.append(('ALIGN', (notes_col, 0), (notes_col, -1), 'LEFT'))
    if span_commands:
        cmds.extend(span_commands)
    return TableStyle(cmds)


def _feature_compact_paragraph(text: str, styles: dict) -> Paragraph:
    compact_style = ParagraphStyle(
        'PGMatrixFeature',
        parent=styles['table_cell_left'],
        fontSize=6.5,
        leading=8,
    )
    safe = _escape_xml(text or '—').replace('\n', '<br/>')
    return Paragraph(safe, compact_style)


def claim_matrix_section(
    matrix: MatrixTable,
    styles: dict,
    *,
    available_width: float,
) -> List:
    """
    Flat Claim Matrix matching:

      Claim # | Claim | Feature | Product X | Product Y | …

    One header on the opening fragment of each claim. Claim # / Claim (and notes)
    SPAN across that fragment's feature rows so claim text reads as one cell.

    Tall feature lists are page-chunked with identical column widths throughout.
    Continuation fragments omit the header, leave Claim # / Claim empty (no
    repeated claim text), and still SPAN those columns across the fragment's
    feature rows so features remain a sub-split of one claim without row cuts.

    Each claim fragment (header + body, or continuation body) is KeepTogether'd
    so the title/header row cannot sit alone at the bottom of a page.

    Callers start this section on a fresh landscape page so the opening title
    is not stranded after product/patent body content.
    """
    section_title = _p('Claim Matrix', 'section_title', styles)
    if not matrix.claim_blocks or not matrix.hits:
        return [section_title, _p('No matrix data.', 'body_center', styles)]

    max_hits_per_table = 4 if not matrix.include_notes_column else 1
    hit_chunks = [
        matrix.hits[i:i + max_hits_per_table]
        for i in range(0, len(matrix.hits), max_hits_per_table)
    ]
    multi = not matrix.include_notes_column and len(matrix.hits) > 1

    story: List = []
    pending_title = section_title  # bind to first table of this chunk

    for chunk_i, hits_chunk in enumerate(hit_chunks):
        if chunk_i > 0:
            story.append(Spacer(1, 4 * mm))
            pending_title = _p(
                f'Claim Matrix (continued {chunk_i + 1}/{len(hit_chunks)})',
                'section_title',
                styles,
            )

        # NBSP keeps "Claim #" on one line; wider # column on landscape.
        header = [
            _p('Claim\u00a0#', 'table_header', styles),
            _p('Claim', 'table_header', styles),
            _p('Feature', 'table_header', styles),
        ]
        for h in hits_chunk:
            header.append(_p(_dash(h.entry_id), 'table_header', styles))
        if matrix.include_notes_column:
            header.append(_p('Attorney Notes', 'table_header', styles))

        n_hits = len(hits_chunk)
        if matrix.include_notes_column:
            num_w = available_width * 0.09
            claim_w = available_width * 0.27
            feat_w = available_width * 0.21
            note_w = available_width * 0.17
            hit_w = (available_width - num_w - claim_w - feat_w - note_w) / max(n_hits, 1)
            col_widths = [num_w, claim_w, feat_w] + [hit_w] * n_hits + [note_w]
        elif n_hits == 1:
            num_w = available_width * 0.10
            claim_w = available_width * 0.35
            feat_w = available_width * 0.27
            hit_w = available_width - num_w - claim_w - feat_w
            col_widths = [num_w, claim_w, feat_w, hit_w]
        else:
            num_w = available_width * 0.08
            claim_w = available_width * 0.23
            feat_w = available_width * 0.21
            hit_w = (available_width - num_w - claim_w - feat_w) / max(n_hits, 1)
            col_widths = [num_w, claim_w, feat_w] + [hit_w] * n_hits

        # Page-safe feature chunks: same col_widths always. First chunk owns
        # Claim # / Claim via SPAN; later chunks keep empty claim columns so
        # Feature / scores stay aligned (no header, no repeated claim text).
        max_features_per_table = 12
        for block in matrix.claim_blocks:
            claim = block.claim
            feature_rows = list(block.feature_rows or [])
            if not feature_rows:
                from reports.data_processors import MatrixFeatureRow
                feature_rows = [MatrixFeatureRow(feature='', cells={})]

            raw_text = (claim.text or '—').strip()
            if multi and len(raw_text) > 420:
                raw_text = raw_text[:417].rstrip() + '…'
            claim_body = _escape_xml(raw_text).replace('\n', '<br/>')
            if multi:
                compact_style = ParagraphStyle(
                    'PGMatrixClaimBody',
                    parent=styles['table_cell_left'],
                    fontSize=6.5,
                    leading=8,
                )
                claim_cell = Paragraph(claim_body, compact_style)
            else:
                claim_cell = _p_markup(claim_body, 'table_cell_left', styles)
            note_par = _p(block.note or '', 'table_cell_left', styles)

            for feat_start in range(0, len(feature_rows), max_features_per_table):
                feat_chunk = feature_rows[feat_start:feat_start + max_features_per_table]
                cont = feat_start > 0
                n_feat = len(feat_chunk)
                score_cmds = []
                data = [] if cont else [header]
                start_row = 0 if cont else 1

                for i, fro in enumerate(feat_chunk):
                    if cont:
                        num_cell = ''
                        claim_par = ''
                        note_cell = ''
                    elif i == 0:
                        num_cell = _p(str(claim.index + 1), 'table_cell', styles)
                        claim_par = claim_cell
                        note_cell = note_par
                    else:
                        num_cell = ''
                        claim_par = ''
                        note_cell = ''

                    row = [
                        num_cell,
                        claim_par,
                        _feature_compact_paragraph(fro.feature or '—', styles),
                    ]
                    for hi, h in enumerate(hits_chunk):
                        cell = fro.cells.get(h.entry_id)
                        col = 3 + hi
                        body_row = start_row + i
                        if cell is None or cell.score is None:
                            row.append(_score_cell_paragraph(False, None, styles))
                            score_cmds.append(
                                ('BACKGROUND', (col, body_row), (col, body_row), S.CROSS_FILL)
                            )
                        else:
                            row.append(
                                _score_cell_paragraph(cell.matched, cell.score, styles)
                            )
                            fill = S.TICK_FILL if cell.matched else S.CROSS_FILL
                            score_cmds.append(
                                ('BACKGROUND', (col, body_row), (col, body_row), fill)
                            )
                    if matrix.include_notes_column:
                        row.append(note_cell)
                    data.append(row)

                # SPAN Claim # / Claim [/ notes] across this fragment's feature
                # rows (opening: claim text; continuation: empty but undivided)
                # so features read as a sub-split of one claim, not per-row cuts.
                span_cmds = list(score_cmds)
                end_row = start_row + n_feat - 1
                if n_feat > 1:
                    span_cmds.append(('SPAN', (0, start_row), (0, end_row)))
                    span_cmds.append(('SPAN', (1, start_row), (1, end_row)))
                    if matrix.include_notes_column:
                        notes_col = 3 + n_hits
                        span_cmds.append(
                            ('SPAN', (notes_col, start_row), (notes_col, end_row))
                        )
                    span_cmds.append(('VALIGN', (0, start_row), (1, end_row), 'TOP'))
                else:
                    span_cmds.append(('VALIGN', (0, start_row), (1, start_row), 'TOP'))

                # Feature counts bound the fragment size only when individual
                # features (or an unabridged claim) aren't taller than a page.
                table = Table(data, colWidths=col_widths, repeatRows=0 if cont else 1, splitInRow=1)
                if cont:
                    table.setStyle(_matrix_continuation_table_style(
                        include_notes_column=matrix.include_notes_column,
                        n_hits=n_hits,
                        span_commands=span_cmds,
                    ))
                else:
                    table.setStyle(_matrix_table_style(len(header), span_commands=span_cmds))

                # Keep header (or claim identity) with this fragment's feature
                # rows so a title row is never stranded alone at a page break.
                block_flowables: List = []
                if pending_title is not None and not cont:
                    block_flowables.append(pending_title)
                    pending_title = None
                block_flowables.extend([table, Spacer(1, 2 * mm)])
                story.append(KeepTogether(block_flowables))
    return story


def claim_chart_section(chart: ChartTable, styles: dict, *, available_width: float) -> List:
    title_par = _p('Claim Chart', 'section_title', styles)
    if not chart.rows:
        return [
            title_par,
            _p('No claim chart rows for this infringement.', 'body_center', styles),
        ]

    # Hide Justification column when every row has empty justification
    include_justification = any((row.justification or '').strip() for row in chart.rows)

    if include_justification:
        header = [
            _p('Reference Claim', 'table_header', styles),
            _p('Infringing Claim', 'table_header', styles),
            _p('Similarity', 'table_header', styles),
            _p('Justification', 'table_header', styles),
        ]
        col_widths = [
            available_width * 0.28,
            available_width * 0.28,
            available_width * 0.12,
            available_width * 0.32,
        ]
    else:
        header = [
            _p('Reference Claim', 'table_header', styles),
            _p('Infringing Claim', 'table_header', styles),
            _p('Similarity', 'table_header', styles),
        ]
        col_widths = [
            available_width * 0.42,
            available_width * 0.42,
            available_width * 0.16,
        ]

    story: List = []
    for row_i, row in enumerate(chart.rows):
        ref_idx = row.ref_claim_index if row.ref_claim_index is not None else 0
        ref_cell = _claim_label_paragraph(ref_idx, row.ref_claim or '—', styles)
        sim = row.similarity
        matched = sim is not None and sim >= S.MATCH_TICK_THRESHOLD
        if sim is not None:
            sim_par = _score_cell_paragraph(matched, sim, styles)
            sim_fill = S.TICK_FILL if matched else S.CROSS_FILL
        else:
            sim_par = _p('—', 'table_cell', styles)
            sim_fill = S.BG
        cells = [
            ref_cell,
            _p(row.inf_claim or '—', 'table_cell_left', styles),
            sim_par,
        ]
        if include_justification:
            cells.append(_p(row.justification or '—', 'justification', styles))

        chart_style_cmds = [
            ('BACKGROUND', (0, 0), (-1, 0), S.DEEP),
            ('TEXTCOLOR', (0, 0), (-1, 0), S.WHITE),
            ('FONTNAME', (0, 0), (-1, 0), S.FONTS['body_bold']),
            ('GRID', (0, 0), (-1, -1), S.TABLE_BORDER_WIDTH, S.TABLE_BORDER),
            ('VALIGN', (0, 0), (-1, -1), 'TOP'),
            ('ALIGN', (2, 1), (2, -1), 'CENTER'),
            ('LEFTPADDING', (0, 0), (-1, -1), 4),
            ('RIGHTPADDING', (0, 0), (-1, -1), 4),
            ('TOPPADDING', (0, 0), (-1, -1), 4),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
            ('BACKGROUND', (0, 1), (1, 1), S.BG),
            ('BACKGROUND', (2, 1), (2, 1), sim_fill),
        ]
        if include_justification:
            chart_style_cmds.append(('BACKGROUND', (3, 1), (3, 1), S.BG))
        # A long claim or justification can make one row taller than a page.
        table = Table([header, cells], colWidths=col_widths, repeatRows=1, splitInRow=1)
        table.setStyle(TableStyle(chart_style_cmds))
        row_block = [table, Spacer(1, 3 * mm)]
        if row_i == 0:
            # Keep "Claim Chart" with the first row table.
            story.append(KeepTogether([title_par, *row_block]))
        else:
            story.append(KeepTogether(row_block))

    story.extend(attorney_notes_section(chart.attorney_notes, styles))
    return story


def documents_section(
    hit: InfringementHit,
    styles: dict,
    *,
    appendix_notes: Optional[Sequence[str]] = None,
) -> List:
    """
    Documents section header + short inventory.

    Actual PDF/HTML listing pages are appended after the ReportLab body via
    ``collect_infringement_document_pdfs`` (merged by the builder).
    """
    title_par = _p('Documents / Listing Pages', 'section_title', styles)
    if not hit.documents and not hit.url:
        return [
            KeepTogether([
                title_par,
                _p(
                    'No documents or listing URLs recorded for this infringement.',
                    'body_center',
                    styles,
                ),
            ])
        ]

    story: List = []
    first_bound = False

    if hit.url:
        listing_block = [
            title_par,
            _p(f'Primary listing: {hit.url}', 'body', styles),
            Spacer(1, 2 * mm),
        ]
        story.append(KeepTogether(listing_block))
        first_bound = True

    for i, doc in enumerate(hit.documents, start=1):
        title = _dash(doc.get('title') or doc.get('file_name') or doc.get('name') or f'Document {i}')
        url = _dash(doc.get('url') or doc.get('source_url') or '')
        source = _dash(doc.get('source') or '')
        block = [
            _p(f'<b>{i}. {title}</b>', 'body', styles),
            _p(f'Source: {source}', 'meta_value', styles),
            _p(f'URL: {url}', 'body', styles),
            Spacer(1, 2 * mm),
        ]
        if not first_bound:
            story.append(KeepTogether([title_par, *block]))
            first_bound = True
        else:
            story.append(KeepTogether(block))

    if appendix_notes:
        story.append(Spacer(1, 2 * mm))
        manual = [n for n in appendix_notes if 'MANUAL ACCESS REQUIRED' in (n or '')]
        other = [n for n in appendix_notes if 'MANUAL ACCESS REQUIRED' not in (n or '')]
        if manual:
            story.append(_p(
                '<b>Manual access required</b> — automated page fetching was disabled '
                'by host firewalls/WAFs for the URL(s) below. Open them manually in a browser.',
                'body',
                styles,
            ))
            story.append(Spacer(1, 1 * mm))
            for note in manual:
                # Keep the full note (includes the URL) but bold the lead-in
                safe = (note or '').replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
                if safe.startswith('MANUAL ACCESS REQUIRED'):
                    rest = safe[len('MANUAL ACCESS REQUIRED'):].lstrip(' —-')
                    story.append(_p_markup(
                        f'<b>MANUAL ACCESS REQUIRED</b> — {rest}',
                        'attorney_note',
                        styles,
                    ))
                else:
                    story.append(_p(note, 'attorney_note', styles))
            if other:
                story.append(Spacer(1, 2 * mm))
        for note in other:
            story.append(_p(note, 'attorney_note', styles))
    else:
        story.append(Spacer(1, 2 * mm))
        story.append(_p(
            'Source document and listing pages follow this section when available.',
            'attorney_note',
            styles,
        ))
    return story


def cover_page_whats_new(
    portfolio_name: str,
    generated_on: str,
    styles: dict,
) -> List:
    """
    Cover content only (use with cover page template).
    Title / subtitle / powered-by / generated-on.
    """
    is_unsorted = (portfolio_name or '').strip().lower() == 'unsorted'
    related = 'unsorted' if is_unsorted else f'the {portfolio_name}'
    title = f'What is new in {portfolio_name} patents?'
    subtitle = (
        f'A report on all new patent and product infringements found in patents '
        f'related to {related} patents.'
    )
    return cover_page_portfolio_report(title, subtitle, generated_on, styles)


def cover_page_portfolio_report(title: str, subtitle: str, generated_on: str, styles: dict) -> List:
    story: List = [
        Spacer(1, 45 * mm),
        _p(title, 'cover_title', styles),
        _p(subtitle, 'cover_subtitle', styles),
        Spacer(1, 18 * mm),
        _p(f'Powered by: {S.BRAND_NAME}', 'cover_meta', styles),
        Spacer(1, 6 * mm),
        _p(f'Generated on: {generated_on}', 'cover_meta', styles),
    ]
    story.extend(cover_logo_block())
    story.append(PageBreak())
    return story


def case_report_label(case_id: str, styles: dict) -> Paragraph:
    return _p(f'Case ID: {case_id}', 'body', styles)


def index_section(
    entries: Sequence[IndexEntry],
    page_map: Dict[str, int],
    styles: dict,
    *,
    title: str = 'Index',
    available_width: Optional[float] = None,
) -> List:
    """
    Full-width 3-column index table (transparent borders):
      id (center) | title / subtitle (left) | page (right)
    """
    story: List = [
        _p(title, 'section_title', styles),
        Spacer(1, 4 * mm),
    ]
    if not entries:
        story.append(_p('No sections to index.', 'body_center', styles))
        return story

    width = available_width if available_width is not None else available_content_width()
    col_widths = [width * 0.28, width * 0.60, width * 0.12]

    id_style = ParagraphStyle(
        'PGIndexId',
        parent=styles['index_entry'],
        alignment=1,  # TA_CENTER
    )
    title_style = styles['index_entry']
    title_sub_style = styles['index_sub']
    # Page numbers follow the same main/sub contrast as titles (INK vs INK2).
    page_style = ParagraphStyle(
        'PGIndexPage',
        parent=styles['index_entry'],
        alignment=2,  # TA_RIGHT
    )
    page_sub_style = ParagraphStyle(
        'PGIndexPageSub',
        parent=styles['index_sub'],
        alignment=2,  # TA_RIGHT
        leftIndent=0,
    )

    def _cell(text: str, style) -> Paragraph:
        safe = (
            (text or '')
            .replace('&', '&amp;')
            .replace('<', '&lt;')
            .replace('>', '&gt;')
            .replace('\n', '<br/>')
        )
        return Paragraph(safe, style)

    data = []
    for e in entries:
        page = page_map.get(e.marker, '')
        page_str = str(page) if page != '' else ''
        id_text = e.entry_id or ''
        title_text = e.title or ''
        is_sub = bool(e.level)
        t_style = title_sub_style if is_sub else title_style
        p_style = page_sub_style if is_sub else page_style
        data.append([
            _cell(id_text, id_style),
            _cell(title_text, t_style),
            _cell(page_str, p_style),
        ])

    table = Table(data, colWidths=col_widths, repeatRows=0)
    table.setStyle(TableStyle([
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('ALIGN', (0, 0), (0, -1), 'CENTER'),
        ('ALIGN', (1, 0), (1, -1), 'LEFT'),
        ('ALIGN', (2, 0), (2, -1), 'RIGHT'),
        ('LEFTPADDING', (0, 0), (-1, -1), 2),
        ('RIGHTPADDING', (0, 0), (-1, -1), 2),
        ('TOPPADDING', (0, 0), (-1, -1), 3),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 3),
        # Transparent / no borders — alignment only
        ('BOX', (0, 0), (-1, -1), 0, colors.Color(0, 0, 0, alpha=0)),
        ('INNERGRID', (0, 0), (-1, -1), 0, colors.Color(0, 0, 0, alpha=0)),
    ]))
    story.append(table)
    return story


def _one_line_title(text: str, width: float) -> str:
    """Keep an overview title on one line, ending with .... when it does not fit."""
    title = ' '.join((text or '').split())
    font = S.FONTS['body']
    size = 7.5
    usable = max(width - 6, 12)
    if stringWidth(title, font, size) <= usable:
        return title
    ellipsis = '....'
    trimmed = title
    while trimmed and stringWidth(trimmed + ellipsis, font, size) > usable:
        trimmed = trimmed[:-1]
    return (trimmed.rstrip(' ,;:-') + ellipsis) if trimmed else ellipsis


def _overview_cell(text: str, styles: dict, *, left: bool = False, score: Optional[float] = None) -> Paragraph:
    style = styles['table_cell_left'] if left else styles['table_cell']
    if score is not None and float(score) >= S.MATCH_TICK_THRESHOLD:
        style = ParagraphStyle(
            'PGOverviewScoreHigh',
            parent=style,
            textColor=S.TICK_TEXT,
            fontName=S.FONTS['body_bold'],
        )
    return Paragraph(_escape_xml(_dash(text)).replace('\n', '<br/>'), style)


def _overview_table(rows: List[list], col_widths: List[float], *, left_cols: Sequence[int] = ()) -> Table:
    table = Table(rows, colWidths=col_widths, repeatRows=1, splitInRow=1)
    commands = [
        ('BACKGROUND', (0, 0), (-1, 0), S.DEEP),
        ('TEXTCOLOR', (0, 0), (-1, 0), S.WHITE),
        ('FONTNAME', (0, 0), (-1, 0), S.FONTS['body_bold']),
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
        ('GRID', (0, 0), (-1, -1), S.TABLE_BORDER_WIDTH, S.TABLE_BORDER),
        ('LEFTPADDING', (0, 0), (-1, -1), 3),
        ('RIGHTPADDING', (0, 0), (-1, -1), 3),
        ('TOPPADDING', (0, 0), (-1, -1), 3),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 3),
        ('BACKGROUND', (0, 1), (-1, -1), S.SURF),
    ]
    for col in left_cols:
        commands.append(('ALIGN', (col, 1), (col, -1), 'LEFT'))
    table.setStyle(TableStyle(commands))
    return table


def overview_statistics_section(
    stats,
    styles: dict,
    *,
    note: str = '',
    marker: Optional[Marker] = None,
    available_width: Optional[float] = None,
) -> List:
    """Firm-grouped overview tables in the shared report style."""
    from reports.data_processors import OverviewStats

    if not isinstance(stats, OverviewStats):
        stats = OverviewStats()
    width = available_width if available_width is not None else available_content_width()
    story: List = []
    if marker is not None:
        story.append(marker)
    story.append(_p('Overview Statistics', 'section_title', styles))
    story.append(Spacer(1, 3 * mm))

    header = [
        _p('Patents', 'table_header', styles),
        _p('With products', 'table_header', styles),
        _p('Patent findings only', 'table_header', styles),
        _p('No findings', 'table_header', styles),
        _p('Product hits', 'table_header', styles),
        _p('Patent hits', 'table_header', styles),
        _p('Best product score', 'table_header', styles),
    ]
    totals = [
        _overview_cell(str(stats.patent_count), styles),
        _overview_cell(str(stats.patents_with_products), styles),
        _overview_cell(str(stats.patents_with_patent_findings_only), styles),
        _overview_cell(str(stats.patents_without_findings), styles),
        _overview_cell(str(stats.product_hits), styles),
        _overview_cell(str(stats.patent_hits), styles),
        _overview_cell(_pct(stats.best_product_score), styles, score=stats.best_product_score),
    ]
    story.append(_overview_table(
        [header, totals],
        [width * part for part in (0.12, 0.14, 0.18, 0.13, 0.13, 0.13, 0.17)],
    ))
    story.append(Spacer(1, 3 * mm))

    high_pct = int(round(S.MATCH_TICK_THRESHOLD * 100))
    medium_pct = int(round(S.REPORT_MIN_SIMILARITY * 100))
    story.append(_p('Product Similarity', 'section_title', styles))
    story.append(Spacer(1, 2 * mm))
    band_header = [
        _p('High', 'table_header', styles),
        _p('Medium', 'table_header', styles),
        _p('Low', 'table_header', styles),
        _p('No product findings', 'table_header', styles),
    ]
    band_totals = [
        _overview_cell(str(stats.patents_high_similarity), styles),
        _overview_cell(str(stats.patents_medium_similarity), styles),
        _overview_cell(str(stats.patents_low_similarity), styles),
        _overview_cell(str(stats.patents_without_product_findings), styles),
    ]
    story.append(_overview_table(
        [band_header, band_totals],
        [width * part for part in (0.22, 0.22, 0.22, 0.34)],
    ))
    story.append(Spacer(1, 2 * mm))
    story.append(_p(
        f'Grading uses each patent\'s best product score. '
        f'High is {high_pct}% and above. '
        f'Medium is {medium_pct}% to just under {high_pct}%. '
        f'Low is below {medium_pct}%. '
        f'No product findings means the patent has no stored product hit.',
        'body',
        styles,
    ))
    story.append(Spacer(1, 3 * mm))

    story.append(_p('Firms', 'section_title', styles))
    firm_header = [
        _p('Firm', 'table_header', styles),
        _p('Patents', 'table_header', styles),
        _p('With products', 'table_header', styles),
        _p('Products found', 'table_header', styles),
        _p('Best product score', 'table_header', styles),
        _p('No findings', 'table_header', styles),
    ]
    firm_rows = [firm_header]
    for block in stats.firms:
        firm_rows.append([
            _overview_cell(block.firm, styles, left=True),
            _overview_cell(str(block.patent_count), styles),
            _overview_cell(str(block.patents_with_products), styles),
            _overview_cell(str(block.product_count), styles),
            _overview_cell(_pct(block.best_product_score), styles, score=block.best_product_score),
            _overview_cell(str(block.patents_without_findings), styles),
        ])
    if len(firm_rows) == 1:
        firm_rows.append([_overview_cell('—', styles)] * 6)
    story.append(_overview_table(
        firm_rows,
        [width * part for part in (0.34, 0.12, 0.14, 0.14, 0.14, 0.12)],
        left_cols=(0,),
    ))

    patent_header = [
        _p('Patent', 'table_header', styles),
        _p('Title', 'table_header', styles),
        _p('Owner', 'table_header', styles),
        _p('Products', 'table_header', styles),
        _p('Best product score', 'table_header', styles),
        _p('Patent findings', 'table_header', styles),
    ]
    patent_widths = [width * part for part in (0.18, 0.30, 0.22, 0.10, 0.10, 0.10)]
    for block in stats.firms:
        story.append(Spacer(1, 3 * mm))
        story.append(_p(block.firm, 'section_title', styles))
        rows = [patent_header]
        for row in block.patents:
            rows.append([
                _overview_cell(row.patent_id, styles),
                _overview_cell(_one_line_title(row.title, patent_widths[1]), styles, left=True),
                _overview_cell(row.owner, styles, left=True),
                _overview_cell(str(row.product_count), styles),
                _overview_cell(_pct(row.best_product_score), styles, score=row.best_product_score),
                _overview_cell(str(row.patent_finding_count), styles),
            ])
        story.append(_overview_table(rows, patent_widths, left_cols=(1, 2)))

    if note:
        story.append(Spacer(1, 3 * mm))
        story.append(_p(note, 'body', styles))
    return story


def available_content_width(pagesize=S.PAGE_PORTRAIT) -> float:
    w, _ = pagesize
    return w - S.MARGIN_LEFT - S.MARGIN_RIGHT


def patent_cover_section(patent: PatentInfo, styles: dict) -> List:
    """Cover-style opening with reference patent identity and details (no keywords/search limits)."""
    return patent_info_section(patent, styles)
