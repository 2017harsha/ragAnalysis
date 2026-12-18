"""Render the RAG configuration report as a PDF, in memory, with ReportLab."""
from __future__ import annotations

import io
from dataclasses import dataclass, field
from datetime import datetime, timezone
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

PRIMARY = colors.HexColor("#3B4CCA")
MUTED = colors.HexColor("#4B5563")
LINE = colors.HexColor("#E5E7EB")


@dataclass
class ReportModel:
    """Everything the PDF may show. It has no field for API keys on purpose."""
    report_id: str
    generated_at: datetime
    username: str
    email: str
    session_started: datetime
    identity_note: str
    document: dict
    summary: str
    key_topics: list[str]
    entities: list[str]
    config_rows: list[tuple[str, str]]
    config_note: str
    qa: list[dict] = field(default_factory=list)
    metrics: dict = field(default_factory=dict)
    recommendation: str = ""


def _fmt_dt(d: datetime) -> str:
    return d.astimezone(timezone.utc).strftime("%d %b %Y, %H:%M UTC")


def render(model: ReportModel) -> bytes:
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm,
                            topMargin=16 * mm, bottomMargin=16 * mm,
                            title="RAG Configuration Report", author=model.username)
    ss = getSampleStyleSheet()
    h1 = ParagraphStyle("h1", parent=ss["Title"], alignment=0, fontSize=20, leading=24, spaceAfter=2)
    h2 = ParagraphStyle("h2", parent=ss["Heading4"], textColor=PRIMARY, fontSize=9.5, spaceBefore=12,
                        spaceAfter=4, leading=12)
    body = ParagraphStyle("body", parent=ss["BodyText"], fontSize=9.5, leading=13.5)
    small = ParagraphStyle("small", parent=body, fontSize=8.5, leading=11.5, textColor=MUTED)
    cell = ParagraphStyle("cell", parent=body, fontSize=8.5, leading=11)

    def P(text: str, style=body) -> Paragraph:
        return Paragraph(escape(text).replace("\n", "<br/>"), style)

    story = [
        P("RAG Configuration Report", h1),
        P(f"{model.document.get('filename', '')}  ·  Report ID {model.report_id}  ·  "
          f"{_fmt_dt(model.generated_at)}", small),
        Spacer(1, 6),
    ]

    story.append(P("PREPARED BY", h2))
    story.append(P(f"{model.username}\n{model.email}\n{model.identity_note} · session started "
                   f"{_fmt_dt(model.session_started)}"))

    d = model.document
    story.append(P("DOCUMENT", h2))
    story.append(P(f"{d.get('filename')} · {d.get('size_kb')} KB · {d.get('pages')} pages · "
                   f"{d.get('word_count'):,} words · {d.get('chunk_count')} chunks\n"
                   f"Uploaded {d.get('uploaded')}"))

    story.append(P("AI-GENERATED SUMMARY", h2))
    story.append(P(model.summary or "No summary was generated."))
    if model.key_topics:
        story.append(Spacer(1, 4))
        story.append(P("Key topics: " + ", ".join(model.key_topics), small))
    if model.entities:
        story.append(P("Notable entities: " + ", ".join(model.entities), small))

    story.append(P("CONFIGURATION TESTED", h2))
    rows = [[Paragraph("<b>Parameter</b>", cell), Paragraph("<b>Value</b>", cell)]]
    rows += [[Paragraph(escape(k), cell), Paragraph(escape(v), cell)] for k, v in model.config_rows]
    t = Table(rows, colWidths=[55 * mm, 119 * mm], repeatRows=1)
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#EEF0FB")),
        ("GRID", (0, 0), (-1, -1), 0.5, LINE),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))
    story.append(t)
    if model.config_note:
        story.append(Spacer(1, 3))
        story.append(P(model.config_note, small))

    m = model.metrics
    story.append(P("METRICS", h2))
    mt = Table([[Paragraph(f"<font size=7.5 color='#4B5563'>{escape(k)}</font><br/><b>{escape(v)}</b>", cell)
                 for k, v in m.items()]], colWidths=[174 * mm / max(1, len(m))] * max(1, len(m)))
    mt.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 0.5, LINE), ("INNERGRID", (0, 0), (-1, -1), 0.5, LINE),
                            ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5)]))
    story.append(mt)

    story.append(P(f"TEST EVIDENCE ({len(model.qa)} Q&A PAIRS)", h2))
    if not model.qa:
        story.append(P("No questions were included.", small))
    for i, qa in enumerate(model.qa, 1):
        block = [P(f"Q{i}. {qa['question']}", ParagraphStyle("q", parent=body, fontName="Helvetica-Bold")),
                 P(qa["answer"])]
        if qa.get("sources"):
            src = "; ".join(f"p.{s['page']} (score {s['score']:.2f})" for s in qa["sources"])
            block.append(P("Sources: " + src, small))
        block.append(P(qa["meta"], small))
        block.append(Spacer(1, 6))
        story.append(KeepTogether(block))

    if model.recommendation:
        story.append(P("RECOMMENDATION", h2))
        story.append(P(model.recommendation))

    story.append(Spacer(1, 10))
    story.append(P("Generated by RAG Parameter Lab. API keys are never included in this report. "
                   "The app keeps no copy of this file or of the session data.", small))

    def on_page(canvas, _doc):
        canvas.saveState()
        canvas.setFont("Helvetica", 7.5)
        canvas.setFillColor(MUTED)
        canvas.drawString(18 * mm, 10 * mm, f"RAG Parameter Lab · {model.report_id}")
        canvas.drawRightString(A4[0] - 18 * mm, 10 * mm, f"Page {canvas.getPageNumber()}")
        canvas.restoreState()

    doc.build(story, onFirstPage=on_page, onLaterPages=on_page)
    return buf.getvalue()
