from pathlib import Path
import re

import openpyxl
from copy import deepcopy
from docx import Document
from docx.enum.section import WD_ORIENT
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor
from docx.enum.text import WD_BREAK
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import landscape, A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import (
    KeepTogether,
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)
from xml.sax.saxutils import escape


ROOT = Path(__file__).resolve().parents[1]
OUTPUT_ROOT = ROOT / "RefDoc"
MUNICIPALITY_XLSX = Path(r"C:\Users\DELL\Downloads\ListOfServiceWithAttachment.xlsx")
COLLECTION_XLSX = Path(
    r"C:\Users\DELL\Desktop\Cloudjune\Project Docs -IDP\Docs by Copilot"
    r"\Service_Document_Requirements_Collection.xlsx"
)


def safe_filename(value: str) -> str:
    value = re.sub(r"[<>:\"/\\|?*]", "-", value)
    value = re.sub(r"\s+", "_", value.strip())
    return value[:120]


def set_cell_text(cell, text: str, bold: bool = False):
    cell.text = ""
    paragraph = cell.paragraphs[0]
    paragraph.paragraph_format.space_after = Pt(0)
    for index, part in enumerate(str(text).splitlines() or [""]):
        if index:
            paragraph.add_run().add_break()
        run = paragraph.add_run(part if part else " ")
        run.bold = bold
        run.font.name = "Aptos"
        run.font.size = Pt(8)


def shade_cell(cell, fill: str):
    tc_pr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:fill"), fill)
    tc_pr.append(shd)


def set_repeat_table_header(row):
    tr_pr = row._tr.get_or_add_trPr()
    tbl_header = OxmlElement("w:tblHeader")
    tbl_header.set(qn("w:val"), "true")
    tr_pr.append(tbl_header)


def prevent_row_split(row):
    tr_pr = row._tr.get_or_add_trPr()
    cant_split = OxmlElement("w:cantSplit")
    tr_pr.append(cant_split)


def set_cell_margins(cell, top=80, start=80, bottom=80, end=80):
    tc = cell._tc
    tc_pr = tc.get_or_add_tcPr()
    tc_mar = tc_pr.first_child_found_in("w:tcMar")
    if tc_mar is None:
        tc_mar = OxmlElement("w:tcMar")
        tc_pr.append(tc_mar)
    for margin, value in (
        ("top", top),
        ("start", start),
        ("bottom", bottom),
        ("end", end),
    ):
        node = tc_mar.find(qn(f"w:{margin}"))
        if node is None:
            node = OxmlElement(f"w:{margin}")
            tc_mar.append(node)
        node.set(qn("w:w"), str(value))
        node.set(qn("w:type"), "dxa")


def read_municipality():
    workbook = openpyxl.load_workbook(MUNICIPALITY_XLSX, read_only=True, data_only=True)
    sheet = workbook["UAQ MD AI SERVICES"]
    rows = sheet.iter_rows(min_row=2, values_only=True)
    headers = [cell.value for cell in sheet[1]]
    services = {}
    for values in rows:
        row = dict(zip(headers, values))
        service_id = str(row["SERVICE_CODE"] or "").strip()
        service_name = str(row["SERVICE_NAME_EN"] or "").strip()
        if not service_id or not service_name:
            continue
        service = services.setdefault(
            service_id,
            {
                "id": service_id,
                "name": service_name,
                "documents": [],
            },
        )
        formats = str(row["SUPPORTED_FORMATS"] or "").strip() or "Not found in the available source material"
        max_size = row["MAX_SIZE_MB"]
        required = str(row["IS_REQUIRED"] or "").strip()
        document = str(row["ATTACHMENT_NAME_EN"] or "").strip() or "Not found in the available source material"
        service["documents"].append(
            {
                "name": document,
                "key": str(row["ATTACHMENT_FIELD_KEY"] or "").strip(),
                "required": required,
                "formats": formats,
                "max_size": max_size,
            }
        )
    workbook.close()
    return services


def read_other_department(sheet_name):
    workbook = openpyxl.load_workbook(COLLECTION_XLSX, read_only=True, data_only=True)
    sheet = workbook[sheet_name]
    services = {}
    headers = [str(cell.value).strip() for cell in sheet[1]]
    for values in sheet.iter_rows(min_row=2, values_only=True):
        row = dict(zip(headers, values))
        service_id = str(row.get("Service Id") or "").strip()
        service_name = str(row.get("Service Name") or "").strip()
        required_text = str(row.get("Documents Required") or "").strip()
        if not service_id or not service_name:
            continue
        documents = []
        if required_text:
            documents = [
                {"name": line.strip(), "key": "", "required": "", "formats": "", "max_size": ""}
                for line in required_text.splitlines()
                if line.strip()
            ]
        services[service_id] = {
            "id": service_id,
            "name": service_name,
            "documents": documents,
        }
    workbook.close()
    return services


def required_documents(document_list):
    if not document_list:
        return "Not found in the available source material"
    lines = []
    for document in document_list:
        line = document["name"]
        details = []
        if document.get("required"):
            details.append(f"required: {document['required']}")
        if document.get("formats"):
            details.append(f"formats: {document['formats']}")
        if document.get("max_size"):
            details.append(f"maximum size: {document['max_size']} MB")
        if details:
            line += f" ({'; '.join(details)})"
        lines.append(line)
    return "\n".join(f"- {line}" for line in lines)


def business_rules(document_list):
    if not document_list:
        return "Not found in the available source material"
    rules = []
    conditional_documents = [d["name"] for d in document_list if "(Conditional:" in d["name"] or "(Alternative:" in d["name"]]
    mandatory_documents = [
        d["name"].split(" (", 1)[0]
        for d in document_list
        if "(Conditional:" not in d["name"] and "(Alternative:" not in d["name"]
    ]
    if mandatory_documents:
        rules.append("All documents listed as unconditional are mandatory for the applicable service submission.")
    if conditional_documents:
        rules.extend(f"Conditional or alternative requirement: {item}" for item in conditional_documents)
    unknown_formats = any(
        not d.get("formats") or "Not found" in str(d.get("formats"))
        for d in document_list
    )
    if unknown_formats:
        rules.append("Supported file formats: Not found in the available source material")
    return "\n".join(f"- {rule}" for rule in rules)


def validation_process(document_list):
    if not document_list:
        return "Not found in the available source material"
    checks = ["Verify that every applicable mandatory document is present."]
    format_limits = []
    for document in document_list:
        if document.get("formats") and document.get("formats") != "Not found in the available source material":
            format_limits.append(
                f"{document['name']}: allowed formats {document['formats']}"
                + (
                    f"; maximum {document['max_size']} MB"
                    if document.get("max_size")
                    else ""
                )
            )
    if format_limits:
        checks.append("Apply the source-defined document checks:\n" + "\n".join(f"- {item}" for item in format_limits))
    else:
        checks.append("Supported formats and maximum sizes: Not found in the available source material")
    checks.append("Verify conditional applicability against the documented service conditions before marking a document complete.")
    return "\n".join(f"- {check}" for check in checks)


def configure_document(document):
    section = document.sections[0]
    section.orientation = WD_ORIENT.LANDSCAPE
    section.page_width = Inches(11.7)
    section.page_height = Inches(8.3)
    section.top_margin = Inches(0.55)
    section.bottom_margin = Inches(0.55)
    section.left_margin = Inches(0.55)
    section.right_margin = Inches(0.55)
    section.header_distance = Inches(0.25)
    section.footer_distance = Inches(0.25)
    styles = document.styles
    styles["Normal"].font.name = "Aptos"
    styles["Normal"].font.size = Pt(9)
    styles["Normal"].paragraph_format.space_after = Pt(3)
    for style_name in ("Title", "Heading 1", "Heading 2"):
        styles[style_name].font.name = "Aptos Display"
        styles[style_name].font.color.rgb = RGBColor(31, 78, 121)
    styles["Heading 1"].font.size = Pt(15)
    styles["Heading 2"].font.size = Pt(12)

    footer = section.footer.paragraphs[0]
    footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = footer.add_run("UAQ IDP | Reference Service Documentation | ")
    run.font.size = Pt(8)
    run.font.color.rgb = RGBColor(100, 100, 100)
    field = OxmlElement("w:fldSimple")
    field.set(qn("w:instr"), "PAGE")
    footer._p.append(field)


def add_service_document(folder, department, service):
    document = Document()
    configure_document(document)
    title = document.add_paragraph()
    title.style = document.styles["Title"]
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    title.add_run(service["name"])

    department_line = document.add_paragraph()
    department_line.alignment = WD_ALIGN_PARAGRAPH.CENTER
    department_line.add_run(f"{department} Department").bold = True

    document.add_heading("Service Definition", level=1)
    document.add_paragraph(
        f"{service['name']} is a {department.lower()} service for which applicants submit the source-defined information and supporting documents."
    )

    document.add_heading("Purpose of the Service", level=1)
    document.add_paragraph(
        f"The service enables the applicant to initiate or complete the {service['name']} request through the applicable departmental process."
    )

    document.add_heading("Use Case", level=1)
    document.add_paragraph(
        f"An applicant identifies the need for {service['name']}, prepares the applicable documents listed in the consolidated table, and submits the request through the service channel for departmental processing. "
        "The applicable business conditions are checked and the submitted documents are verified. No approval, rejection, or additional-processing outcome is asserted beyond the source material."
    )

    document.add_heading("Consolidated Service Information", level=1)
    table = document.add_table(rows=2, cols=5)
    table.style = "Table Grid"
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    widths = [1.15, 2.15, 3.05, 2.65, 2.65]
    headers = [
        "Service ID",
        "Service Name",
        "Solution / Required Documents",
        "Business Rules",
        "Validation Process",
    ]
    for index, header in enumerate(headers):
        cell = table.rows[0].cells[index]
        cell.width = Inches(widths[index])
        shade_cell(cell, "D9EAF7")
        set_cell_text(cell, header, bold=True)
        set_cell_margins(cell)
    set_repeat_table_header(table.rows[0])
    values = [
        service["id"],
        service["name"],
        required_documents(service["documents"]),
        business_rules(service["documents"]),
        validation_process(service["documents"]),
    ]
    for index, value in enumerate(values):
        cell = table.rows[1].cells[index]
        cell.width = Inches(widths[index])
        cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.TOP
        set_cell_text(cell, value)
        set_cell_margins(cell)
    prevent_row_split(table.rows[1])

    output_name = safe_filename(f"{service['id']}_{service['name']}") + ".docx"
    document.save(folder / output_name)
    return output_name


def write_index(folder, department, services, sources):
    document = Document()
    configure_document(document)
    document.add_heading(f"{department} Reference Services", level=0)
    document.add_paragraph(
        f"Department index generated from authoritative source mappings: {', '.join(sources)}."
    )
    table = document.add_table(rows=1, cols=3)
    table.style = "Table Grid"
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    for index, header in enumerate(("Service ID", "Service Name", "Reference Document")):
        shade_cell(table.rows[0].cells[index], "D9EAF7")
        set_cell_text(table.rows[0].cells[index], header, bold=True)
    set_repeat_table_header(table.rows[0])
    for service_id in sorted(services, key=lambda value: str(value)):
        service = services[service_id]
        filename = safe_filename(f"{service['id']}_{service['name']}") + ".docx"
        row = table.add_row()
        for index, value in enumerate((service["id"], service["name"], filename)):
            set_cell_text(row.cells[index], value)
        prevent_row_split(row)
    document.save(folder / "00_Service_Index.docx")


def main():
    OUTPUT_ROOT.mkdir(parents=True, exist_ok=True)
    municipality = read_municipality()
    tourism = read_other_department("Tourism")
    economic = read_other_department("Economic")
    mappings = (
        ("Municipality", municipality, [MUNICIPALITY_XLSX.name]),
        ("Tourism", tourism, [COLLECTION_XLSX.name]),
        ("Economic", economic, [COLLECTION_XLSX.name]),
    )
    summary = []
    for department, services, sources in mappings:
        folder = OUTPUT_ROOT / department
        folder.mkdir(parents=True, exist_ok=True)
        for service in services.values():
            add_service_document(folder, department, service)
        write_index(folder, department, services, sources)
        summary.append((department, len(services)))

    audit = Document()
    configure_document(audit)
    audit.add_heading("Service Documentation Audit Report", level=0)
    audit.add_paragraph("Generated reference documentation inventory:")
    table = audit.add_table(rows=1, cols=3)
    table.style = "Table Grid"
    for index, header in enumerate(("Department", "Services", "Output Folder")):
        shade_cell(table.rows[0].cells[index], "D9EAF7")
        set_cell_text(table.rows[0].cells[index], header, bold=True)
    for department, count in summary:
        row = table.add_row()
        for index, value in enumerate((department, str(count),         f"RefDoc/{department}")):
            set_cell_text(row.cells[index], value)

    audit.add_heading("Source Mapping", level=1)
    audit.add_paragraph(
        f"Municipality: {MUNICIPALITY_XLSX.name}; "
        f"Tourism and Economic: {COLLECTION_XLSX.name}."
    )
    audit.add_heading("Verification Notes", level=1)
    audit.add_paragraph(
        "Service IDs, official names, and applicant document requirements were generated from the mapped Excel sources. "
        "Details not present in those sources are identified as not found rather than inferred."
    )
    audit.save(OUTPUT_ROOT / "Service_Documentation_Audit_Report.docx")
    print("; ".join(f"{department}: {count}" for department, count in summary))
    merge_service_documents()


def merge_service_documents():
    combined = Document()
    configure_document(combined)

    title = combined.add_paragraph()
    title.style = combined.styles["Title"]
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    title.add_run("UAQ IDP Service Reference Documentation")

    subtitle = combined.add_paragraph()
    subtitle.alignment = WD_ALIGN_PARAGRAPH.CENTER
    subtitle.add_run("Municipality, Tourism, and Economic Departments").bold = True

    combined.add_paragraph(
        "This combined reference contains 102 services. "
        "Authoritative source mappings are documented in the service tables."
    )

    departments = ("Municipality", "Tourism", "Economic")
    first_department = True
    for department in departments:
        if not first_department:
            page_break = combined.add_paragraph()
            page_break.add_run().add_break(WD_BREAK.PAGE)
        first_department = False

        department_heading = combined.add_paragraph()
        department_heading.style = combined.styles["Heading 1"]
        department_heading.add_run(department)

        service_files = sorted(
            (
                path for path in (OUTPUT_ROOT / department).glob("*.docx")
                if path.name != "00_Service_Index.docx"
            ),
            key=lambda path: path.name,
        )
        for service_index, service_file in enumerate(service_files):
            if service_index:
                page_break = combined.add_paragraph()
                page_break.add_run().add_break(WD_BREAK.PAGE)
            source = Document(service_file)
            for child in source.element.body.iterchildren():
                if child.tag.endswith("sectPr"):
                    continue
                combined.element.body.insert_element_before(deepcopy(child), "w:sectPr")

    combined.save(OUTPUT_ROOT / "UAQ_IDP_Service_Reference_Documentation.docx")
    create_combined_pdf(combined_path=OUTPUT_ROOT / "UAQ_IDP_Service_Reference_Documentation.docx")


def create_combined_pdf(combined_path):
    source = Document(combined_path)
    pdf_path = OUTPUT_ROOT / "UAQ_IDP_Service_Reference_Documentation.pdf"
    styles = getSampleStyleSheet()
    normal = ParagraphStyle(
        "UAQNormal",
        parent=styles["BodyText"],
        fontName="Helvetica",
        fontSize=7.5,
        leading=9.5,
        spaceAfter=4,
    )
    title = ParagraphStyle(
        "UAQTitle",
        parent=styles["Title"],
        fontName="Helvetica-Bold",
        fontSize=18,
        alignment=TA_CENTER,
        spaceAfter=10,
    )
    heading = ParagraphStyle(
        "UAQHeading",
        parent=styles["Heading2"],
        fontName="Helvetica-Bold",
        fontSize=10,
        leading=12,
        spaceBefore=7,
        spaceAfter=4,
    )
    table_style = ParagraphStyle(
        "UAQTable",
        parent=normal,
        fontSize=6.5,
        leading=8,
    )

    def pdf_paragraph(text, style=normal):
        return Paragraph(escape(text).replace("\n", "<br/>"), style)

    def pdf_table(docx_table):
        data = []
        for row in docx_table.rows:
            data.append([pdf_paragraph(cell.text, table_style) for cell in row.cells])
        if not data:
            return None
        available_width = 10.2 * inch
        widths = [available_width * fraction for fraction in (0.10, 0.17, 0.24, 0.25, 0.24)]
        return Table(
            data,
            colWidths=widths,
            repeatRows=1,
            splitByRow=1,
            hAlign="CENTER",
            style=[
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#D9EAF7")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.black),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTNAME", (0, 1), (-1, -1), "Helvetica"),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#808080")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 4),
                ("RIGHTPADDING", (0, 0), (-1, -1), 4),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ],
        )

    story = []
    for child in source.element.body.iterchildren():
        if child.tag.endswith("sectPr"):
            continue
        if child.tag.endswith("p"):
            paragraphs = [paragraph for paragraph in source.paragraphs if paragraph._p is child]
            if not paragraphs:
                continue
            paragraph = paragraphs[0]
            text = paragraph.text.strip()
            if not text:
                story.append(Spacer(1, 2))
                continue
            is_title = paragraph.style and paragraph.style.name == "Title"
            is_department = text in {"Municipality", "Tourism", "Economic"}
            is_heading = paragraph.style and paragraph.style.name.startswith("Heading")
            if is_title:
                story.append(Paragraph(escape(text), title))
            elif is_department:
                story.append(KeepTogether([Paragraph(escape(text), heading), Spacer(1, 4)]))
            elif is_heading:
                story.append(Paragraph(escape(text), heading))
            else:
                story.append(pdf_paragraph(text))
        elif child.tag.endswith("tbl"):
            for docx_table in source.tables:
                if docx_table._tbl is child:
                    pdf_table_object = pdf_table(docx_table)
                    if pdf_table_object:
                        story.append(pdf_table_object)
                        story.append(Spacer(1, 6))
                    break
        if child.tag.endswith("p") and child.xpath(".//w:br[@w:type='page']"):
            story.append(PageBreak())

    def footer(canvas, doc):
        canvas.saveState()
        canvas.setFont("Helvetica", 7)
        canvas.setFillColor(colors.grey)
        canvas.drawCentredString(
            landscape(A4)[0] / 2,
            0.25 * inch,
            f"UAQ IDP | Service Reference Documentation | Page {doc.page}",
        )
        canvas.restoreState()

    document = SimpleDocTemplate(
        str(pdf_path),
        pagesize=landscape(A4),
        rightMargin=0.35 * inch,
        leftMargin=0.35 * inch,
        topMargin=0.35 * inch,
        bottomMargin=0.35 * inch,
        title="UAQ IDP Service Reference Documentation",
    )
    document.build(story, onFirstPage=footer, onLaterPages=footer)


if __name__ == "__main__":
    main()
