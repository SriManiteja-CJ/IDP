from copy import deepcopy
from pathlib import Path

import pymupdf
from docx import Document
from docx.enum.text import WD_BREAK
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from xml.sax.saxutils import escape

from generate_service_reference_docs import (
    OUTPUT_ROOT,
    add_service_document,
    configure_document,
    read_other_department,
    safe_filename,
)


REQUESTED = [
    "BCC01", "BD01", "BP01", "BPSCR01", "CC", "CR", "IFP01", "IFSCR01",
    "ST01", "EA01", "RCC01", "RCC02", "RCCM01-C", "RCCM02-C",
    "RCCMO2-M", "SRE-21", "SRV-21", "SRV-22", "SRV-30", "SRV-31",
    "SRE-024", "ABP01", "ECO-AMEND", "ECO-CANCEL", "ECO-IA", "ECO-ISSUE",
    "ECO-PMT-ADDACT", "ECO-RENT", "SR-TAD-3", "SR-TAD-6", "SR-TAD-9",
    "SR-TAD-24", "ECO-RTN", "ECO-IBDAA",
]

ALIASES = {
    "RCCMO2-M": "RCCM02-M",
    "SRV-21": "SRV_21",
    "SRV-22": "SRV_22",
    "SRV-30": "SRV_30",
    "SRV-31": "SRV_31",
    "SR-TAD-3": "SR_TAD_3",
    "SR-TAD-6": "SR_TAD_6",
    "SR-TAD-9": "SR_TAD_9",
    "SR-TAD-24": "SR_TAD_24",
}


def normalized(value):
    return ALIASES.get(value, value)


def find_service_file(service_id):
    normalized_id = normalized(service_id)
    folders = ("Municipality", "Tourism", "Economic")
    for folder in folders:
        for path in (OUTPUT_ROOT / folder).glob("*.docx"):
            if path.name == "00_Service_Index.docx":
                continue
            stem = path.name
            if stem.startswith(normalized_id + "_") or normalized_id in stem:
                return path
    return None


def append_body(destination, source_path):
    source = Document(source_path)
    for child in source.element.body.iterchildren():
        if child.tag.endswith("sectPr"):
            continue
        destination.element.body.insert_element_before(deepcopy(child), "w:sectPr")


def create_selected_docx():
    combined = Document()
    configure_document(combined)
    combined.add_heading("UAQ IDP Selected Service Reference Documentation", 0)
    combined.add_paragraph(
        "Selected services requested for the consolidated reference document. "
        "Requested IDs normalized to source IDs are identified below."
    )

    corrections = sorted(
        (requested, normalized(requested))
        for requested in REQUESTED
        if requested != normalized(requested)
    )
    if corrections:
        combined.add_heading("Requested-ID Normalization", 1)
        for requested, source_id in corrections:
            combined.add_paragraph(f"{requested} -> {source_id}")

    collection = read_other_department("Municipality")
    generated_folder = OUTPUT_ROOT / "_Selected_Source_Docs"
    generated_folder.mkdir(parents=True, exist_ok=True)
    missing_source_ids = []

    for service_id in REQUESTED:
        source_id = normalized(service_id)
        source_file = find_service_file(service_id)
        if source_file is None and source_id in collection:
            source_file = generated_folder / (
                safe_filename(f"{source_id}_{collection[source_id]['name']}") + ".docx"
            )
            if not source_file.exists():
                add_service_document(generated_folder, "Municipality", collection[source_id])
        if source_file is None:
            missing_source_ids.append(service_id)
            continue
        if len(combined.element.body.xpath("./w:p | ./w:tbl")) > 1:
            paragraph = combined.add_paragraph()
            paragraph.add_run().add_break(WD_BREAK.PAGE)
        append_body(combined, source_file)

    output = OUTPUT_ROOT / "UAQ_IDP_Selected_Service_Reference_Documentation.docx"
    combined.save(output)
    return output, missing_source_ids, corrections


def create_pdf(docx_path):
    source = Document(docx_path)
    pdf_path = OUTPUT_ROOT / "UAQ_IDP_Selected_Service_Reference_Documentation.pdf"
    styles = getSampleStyleSheet()
    normal = ParagraphStyle("SelectedNormal", parent=styles["BodyText"], fontName="Helvetica", fontSize=7.5, leading=9.5, spaceAfter=4)
    title = ParagraphStyle("SelectedTitle", parent=styles["Title"], fontName="Helvetica-Bold", fontSize=16, alignment=TA_CENTER)
    heading = ParagraphStyle("SelectedHeading", parent=styles["Heading2"], fontName="Helvetica-Bold", fontSize=10, leading=12, spaceBefore=6, spaceAfter=4)
    table_text = ParagraphStyle("SelectedTable", parent=normal, fontSize=6.5, leading=8)

    def para(text, style=normal):
        return Paragraph(escape(text).replace("\n", "<br/>"), style)

    story = []
    for child in source.element.body.iterchildren():
        if child.tag.endswith("sectPr"):
            continue
        if child.tag.endswith("p"):
            matches = [paragraph for paragraph in source.paragraphs if paragraph._p is child]
            if not matches:
                continue
            paragraph = matches[0]
            text = paragraph.text.strip()
            if not text:
                story.append(Spacer(1, 1))
                continue
            if paragraph.style and paragraph.style.name == "Title":
                story.append(para(text, title))
            elif paragraph.style and paragraph.style.name.startswith("Heading"):
                story.append(para(text, heading))
            else:
                story.append(para(text))
            if child.xpath(".//w:br[@w:type='page']"):
                story.append(PageBreak())
        elif child.tag.endswith("tbl"):
            for docx_table in source.tables:
                if docx_table._tbl is child:
                    data = [[para(cell.text, table_text) for cell in row.cells] for row in docx_table.rows]
                    if data:
                        width = 10.2 * inch
                        story.append(Table(
                            data,
                            colWidths=[width * fraction for fraction in (0.10, 0.17, 0.24, 0.25, 0.24)],
                            repeatRows=1,
                            style=TableStyle([
                                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#D9EAF7")),
                                ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
                                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                                ("LEFTPADDING", (0, 0), (-1, -1), 4),
                                ("RIGHTPADDING", (0, 0), (-1, -1), 4),
                                ("TOPPADDING", (0, 0), (-1, -1), 3),
                                ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                            ]),
                        ))
                        story.append(Spacer(1, 6))
                    break

    def footer(canvas, doc):
        canvas.saveState()
        canvas.setFont("Helvetica", 7)
        canvas.setFillColor(colors.grey)
        canvas.drawCentredString(landscape(A4)[0] / 2, 0.25 * inch, f"UAQ IDP | Selected Services | Page {doc.page}")
        canvas.restoreState()

    pdf = SimpleDocTemplate(str(pdf_path), pagesize=landscape(A4), leftMargin=0.35 * inch, rightMargin=0.35 * inch, topMargin=0.35 * inch, bottomMargin=0.35 * inch, title="UAQ IDP Selected Service Reference Documentation")
    pdf.build(story, onFirstPage=footer, onLaterPages=footer)
    return pdf_path


def main():
    output, missing, corrections = create_selected_docx()
    pdf = create_pdf(output)
    print(f"DOCX: {output}")
    print(f"PDF: {pdf}")
    print(f"Missing IDs: {missing or 'None'}")
    print(f"Normalized IDs: {len(corrections)}")


if __name__ == "__main__":
    main()
