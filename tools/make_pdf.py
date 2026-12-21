import os
import sys
from reportlab.lib.pagesizes import A4
from reportlab.lib import colors
from reportlab.lib.units import inch, cm
from reportlab.platypus import (
    SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, KeepTogether, PageBreak
)
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT, TA_JUSTIFY
from reportlab.pdfgen import canvas

class NumberedCanvas(canvas.Canvas):
    def __init__(self, *args, **kwargs):
        super(NumberedCanvas, self).__init__(*args, **kwargs)
        self._saved_page_states = []

    def showPage(self):
        self._saved_page_states.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        num_pages = len(self._saved_page_states)
        for state in self._saved_page_states:
            self.__dict__.update(state)
            self.draw_header_footer(num_pages)
            super(NumberedCanvas, self).showPage()
        super(NumberedCanvas, self).save()

    def draw_header_footer(self, page_count):
        self.saveState()
        self.setFont("Helvetica", 8)
        self.setFillColor(colors.HexColor("#64748B"))
        
        # Header (pages > 1)
        if self._pageNumber > 1:
            self.drawString(54, A4[1] - 36, "PROJECT REVIEW — DIGITAL UMM AL QUWAIN IDP")
            self.drawRightString(A4[0] - 54, A4[1] - 36, "CONFIDENTIAL / INTERNAL")
            self.setStrokeColor(colors.HexColor("#E2E8F0"))
            self.setLineWidth(0.5)
            self.line(54, A4[1] - 42, A4[0] - 54, A4[1] - 42)
            
        # Footer
        self.setStrokeColor(colors.HexColor("#E2E8F0"))
        self.setLineWidth(0.5)
        self.line(54, 45, A4[0] - 54, 45)
        
        self.drawString(54, 32, "Digital Umm Al Quwain — Intelligent Document Processing Platform")
        page_str = f"Page {self._pageNumber} of {page_count}"
        self.drawRightString(A4[0] - 54, 32, page_str)
        self.restoreState()


def build_pdf(filename="Project Review.pdf"):
    doc = SimpleDocTemplate(
        filename,
        pagesize=A4,
        leftMargin=54,
        rightMargin=54,
        topMargin=54,
        bottomMargin=54
    )

    styles = getSampleStyleSheet()

    # Custom styles
    c_primary = colors.HexColor("#0F172A")    # Deep slate
    c_brand = colors.HexColor("#0369A1")      # Cerulean blue
    c_accent = colors.HexColor("#0D9488")     # Teal
    c_body = colors.HexColor("#334155")       # Charcoal
    c_card_bg = colors.HexColor("#F8FAFC")
    c_border = colors.HexColor("#CBD5E1")

    title_style = ParagraphStyle(
        'DocTitle',
        parent=styles['Normal'],
        fontName='Helvetica-Bold',
        fontSize=24,
        leading=28,
        textColor=c_primary,
        alignment=TA_LEFT,
        spaceAfter=6
    )

    subtitle_style = ParagraphStyle(
        'DocSubtitle',
        parent=styles['Normal'],
        fontName='Helvetica',
        fontSize=12,
        leading=16,
        textColor=c_brand,
        alignment=TA_LEFT,
        spaceAfter=15
    )

    h1_style = ParagraphStyle(
        'SectionH1',
        parent=styles['Normal'],
        fontName='Helvetica-Bold',
        fontSize=13,
        leading=17,
        textColor=c_primary,
        spaceBefore=14,
        spaceAfter=6,
        keepWithNext=True
    )

    h2_style = ParagraphStyle(
        'SectionH2',
        parent=styles['Normal'],
        fontName='Helvetica-Bold',
        fontSize=10,
        leading=14,
        textColor=c_brand,
        spaceBefore=8,
        spaceAfter=4,
        keepWithNext=True
    )

    body_style = ParagraphStyle(
        'BodyDark',
        parent=styles['Normal'],
        fontName='Helvetica',
        fontSize=8.5,
        leading=12.5,
        textColor=c_body,
        alignment=TA_JUSTIFY,
        spaceAfter=6
    )

    bullet_style = ParagraphStyle(
        'BulletText',
        parent=styles['Normal'],
        fontName='Helvetica',
        fontSize=8.5,
        leading=12,
        textColor=c_body,
        leftIndent=12,
        firstLineIndent=-8,
        spaceAfter=3
    )

    table_header = ParagraphStyle(
        'TableHeader',
        parent=styles['Normal'],
        fontName='Helvetica-Bold',
        fontSize=8,
        leading=10,
        textColor=colors.white,
        alignment=TA_LEFT
    )

    table_cell = ParagraphStyle(
        'TableCell',
        parent=styles['Normal'],
        fontName='Helvetica',
        fontSize=7.5,
        leading=10.5,
        textColor=c_primary
    )

    table_cell_bold = ParagraphStyle(
        'TableCellBold',
        parent=styles['Normal'],
        fontName='Helvetica-Bold',
        fontSize=7.5,
        leading=10.5,
        textColor=c_primary
    )

    code_style = ParagraphStyle(
        'CodeBlock',
        parent=styles['Normal'],
        fontName='Courier',
        fontSize=7.2,
        leading=9.5,
        textColor=colors.HexColor("#0F172A")
    )

    story = []

    # Title & Subtitle Banner
    story.append(Paragraph("Project Review", title_style))
    story.append(Paragraph("UAQ Intelligent Document Processing (UAQ IDP) — Architecture, Scope & Technical Blueprint", subtitle_style))

    # Meta Info Card
    meta_data = [
        [
            Paragraph("<b>Project:</b> UAQ IDP (Digital Umm Al Quwain)", table_cell),
            Paragraph("<b>Domain:</b> Government of Umm Al Quwain, UAE", table_cell),
            Paragraph("<b>Status:</b> Production Ready Architecture", table_cell)
        ],
        [
            Paragraph("<b>Scope:</b> 103 Services (Municipality, Economy, Tourism)", table_cell),
            Paragraph("<b>Rules Count:</b> 628 Service Rules + 31 Global Rules", table_cell),
            Paragraph("<b>AI Model:</b> Qwen2.5-VL-32B on 2× NVIDIA L40S (vLLM)", table_cell)
        ]
    ]
    meta_table = Table(meta_data, colWidths=[170, 160, 155])
    meta_table.setStyle(TableStyle([
        ('BACKGROUND', (0,0), (-1,-1), colors.HexColor("#F1F5F9")),
        ('BOX', (0,0), (-1,-1), 1, colors.HexColor("#CBD5E1")),
        ('INNERGRID', (0,0), (-1,-1), 0.5, colors.HexColor("#E2E8F0")),
        ('TOPPADDING', (0,0), (-1,-1), 5),
        ('BOTTOMPADDING', (0,0), (-1,-1), 5),
        ('LEFTPADDING', (0,0), (-1,-1), 8),
        ('RIGHTPADDING', (0,0), (-1,-1), 8),
    ]))
    story.append(meta_table)
    story.append(Spacer(1, 10))

    # 1. Executive Purpose
    story.append(Paragraph("1. Executive Purpose & Overview", h1_style))
    story.append(Paragraph(
        "The <b>UAQ Intelligent Document Processing (IDP)</b> platform is an autonomous, agentic micro-service solution developed for <b>Digital Umm Al Quwain (DUAQ)</b>. It automates the intake, verification, extraction, and legal adjudication of 103 government service applications spanning the <b>Municipality</b> (52 services), <b>Tourism & Archaeology Department</b> (24 services), and <b>Department of Economic Development</b> (27 services). "
        "The platform eliminates human adjudication bottlenecks by leveraging multimodal Vision-Language Models (VLMs) and declarative business rules while strictly safeguarding UAE data residency.",
        body_style
    ))

    # 2. Problem Statement
    story.append(Paragraph("2. Problem Statement", h1_style))
    story.append(Paragraph(
        "Prior to this platform, citizen and corporate applications submitted via web portals or service centers required extensive manual verification by government officers, creating critical operational challenges:",
        body_style
    ))
    story.append(Paragraph("• <b>Processing Bottlenecks:</b> Officers had to read through complex multi-page documents (trade licenses, site plans, Emirates IDs, inspection certificates), verify stamps/signatures, and check against government registries manually.", bullet_style))
    story.append(Paragraph("• <b>High Error Rates & Inconsistency:</b> Varying officer interpretations of complex departmental rules led to inconsistent approvals, missed expired permits, and overlooked trade name mismatches.", bullet_style))
    story.append(Paragraph("• <b>Bilingual Arabic/English Complexities:</b> Documents exhibit mixed-language typography, Arabic calligraphy, varying scan qualities, and diverse layout structures.", bullet_style))
    story.append(Paragraph("• <b>Rigid Legacy Systems:</b> Traditional architectures hardcoded business rules directly into application backends. Every regulatory change, updated fee, or new document requirement necessitated code refactoring and software deployments.", bullet_style))
    story.append(Paragraph("• <b>Data Sovereignty & PDPL Constraints:</b> Federal UAE Personal Data Protection Law (PDPL) strictly forbids transmitting citizen personal data and government files to unapproved foreign cloud AI APIs.", bullet_style))

    # 3. The Solution & Core Value Proposition
    story.append(Paragraph("3. The Solution & Core Value Proposition", h1_style))
    story.append(Paragraph(
        "The UAQ IDP system transforms government service delivery through a dual-engine agentic architecture:",
        body_style
    ))
    story.append(Paragraph("• <b>Dual-Engine Pipeline:</b> Incorporates a dedicated <i>Document Intelligence Engine</i> for deep perceptual analysis of each document, and an <i>Adjudication Engine</i> that evaluates the overall application bundle against global and departmental compliance rules.", bullet_style))
    story.append(Paragraph("• <b>'Data, Not Code' Architecture:</b> All 103 services, 115 document types, 515 attachment slots, and 628 business rules are defined as versioned data entities in the <i>Service Definition File (SDF)</i> registry. Services and rules can be created, updated, or retired with zero code changes or redeployments.", bullet_style))
    story.append(Paragraph("• <b>Four-Tier Decision Logic:</b> Outputs deterministic legal outcomes: <b>APPROVE</b> (eligible for Straight-Through Processing), <b>RETURN</b> (missing documents or fields with actionable bilingual guidance), <b>REJECT</b> (fatal regulatory failure), or <b>REFER</b> (routed to human officer review).", bullet_style))
    story.append(Paragraph("• <b>100% On-Premise Sovereign AI:</b> Operates on dual NVIDIA L40S GPUs within the local UAQ data centre using Qwen2.5-VL-32B via vLLM and BGE-M3 multilingual embeddings, completely isolated from external networks.", bullet_style))
    story.append(Paragraph("• <b>Cryptographic Traceability:</b> Employs W3C distributed tracing across all agents and maintains a SHA-256 hash-chained immutable evidence ledger per application for tamper-evident auditability.", bullet_style))

    story.append(Spacer(1, 6))

    # 4. Architecture & Microservices
    story.append(Paragraph("4. Architecture & Microservices Breakdown", h1_style))
    story.append(Paragraph(
        "The platform is organized into six containerized microservices operating behind an Nginx API Gateway with database-per-service isolation in PostgreSQL 16:",
        body_style
    ))

    svc_data = [
        [
            Paragraph("Service", table_header),
            Paragraph("Endpoint Prefix", table_header),
            Paragraph("Primary Responsibilities", table_header),
            Paragraph("Schema", table_header)
        ],
        [
            Paragraph("<b>auth-service</b>", table_cell_bold),
            Paragraph("/api/auth", table_cell),
            Paragraph("OAuth 2.0 authorization server (Client Credentials, Auth Code + PKCE), RS256 JWKS key rotation, local accounts, and enterprise LDAP/AD synchronization.", table_cell),
            Paragraph("auth", table_cell)
        ],
        [
            Paragraph("<b>sdf-registry</b>", table_cell_bold),
            Paragraph("/api/sdf", table_cell),
            Paragraph("Versioned Service Definition File lifecycle (draft → submitted → approved → retired). Rule AST validation and natural-language Rule-Compiler Agent.", table_cell),
            Paragraph("sdf", table_cell)
        ],
        [
            Paragraph("<b>document-intelligence</b>", table_cell_bold),
            Paragraph("/api/di", table_cell),
            Paragraph("Per-document agent graph: PDF rendering, Tesseract OCR (ara/eng), 3-tier classification, bounding-box field extraction, forensics, and QR/stamp/signature checks.", table_cell),
            Paragraph("docintel", table_cell)
        ],
        [
            Paragraph("<b>adjudication</b>", table_cell_bold),
            Paragraph("/api/adj", table_cell),
            Paragraph("Application intake, idempotency, execution of the 8-stage adjudication DAG, evaluation of G01–G31 rules, fine calculations, HITL queue, and HMAC webhooks.", table_cell),
            Paragraph("adjudication<br/>telemetry", table_cell)
        ],
        [
            Paragraph("<b>llm-gateway</b>", table_cell_bold),
            Paragraph("/api/llm", table_cell),
            Paragraph("OpenAI-compatible facade abstracting local vLLM (Qwen2.5-VL), cloud endpoints, Claude, and offline deterministic mock. Enforces data residency policy.", table_cell),
            Paragraph("llm", table_cell)
        ],
        [
            Paragraph("<b>integration-mock</b>", table_cell_bold),
            Paragraph("/api/int", table_cell),
            Paragraph("High-fidelity simulation of external UAQ registries (Trade License, Lands/Parcels, Civil Defense), Digital UAQ verification, and permit systems.", table_cell),
            Paragraph("—", table_cell)
        ]
    ]

    svc_table = Table(svc_data, colWidths=[90, 65, 275, 55])
    svc_table.setStyle(TableStyle([
        ('BACKGROUND', (0,0), (-1,0), colors.HexColor("#0F2942")),
        ('BOX', (0,0), (-1,-1), 1, c_border),
        ('INNERGRID', (0,0), (-1,-1), 0.5, colors.HexColor("#E2E8F0")),
        ('ROWBACKGROUNDS', (0,1), (-1,-1), [colors.white, colors.HexColor("#F8FAFC")]),
        ('TOPPADDING', (0,0), (-1,-1), 4),
        ('BOTTOMPADDING', (0,0), (-1,-1), 4),
        ('LEFTPADDING', (0,0), (-1,-1), 5),
        ('RIGHTPADDING', (0,0), (-1,-1), 5),
    ]))
    story.append(svc_table)

    story.append(Spacer(1, 8))

    # 5. Technology Stack Summary
    story.append(Paragraph("5. Comprehensive Technology Stack", h1_style))
    
    tech_data = [
        [
            Paragraph("Category", table_header),
            Paragraph("Technology Components & Specifications", table_header)
        ],
        [
            Paragraph("<b>Backend & Core</b>", table_cell_bold),
            Paragraph("Python 3.11 / 3.12, FastAPI, Uvicorn (ASGI), Pydantic v2, SQLAlchemy 2.0 (asyncio), AsyncPG, orjson, HTTPX, PyJWT, Cryptography", table_cell)
        ],
        [
            Paragraph("<b>Document & Vision</b>", table_cell_bold),
            Paragraph("PyMuPDF (fitz), PyPDFium2, PyPDF, Pillow, OpenCV (headless), NumPy, Tesseract OCR (bilingual ara+eng), python-bidi, arabic-reshaper, qrcode, ClamAV", table_cell)
        ],
        [
            Paragraph("<b>AI Models & Compute</b>", table_cell_bold),
            Paragraph("<b>Qwen2.5-VL-32B-Instruct</b> on 2× NVIDIA L40S 48GB via vLLM (TP=2, BF16/AWQ); <b>BAAI/bge-m3</b> multilingual embeddings; pgvector RAG indexing", table_cell)
        ],
        [
            Paragraph("<b>Storage & DB</b>", table_cell_bold),
            Paragraph("<b>PostgreSQL 16</b> with isolated schemas & pgvector; <b>MinIO / S3</b> object storage with optional AES-256-GCM encryption at rest", table_cell)
        ],
        [
            Paragraph("<b>Frontend Dashboard</b>", table_cell_bold),
            Paragraph("<b>React 18</b>, TypeScript, Vite, <b>@xyflow/react</b> (dynamic DAG flow rendering), Recharts, Lucide React, TailwindCSS (DED Theme, LTR/RTL bilingual)", table_cell)
        ],
        [
            Paragraph("<b>Security & Gateway</b>", table_cell_bold),
            Paragraph("Nginx (TLS 1.3, mTLS mutual authentication), OAuth 2.0 (RS256 JWTs), LDAP/Active Directory, SHA-256 hash-chained ledgers, W3C distributed tracing", table_cell)
        ]
    ]

    tech_table = Table(tech_data, colWidths=[120, 365])
    tech_table.setStyle(TableStyle([
        ('BACKGROUND', (0,0), (-1,0), colors.HexColor("#0F2942")),
        ('BOX', (0,0), (-1,-1), 1, c_border),
        ('INNERGRID', (0,0), (-1,-1), 0.5, colors.HexColor("#E2E8F0")),
        ('ROWBACKGROUNDS', (0,1), (-1,-1), [colors.white, colors.HexColor("#F8FAFC")]),
        ('TOPPADDING', (0,0), (-1,-1), 4),
        ('BOTTOMPADDING', (0,0), (-1,-1), 4),
        ('LEFTPADDING', (0,0), (-1,-1), 6),
        ('RIGHTPADDING', (0,0), (-1,-1), 6),
    ]))
    story.append(tech_table)

    story.append(Spacer(1, 8))

    # 6. Processing Pipeline & Decision Logic
    story.append(Paragraph("6. Processing Pipeline & Decision Engine", h1_style))
    story.append(Paragraph(
        "Application execution flows through an asynchronous Directed Acyclic Graph (DAG) coordinating document-level and application-level evaluation:",
        body_style
    ))
    story.append(Paragraph("• <b>Document Intelligence Agent Graph:</b> <code>intake → preprocess → {ocr → classify → extract, qr, stamp_signature, forensics} → verify → assemble</code>. Attachments are classified across 115 types and fields are extracted with bounding boxes and confidence scores.", bullet_style))
    story.append(Paragraph("• <b>Adjudication Agent Graph:</b> <code>load_sdf → {validate_app, analyze_docs, fines} → completeness → {document_checks, consistency, service_rules} → decide → route_hitl</code>.", bullet_style))
    story.append(Paragraph("• <b>Three-Valued Logic & Precedence:</b> Rules evaluate to <code>PASS</code>, <code>FAIL</code>, <code>UNCERTAIN</code>, or <code>NOT_APPLICABLE</code>. Missing evidence or confidence below threshold yields <code>UNCERTAIN</code>, which safely maps to <code>REFER</code>. Final outcome precedence strictly follows: <b>REJECT > REFER > RETURN > APPROVE</b>.", bullet_style))

    story.append(Spacer(1, 8))

    # 7. AI Context Primer (Copy-Paste Prompt Block)
    story.append(Paragraph("7. AI Context Primer (Quick-Reference Prompt Block)", h1_style))
    story.append(Paragraph(
        "This concise, self-contained summary can be fed directly to any AI model or agent prompt to provide immediate full-stack project context:",
        body_style
    ))

    primer_text = """PROJECT CONTEXT PRIMER:
• Name: UAQ Intelligent Document Processing (UAQ IDP) - Digital Umm Al Quwain
• Scope: 103 government services (Municipality, Economy, Tourism), 115 doc types, 628 rules.
• Principle: 'Data, Not Code' - services and rules are SDF database entities, not hardcoded code.
• Architecture: FastAPI microservices (auth, sdf, docintel, adjudication, llm-gateway, int-mock).
• AI/VLM: On-premise Qwen2.5-VL-32B (2x NVIDIA L40S, vLLM) + BGE-M3 pgvector RAG embeddings.
• Storage: PostgreSQL 16 (per-service schemas) + MinIO S3 object storage (AES-256-GCM).
• Decisions: APPROVE (STP auto), RETURN (bilingual missing guidance), REJECT (fatal), REFER (HITL).
• Security: On-premise UAE PDPL compliant, OAuth2 RS256, mTLS, SHA-256 immutable evidence ledger."""

    primer_table = Table([[Paragraph(f"<pre>{primer_text}</pre>", code_style)]], colWidths=[485])
    primer_table.setStyle(TableStyle([
        ('BACKGROUND', (0,0), (-1,-1), colors.HexColor("#F8FAFC")),
        ('BOX', (0,0), (-1,-1), 1, colors.HexColor("#94A3B8")),
        ('TOPPADDING', (0,0), (-1,-1), 6),
        ('BOTTOMPADDING', (0,0), (-1,-1), 6),
        ('LEFTPADDING', (0,0), (-1,-1), 8),
        ('RIGHTPADDING', (0,0), (-1,-1), 8),
    ]))
    story.append(primer_table)

    # Build PDF with custom NumberedCanvas
    doc.build(story, canvasmaker=NumberedCanvas)
    print(f"Successfully generated {filename}")

if __name__ == "__main__":
    out = "Project Review.pdf"
    if len(sys.argv) > 1:
        out = sys.argv[1]
    build_pdf(out)
