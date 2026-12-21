from html import escape
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen import canvas
from reportlab.platypus import (
    KeepTogether,
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)


SOURCE = Path(r"C:\Users\DELL\Desktop\Cloudjune\uaq-idp\docs\Software_Architecture_Document.md")
TARGET = Path(r"C:\Users\DELL\Desktop\Cloudjune\uaq-idp\docs\UAQ_IDP_Software_Architecture_Document.pdf")


class ArchitectureCanvas(canvas.Canvas):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.saved_states = []

    def showPage(self):
        self.saved_states.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        page_count = len(self.saved_states)
        for state in self.saved_states:
            self.__dict__.update(state)
            self.draw_page_chrome(page_count)
            super().showPage()
        super().save()

    def draw_page_chrome(self, page_count):
        if self._pageNumber == 1:
            return
        self.saveState()
        navy = colors.HexColor("#17365D")
        slate = colors.HexColor("#64748B")
        self.setStrokeColor(colors.HexColor("#CBD5E1"))
        self.setLineWidth(0.5)
        self.line(54, 792, 541, 792)
        self.line(54, 48, 541, 48)
        self.setFont("Helvetica", 8)
        self.setFillColor(navy)
        self.drawString(54, 806, "UAQ IDP | Software Architecture Document")
        self.setFillColor(slate)
        self.drawRightString(541, 806, "INTERNAL - TECHNICAL")
        self.drawString(54, 34, "Version 1.0 | 26 November 2026")
        self.drawRightString(541, 34, f"Page {self._pageNumber} of {page_count}")
        self.restoreState()


def inline(text):
    text = escape(text)
    text = text.replace("**", "")
    text = text.replace("`", "")
    return text


def build():
    doc = SimpleDocTemplate(
        str(TARGET),
        pagesize=A4,
        leftMargin=54,
        rightMargin=54,
        topMargin=60,
        bottomMargin=54,
        title="UAQ Intelligent Document Processing - Software Architecture Document",
        author="Copilot SDK in VS Code",
        subject="Repository-derived enterprise architecture baseline",
    )
    styles = getSampleStyleSheet()
    navy = colors.HexColor("#17365D")
    slate = colors.HexColor("#334155")
    blue = colors.HexColor("#244062")

    title = ParagraphStyle(
        "SADTitle", parent=styles["Title"], fontName="Helvetica-Bold",
        fontSize=25, leading=30, textColor=navy, alignment=TA_CENTER,
        spaceAfter=18,
    )
    subtitle = ParagraphStyle(
        "SADSubtitle", parent=styles["Normal"], fontName="Helvetica",
        fontSize=13, leading=18, textColor=blue, alignment=TA_CENTER,
    )
    h1 = ParagraphStyle(
        "SADH1", parent=styles["Heading1"], fontName="Helvetica-Bold",
        fontSize=16, leading=20, textColor=navy, spaceBefore=16, spaceAfter=8,
        keepWithNext=True,
    )
    h2 = ParagraphStyle(
        "SADH2", parent=styles["Heading2"], fontName="Helvetica-Bold",
        fontSize=12.5, leading=16, textColor=blue, spaceBefore=11, spaceAfter=6,
        keepWithNext=True,
    )
    h3 = ParagraphStyle(
        "SADH3", parent=styles["Heading3"], fontName="Helvetica-Bold",
        fontSize=10.5, leading=14, textColor=colors.HexColor("#365F91"),
        spaceBefore=8, spaceAfter=4, keepWithNext=True,
    )
    body = ParagraphStyle(
        "SADBody", parent=styles["BodyText"], fontName="Helvetica",
        fontSize=8.8, leading=12.5, textColor=slate, spaceAfter=5,
        alignment=4,
    )
    bullet = ParagraphStyle(
        "SADBullet", parent=body, leftIndent=14, firstLineIndent=-7,
        bulletIndent=3, spaceAfter=3,
    )
    code = ParagraphStyle(
        "SADCode", parent=styles["Code"], fontName="Courier",
        fontSize=6.8, leading=8.8, textColor=colors.HexColor("#1E293B"),
        leftIndent=8, rightIndent=8, spaceBefore=4, spaceAfter=6,
        backColor=colors.HexColor("#F1F5F9"),
        borderColor=colors.HexColor("#CBD5E1"),
        borderWidth=0.5, borderPadding=6,
    )
    table_header = ParagraphStyle(
        "TableHeader", parent=styles["Normal"], fontName="Helvetica-Bold",
        fontSize=7.2, leading=9, textColor=colors.white,
    )
    table_cell = ParagraphStyle(
        "TableCell", parent=styles["Normal"], fontName="Helvetica",
        fontSize=6.8, leading=8.8, textColor=colors.HexColor("#1E293B"),
    )

    story = []
    story.append(Spacer(1, 1.35 * inch))
    story.append(Paragraph("UAQ Intelligent Document Processing", title))
    story.append(Paragraph("Software Architecture Document", title))
    story.append(Spacer(1, 0.35 * inch))
    story.append(Paragraph("Digital Umm Al Quwain", subtitle))
    story.append(Spacer(1, 1.15 * inch))
    story.append(Paragraph("<b>Version:</b> 1.0", ParagraphStyle(
        "Meta", parent=subtitle, fontSize=10,
    )))
    story.append(Paragraph("<b>Preparation date:</b> 26 November 2026", ParagraphStyle(
        "MetaDate", parent=subtitle, fontSize=10,
    )))
    story.append(Paragraph("<b>Classification:</b> Internal - Technical", ParagraphStyle(
        "MetaClass", parent=subtitle, fontSize=10,
    )))
    story.append(PageBreak())

    story.append(Paragraph("Table of Contents", h1))
    toc = [
        "1. Executive Summary",
        "2. System Context and Stakeholders",
        "3. Logical and Component Architecture",
        "4. Complete End-to-End Workflow",
        "5. Frontend and Applicant Journey",
        "6. Backend Processing",
        "7. Document Processing",
        "8. Business Rules and Decision Making",
        "9. Application Lifecycle and Statuses",
        "10. Data and Database Architecture",
        "11. API and Integration Architecture",
        "12. Security Architecture",
        "13. Exception Handling and Failure Scenarios",
        "14. Deployment and Infrastructure",
        "15. Source-to-Architecture Mapping",
        "16. Cross-Cutting Services and Observability",
        "17. Architectural Observations and Gaps",
        "18. Master Workflow Summary",
        "Appendix A - Glossary",
        "Appendix B - Primary References",
    ]
    for item in toc:
        story.append(Paragraph(item, body))
    story.append(PageBreak())

    lines = SOURCE.read_text(encoding="utf-8").splitlines()
    i = 0
    in_mermaid = False
    mermaid_lines = []
    in_table = False
    table_rows = []

    def flush_table():
        nonlocal table_rows
        if not table_rows:
            return
        rows = table_rows
        cols = max(len(row) for row in rows)
        data = []
        for ridx, row in enumerate(rows):
            if ridx == 1 and set(row) == {"---"}:
                continue
            style = table_header if ridx == 0 else table_cell
            data.append([
                Paragraph(inline(row[c] if c < len(row) else ""), style)
                for c in range(cols)
            ])
        if not data:
            table_rows = []
            return
        usable = 487
        widths = [usable / cols] * cols
        table = Table(data, colWidths=widths, repeatRows=1, hAlign="LEFT")
        table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), navy),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("GRID", (0, 0), (-1, -1), 0.45, colors.HexColor("#CBD5E1")),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1),
             [colors.white, colors.HexColor("#F8FAFC")]),
            ("LEFTPADDING", (0, 0), (-1, -1), 5),
            ("RIGHTPADDING", (0, 0), (-1, -1), 5),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ]))
        story.append(table)
        story.append(Spacer(1, 6))
        table_rows = []

    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        i += 1

        if stripped.startswith("```mermaid"):
            in_mermaid = True
            mermaid_lines = []
            continue
        if in_mermaid:
            if stripped == "```":
                in_mermaid = False
                heading = Paragraph("Architecture Diagram", h3)
                diagram_lines = mermaid_lines[:18]
                source_text = "<br/>".join(escape(x) for x in diagram_lines)
                diagram = Paragraph(
                    "<b>Mermaid diagram definition</b><br/><font name='Courier' size='6.4'>" +
                    source_text + "</font>",
                    code,
                )
                story.append(KeepTogether([heading, diagram]))
                mermaid_lines = []
            else:
                mermaid_lines.append(stripped)
            continue

        if stripped.startswith("|") and stripped.endswith("|"):
            row = [cell.strip() for cell in stripped.strip("|").split("|")]
            if not in_table:
                in_table = True
                table_rows = []
            table_rows.append(row)
            continue
        if in_table:
            flush_table()
            in_table = False

        if not stripped or stripped == "---":
            continue
        if stripped.startswith("# ") or stripped.startswith("## ") or stripped.startswith("### ") or stripped.startswith("#### "):
            if stripped.startswith("# "):
                continue
            level = 1 if stripped.startswith("## ") else 2 if stripped.startswith("### ") else 3
            text = stripped.lstrip("# ").strip()
            if level == 1:
                story.append(Paragraph(inline(text), h1))
            elif level == 2:
                story.append(Paragraph(inline(text), h2))
            else:
                story.append(Paragraph(inline(text), h3))
        elif stripped.startswith("- "):
            story.append(Paragraph(inline(stripped[2:].strip()), bullet, bulletText="•"))
        elif stripped.startswith("```"):
            continue
        else:
            story.append(Paragraph(inline(stripped), body))

    if in_table:
        flush_table()

    doc.build(story, canvasmaker=ArchitectureCanvas)
    print(TARGET)


if __name__ == "__main__":
    build()
