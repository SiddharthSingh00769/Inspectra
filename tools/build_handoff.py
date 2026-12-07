from __future__ import annotations

from pathlib import Path

from docx import Document
from docx.enum.section import WD_SECTION
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.table import WD_ALIGN_VERTICAL
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor


OUT = Path("output") / "inspectra_m1_m3_m4_handoff.docx"

NAVY = "173B5C"
BLUE = "2E75B6"
TEAL = "0F766E"
GREEN = "2E7D32"
AMBER = "B26A00"
RED = "B3261E"
PALE_BLUE = "EAF2F8"
PALE_GREEN = "EAF4EA"
PALE_AMBER = "FFF4E5"
PALE_GRAY = "F3F5F7"
MID_GRAY = "D9E1E8"
WHITE = "FFFFFF"
TEXT = "1F2937"


def set_cell_shading(cell, fill: str):
    tc_pr = cell._tc.get_or_add_tcPr()
    shd = tc_pr.find(qn("w:shd"))
    if shd is None:
        shd = OxmlElement("w:shd")
        tc_pr.append(shd)
    shd.set(qn("w:fill"), fill)


def set_cell_border(cell, **kwargs):
    tc = cell._tc
    tc_pr = tc.get_or_add_tcPr()
    borders = tc_pr.first_child_found_in("w:tcBorders")
    if borders is None:
        borders = OxmlElement("w:tcBorders")
        tc_pr.append(borders)
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        if edge not in kwargs:
            continue
        edge_data = kwargs.get(edge)
        tag = "w:{}".format(edge)
        element = borders.find(qn(tag))
        if element is None:
            element = OxmlElement(tag)
            borders.append(element)
        for key in ["val", "sz", "space", "color"]:
            if key in edge_data:
                element.set(qn("w:{}".format(key)), str(edge_data[key]))


def set_cell_margins(cell, top=100, start=100, bottom=100, end=100):
    tc = cell._tc
    tc_pr = tc.get_or_add_tcPr()
    tc_mar = tc_pr.first_child_found_in("w:tcMar")
    if tc_mar is None:
        tc_mar = OxmlElement("w:tcMar")
        tc_pr.append(tc_mar)
    for m, v in (("top", top), ("start", start), ("bottom", bottom), ("end", end)):
        node = tc_mar.find(qn(f"w:{m}"))
        if node is None:
            node = OxmlElement(f"w:{m}")
            tc_mar.append(node)
        node.set(qn("w:w"), str(v))
        node.set(qn("w:type"), "dxa")


def set_repeat_table_header(row):
    tr_pr = row._tr.get_or_add_trPr()
    item = OxmlElement("w:tblHeader")
    item.set(qn("w:val"), "true")
    tr_pr.append(item)


def keep_with_next(paragraph):
    p_pr = paragraph._p.get_or_add_pPr()
    node = OxmlElement("w:keepNext")
    p_pr.append(node)


def no_split(row):
    tr_pr = row._tr.get_or_add_trPr()
    node = OxmlElement("w:cantSplit")
    tr_pr.append(node)


def set_col_width(cell, width_inches):
    cell.width = Inches(width_inches)
    tc_pr = cell._tc.get_or_add_tcPr()
    tc_w = tc_pr.find(qn("w:tcW"))
    tc_w.set(qn("w:w"), str(int(width_inches * 1440)))
    tc_w.set(qn("w:type"), "dxa")


def add_run(paragraph, text, bold=False, color=TEXT, size=None, italic=False, code=False):
    run = paragraph.add_run(text)
    run.bold = bold
    run.italic = italic
    run.font.color.rgb = RGBColor.from_string(color)
    if size:
        run.font.size = Pt(size)
    if code:
        run.font.name = "Consolas"
        rpr = run._element.get_or_add_rPr()
        rfonts = rpr.rFonts
        if rfonts is None:
            rfonts = OxmlElement("w:rFonts")
            rpr.append(rfonts)
        rfonts.set(qn("w:ascii"), "Consolas")
        rfonts.set(qn("w:hAnsi"), "Consolas")
    return run


def add_paragraph(doc, text="", style=None, before=0, after=6, align=None):
    p = doc.add_paragraph(style=style)
    p.paragraph_format.space_before = Pt(before)
    p.paragraph_format.space_after = Pt(after)
    p.paragraph_format.line_spacing = 1.08
    if align is not None:
        p.alignment = align
    if text:
        add_run(p, text)
    return p


def add_bullet(doc, title, body, level=0):
    p = doc.add_paragraph(style="List Bullet" if level == 0 else "List Bullet 2")
    p.paragraph_format.space_after = Pt(3)
    add_run(p, title, bold=True)
    add_run(p, body)
    return p


def add_code_paragraph(doc, command):
    p = doc.add_paragraph()
    p.paragraph_format.space_after = Pt(6)
    p.paragraph_format.left_indent = Inches(0.22)
    p.paragraph_format.right_indent = Inches(0.22)
    p.paragraph_format.space_before = Pt(2)
    p.paragraph_format.line_spacing = 1.0
    p_pr = p._p.get_or_add_pPr()
    shade = OxmlElement("w:shd")
    shade.set(qn("w:fill"), "EEF2F6")
    p_pr.append(shade)
    add_run(p, command, code=True, size=9)
    return p


def add_heading(doc, text, level=1):
    p = doc.add_heading(text, level=level)
    p.paragraph_format.space_before = Pt(12 if level == 1 else 8)
    p.paragraph_format.space_after = Pt(5)
    keep_with_next(p)
    return p


def add_caption(doc, text):
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(2)
    p.paragraph_format.space_after = Pt(8)
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    add_run(p, text, italic=True, color="5B6470", size=9)
    return p


def add_table(doc, headers, rows, widths=None, font_size=9, header_fill=NAVY):
    table = doc.add_table(rows=1, cols=len(headers))
    table.style = "Table Grid"
    table.autofit = False
    hdr = table.rows[0]
    set_repeat_table_header(hdr)
    for i, name in enumerate(headers):
        cell = hdr.cells[i]
        set_cell_shading(cell, header_fill)
        set_cell_margins(cell)
        cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
        if widths:
            set_col_width(cell, widths[i])
        p = cell.paragraphs[0]
        p.paragraph_format.space_after = Pt(0)
        add_run(p, name, bold=True, color=WHITE, size=font_size)
    for row_i, row in enumerate(rows):
        cells = table.add_row().cells
        no_split(table.rows[-1])
        for i, value in enumerate(row):
            cell = cells[i]
            set_cell_margins(cell, top=85, bottom=85)
            cell.vertical_alignment = WD_ALIGN_VERTICAL.TOP
            if widths:
                set_col_width(cell, widths[i])
            set_cell_shading(cell, WHITE if row_i % 2 == 0 else PALE_GRAY)
            p = cell.paragraphs[0]
            p.paragraph_format.space_after = Pt(0)
            p.paragraph_format.line_spacing = 1.0
            if isinstance(value, tuple):
                title, body = value
                add_run(p, title, bold=True, size=font_size)
                add_run(p, body, size=font_size)
            else:
                add_run(p, str(value), size=font_size)
            set_cell_border(cell, top={"val":"single","sz":"4","color":MID_GRAY}, bottom={"val":"single","sz":"4","color":MID_GRAY}, left={"val":"single","sz":"4","color":MID_GRAY}, right={"val":"single","sz":"4","color":MID_GRAY})
    doc.add_paragraph().paragraph_format.space_after = Pt(0)
    return table


def add_flow(doc, labels, colors=None):
    colors = colors or [PALE_BLUE] * len(labels)
    cols = len(labels) * 2 - 1
    table = doc.add_table(rows=1, cols=cols)
    table.autofit = False
    for i, label in enumerate(labels):
        cell = table.cell(0, i * 2)
        set_cell_shading(cell, colors[i])
        set_cell_margins(cell, top=140, bottom=140, start=90, end=90)
        cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
        p = cell.paragraphs[0]
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.paragraph_format.space_after = Pt(0)
        add_run(p, label, bold=True, size=8)
        set_cell_border(cell, top={"val":"single","sz":"8","color":BLUE}, bottom={"val":"single","sz":"8","color":BLUE}, left={"val":"single","sz":"8","color":BLUE}, right={"val":"single","sz":"8","color":BLUE})
        if i < len(labels) - 1:
            arrow = table.cell(0, i * 2 + 1)
            set_cell_margins(arrow, top=0, bottom=0, start=15, end=15)
            p = arrow.paragraphs[0]
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            p.paragraph_format.space_after = Pt(0)
            add_run(p, "->", bold=True, color=BLUE, size=10)
    return table


def add_callout(doc, label, text, fill=PALE_BLUE, label_color=NAVY):
    table = doc.add_table(rows=1, cols=1)
    cell = table.cell(0, 0)
    set_cell_shading(cell, fill)
    set_cell_margins(cell, top=120, bottom=120, start=150, end=150)
    set_cell_border(cell, top={"val":"single","sz":"8","color":label_color}, bottom={"val":"single","sz":"8","color":label_color}, left={"val":"single","sz":"8","color":label_color}, right={"val":"single","sz":"8","color":label_color})
    p = cell.paragraphs[0]
    p.paragraph_format.space_after = Pt(0)
    add_run(p, label + ": ", bold=True, color=label_color)
    add_run(p, text)
    doc.add_paragraph().paragraph_format.space_after = Pt(0)


def setup_document():
    doc = Document()
    sec = doc.sections[0]
    sec.top_margin = Inches(0.7)
    sec.bottom_margin = Inches(0.65)
    sec.left_margin = Inches(0.72)
    sec.right_margin = Inches(0.72)

    normal = doc.styles["Normal"]
    normal.font.name = "Aptos"
    normal.font.size = Pt(10.25)
    normal.font.color.rgb = RGBColor.from_string(TEXT)
    normal.paragraph_format.space_after = Pt(6)
    normal.paragraph_format.line_spacing = 1.08

    for name, size, color in [("Title", 24, NAVY), ("Heading 1", 15, NAVY), ("Heading 2", 12, BLUE), ("Heading 3", 10.5, TEAL)]:
        style = doc.styles[name]
        style.font.name = "Aptos Display" if name == "Title" else "Aptos"
        style.font.size = Pt(size)
        style.font.bold = True
        style.font.color.rgb = RGBColor.from_string(color)

    for name in ("List Bullet", "List Bullet 2"):
        doc.styles[name].font.name = "Aptos"
        doc.styles[name].font.size = Pt(10)

    footer = sec.footer.paragraphs[0]
    footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
    footer.paragraph_format.space_before = Pt(4)
    add_run(footer, "Inspectra technical handoff | M1, M3 and M4 | ", color="667085", size=8)
    field = OxmlElement("w:fldSimple")
    field.set(qn("w:instr"), "PAGE")
    footer._p.append(field)
    return doc


def title_page(doc):
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(92)
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    add_run(p, "Inspectra", bold=True, color=NAVY, size=30)
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.space_after = Pt(10)
    add_run(p, "Technical Handoff: Simulation, Cloud/CV and Backend", bold=True, color=BLUE, size=18)
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.space_after = Pt(32)
    add_run(p, "A newcomer guide to the implemented system as of the current working tree", color="5B6470", size=12)

    add_callout(doc, "Audience", "New team members who need to understand M1, M3 and M4 before modifying the simulator, inspection service or persistence layer.", PALE_BLUE)
    add_callout(doc, "How to read this document", "The sprint PDFs describe intended work. This handoff describes the code that exists now, clearly marking planned-but-not-wired areas.", PALE_AMBER, AMBER)
    add_callout(doc, "Current headline", "The local end-to-end flow works: a virtual board is scanned, uploaded to FastAPI, compared against golden references with OpenCV, decided as PASS/FAIL/REVIEW, sorted by a simulated servo and shown by the dashboard. AWS wrappers and the YOLO model remain integration boundaries.", PALE_GREEN, GREEN)

    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(28)
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    add_run(p, "Prepared from the repository, contracts, configuration and the original sprint material", color="667085", size=9, italic=True)
    doc.add_page_break()


def add_contents(doc):
    add_heading(doc, "What this handoff covers", 1)
    add_paragraph(doc, "This document focuses on the work assigned to M1, M3 and M4. It explains the design decisions, data contracts, current runtime flow and present limitations in plain language. The dashboard is discussed only where it consumes these services.")
    add_table(doc, ["Area", "Owner in the sprint", "What exists now"], [
        ("Simulation", "M1", "Synthetic and DeepPCB board sources, virtual camera, scan controller, conveyor/servo state machine, API client, batch runner, 2D mode and a state server for the 3D dashboard."),
        ("Cloud + CV", "M3", "Golden-reference builder, normalization/alignment, colour-aware OpenCV difference detection, stitching, evaluation utilities and configurable S3/DynamoDB helper modules."),
        ("Backend", "M4", "FastAPI contracts and validation, local image storage, in-memory state, asynchronous inspection orchestration, decision rules, annotated images, history, statistics and sorting confirmation."),
    ], widths=[1.2, 1.2, 4.55])
    add_heading(doc, "Reading order", 2)
    for item in [
        "Start with the architecture and glossary if the project is new to you.",
        "Read the chronology to learn why the implementation has per-board scan plans and conservative REVIEW outcomes.",
        "Use the data-flow, API and code-location sections before changing integration points.",
        "Read the limitations section before claiming cloud persistence or trained AI inference in a demo.",
    ]:
        p = doc.add_paragraph(style="List Number")
        p.paragraph_format.space_after = Pt(3)
        add_run(p, item)
    add_heading(doc, "Project vocabulary", 2)
    add_table(doc, ["Term", "Meaning in Inspectra"], [
        ("Golden reference", "A known-good image of one planned camera window. Every inspection region is aligned to its matching golden reference before comparison."),
        ("Region", "One camera capture in a board scan plan. A board may have one or many regions; the count is computed from its physical size."),
        ("scan_x_mm", "The actual left-edge camera position reported for a capture. It can differ slightly from the planned position because the simulated belt overshoots."),
        ("CV candidate", "An unclassified visual difference found by OpenCV. It is intentionally separate from an AI defect classification."),
        ("REVIEW", "A safe intermediate decision. It is used for low-confidence AI output, unexplained CV differences or an alignment failure, and routes to the FAIL tray."),
    ], widths=[1.45, 5.5])


def architecture(doc):
    add_heading(doc, "1. System architecture at a glance", 1)
    add_paragraph(doc, "Inspectra is arranged as a local digital production line. The simulator behaves like the machine, the FastAPI service is the system of record while it is running, the inspection package supplies computer vision, and the dashboard observes the API and simulator state.")
    add_flow(doc, ["Board source", "Virtual camera", "FastAPI service", "CV + decision", "Servo + report", "Dashboard"], [PALE_GREEN, PALE_BLUE, PALE_BLUE, PALE_AMBER, PALE_GREEN, PALE_BLUE])
    add_caption(doc, "Figure 1. The implemented local path. Images are local today; S3 and DynamoDB helper modules are prepared but not selected by the running backend.")
    add_table(doc, ["Component", "Responsibility", "Primary code locations"], [
        ("Board and camera", "Build or load a PCB image, calculate its scan plan, move across planned positions and emit capture metadata.", "sim/board_builder.py, sim/camera.py, inspection/scan_plan.py"),
        ("Machine simulation", "Move one board through IR sensing, scan, backend wait, sorting and final confirmation.", "sim/integrated.py, sim/scanner.py, sim/servo.py"),
        ("Service", "Validate inputs and lifecycle transitions, persist local files, orchestrate CV/AI/decision steps and expose results.", "backend/main.py"),
        ("Inspection package", "Scale, align, compare, deduplicate and optionally stitch images; evaluate synthetic experiments.", "inspection/preprocess.py, inspection/defect_detection.py, inspection/inspection.py, inspection/stitch.py"),
        ("Persistence adapters", "Wrap S3 and DynamoDB calls using configurable names and region; not yet invoked by backend/main.py.", "backend/aws/s3_client.py, backend/aws/dynamodb_client.py"),
    ], widths=[1.25, 3.4, 2.3], font_size=8.5)
    add_callout(doc, "Important boundary", "The dashboard uses the backend for business data. The 3D simulator page separately polls a small local state server on port 8765 for machine animation and preview frames.", PALE_AMBER, AMBER)


def chronology(doc):
    add_heading(doc, "2. Chronological implementation story", 1)
    add_paragraph(doc, "The project began with a fixed-board sprint outline. The implemented design evolved toward a safer and more reusable per-board system. The sequence below is intentionally about engineering decisions, not individual credit.")
    add_heading(doc, "Phase A: contracts and shared machine assumptions", 2)
    add_paragraph(doc, "The first stable artifact was the contract layer. The API documentation and JSON schemas define boards, reference regions, inspection requests, defects and inspection results. This let simulation, backend and UI work in parallel against agreed field names rather than reverse-engineering one another's payloads.")
    add_bullet(doc, "Decision: six fixed defect names. ", "The contract standardizes open, short, mousebite, spur, spurious_copper and pin_hole. Every layer uses these identifiers so analytics and decision logic do not need translation.")
    add_bullet(doc, "Decision: separate capture coordinates from defect coordinates. ", "A capture records its actual camera position in millimetres; a detected box is also converted to board millimetres. This makes overlapping observations comparable.")
    add_bullet(doc, "Decision: review is not pass. ", "Ambiguous evidence is explicitly represented as REVIEW and physically routed to the FAIL tray, protecting against a silent escape.")
    add_heading(doc, "Phase B: replace fixed regions with a physical scan plan", 2)
    add_paragraph(doc, "The early sprint plan assumed one board size and four captures. The current code instead accepts a board width and height at registration time. A shared planner calculates field of view, count, evenly spaced camera positions, image minimums and overlap. The last frame ends exactly at the board edge.")
    add_table(doc, ["Earlier assumption", "Current decision", "Why it matters"], [
        ("Fixed 53 x 27 mm, four images", "Any board that fits camera height and X travel", "The simulator, reference builder and backend now agree for every registered board."),
        ("Intended overlap only", "Minimum overlap guaranteed even with allowed position error", "Stitching and duplicate detection continue to work when simulated belt overshoot occurs."),
        ("Pixel-only defects", "Pixel boxes plus bbox_mm on the board", "The same defect visible in two overlapping regions is merged rather than double-counted."),
    ], widths=[2.1, 2.35, 2.5])
    add_heading(doc, "Phase C: make the inspection path real", 2)
    add_paragraph(doc, "The backend moved from mock-only endpoints to a local end-to-end path: it saves uploaded files, loads each golden reference, runs the inspection package, creates annotated region images and records a result. OpenCV output remains separate from AI output because a visual change is not yet a defect class.")
    add_heading(doc, "Phase D: strengthen CV and safety behaviour", 2)
    add_paragraph(doc, "The current follow-on work adds configurable colour-aware differences, optional lighting matching, morphology controls, thin-feature preservation and evaluation utilities. Alignment failures and unexplained visual differences become REVIEW reasons rather than being hidden. This is deliberately conservative while AI classification is still a stub.")
    add_heading(doc, "Phase E: finish the machine simulation and live observability", 2)
    add_paragraph(doc, "The simulation directory is now a complete package. It creates boards, captures images with configurable effects and position errors, drives the FastAPI endpoints, waits for an inspection decision, actuates a simulated servo and writes reports. A lightweight state server supplies the dashboard's 3D scene without coupling rendering into the backend.")
    add_callout(doc, "Chronology note", "The PDFs describe a plan and early progress snapshot. Current code contains additional uncommitted work, especially in sim/, inspection/ and dashboard/. Use the current code as the authority for behaviour.", PALE_AMBER, AMBER)


def scan_planning(doc):
    add_heading(doc, "3. The physical model: board size, camera windows and overlap", 1)
    add_paragraph(doc, "A scan plan is the agreement between the virtual machine and the service. It answers: how many images are needed, where does the camera stop, how much must neighbouring images overlap, and what minimum image resolution is acceptable?")
    add_table(doc, ["Machine setting", "Current value", "Effect"], [
        ("Camera sensor", "800 x 1280 px", "With 0.0215 mm/px, the nominal field of view is 17.2 x 27.52 mm."),
        ("Minimum overlap", "20%", "Frames must share enough content for alignment and stitching."),
        ("Allowed position error", "3 mm", "The plan leaves extra overlap so small overshoot does not invalidate a scan."),
        ("Canonical processing scale", "40 px/mm", "References and captures are normalized to a common scale before CV comparison."),
        ("Minimum input scale", "20 px/mm", "Images below this physical resolution are rejected before inspection."),
    ], widths=[1.6, 1.25, 4.1])
    add_paragraph(doc, "For a board width W larger than the camera field of view FOV, the planner limits the step so that the resulting actual overlap is still at least the configured minimum after an allowed error. It then spaces regions evenly from x = 0 to the exact right edge. A 53 mm wide board therefore uses five regions in the current calibration, not the four regions in the original sprint draft.")
    add_flow(doc, ["Register board size", "GET /scan-plan", "Upload golden regions", "Create inspection", "Upload matching captures"], [PALE_BLUE, PALE_BLUE, PALE_GREEN, PALE_BLUE, PALE_GREEN])
    add_caption(doc, "Figure 2. The scan-plan contract is created once per board design and reused by the reference builder, simulator and backend.")
    add_bullet(doc, "Why validate uploads twice? ", "The service checks that the region number belongs to the plan, that the reported position is within tolerance and that an already-uploaded neighbour still overlaps enough. This catches a mechanically plausible but unusable scan before expensive processing starts.")


def cloud_cv(doc):
    add_heading(doc, "4. M3: cloud preparation and computer vision", 1)
    add_heading(doc, "4.1 What is implemented locally", 2)
    add_table(doc, ["Capability", "How it works", "Status"], [
        ("Reference builder", "Cuts a clean golden-board image into planned region windows, normalizes each crop and can register/upload it through the API.", "Implemented"),
        ("Image normalization", "Rejects poor inputs, rescales each image to the canonical physical resolution and prepares it for alignment.", "Implemented"),
        ("Alignment", "Attempts feature matching, then ECC refinement, with a safe fallback. Failure is recorded as a review reason rather than treated as a clean region.", "Implemented"),
        ("Difference detection", "Uses colour or grey comparison, optional lighting compensation, blur, Otsu thresholding with a minimum floor, morphology and contours.", "Implemented"),
        ("Stitching", "Places regions from physical positions, refines joins from the overlap strip and feathers seams.", "Implemented; not the central dashboard artifact"),
        ("Evaluation", "Builds synthetic cases and reports recall, precision, false alarms, confusion matrix and optional threshold suggestions.", "Implemented"),
    ], widths=[1.35, 3.9, 1.7], font_size=8.7)
    add_heading(doc, "4.2 CV data flow", 2)
    add_flow(doc, ["Capture", "Normalize", "Align to golden", "Light/colour difference", "Blob candidates", "Board-mm merge"], [PALE_BLUE, PALE_BLUE, PALE_AMBER, PALE_AMBER, PALE_GREEN, PALE_GREEN])
    add_caption(doc, "Figure 3. CV runs independently for every region. The output is a set of visual-difference candidates, not an asserted defect class.")
    add_heading(doc, "4.3 Why colour-aware, lighting-matched comparison", 2)
    add_paragraph(doc, "A purely greyscale comparison can miss a defect whose brightness resembles the surrounding material but whose colour differs. The current settings therefore compare in CIE Lab colour space. The code can also fit a modest global gain and offset from the valid aligned pixels, so a uniform illumination change does not turn an otherwise clean board into thousands of false differences. These behaviours are configuration switches, not hard-coded assumptions.")
    add_heading(doc, "4.4 Cloud state: prepared, not live in the default runtime", 2)
    add_paragraph(doc, "The repository has S3 and DynamoDB wrappers, configurable via environment variables. They create clients lazily, convert floats to DynamoDB decimals and support paginated inspection history. However, backend/main.py intentionally uses a local storage directory and Python dictionaries today. That means data disappears after a backend restart, and image URLs are local /files paths rather than S3 pre-signed URLs.")
    add_table(doc, ["Planned cloud responsibility", "What is in code", "What is not wired yet"], [
        ("Image object store", "S3 upload/download/list/delete helpers; S3-style storage-key layout is already used locally.", "Selecting the S3 helper from the live backend and returning pre-signed URLs."),
        ("Records", "DynamoDB item helpers plus a board-history query using a configurable index.", "Persisting board/inspection state from FastAPI and restoring it after restart."),
        ("Model registry", "Models table helper and environment-configurable names.", "Model artifact upload/download and a live ONNX loader."),
    ], widths=[1.65, 2.8, 2.55])


def backend(doc):
    add_heading(doc, "5. M4: backend service and inspection lifecycle", 1)
    add_paragraph(doc, "The backend is a FastAPI application. It is both the contract boundary for external clients and the orchestrator of inspection work. Its local state is protected with a lock because file uploads, background processing and sorting confirmation can overlap.")
    add_heading(doc, "5.1 Inspection lifecycle", 2)
    add_flow(doc, ["registered board", "receiving", "inspecting", "done", "sorted"], [PALE_BLUE, PALE_BLUE, PALE_AMBER, PALE_GREEN, PALE_GREEN])
    add_caption(doc, "Figure 4. Normal lifecycle. An error state can be retried after the underlying issue is fixed.")
    add_table(doc, ["Step", "Endpoint or function", "What the backend guarantees"], [
        ("Plan a board", "POST /boards; GET /scan-plan", "Validates board ID and physical dimensions, creates an immutable plan copy for the board."),
        ("Register goldens", "POST /boards/{id}/references", "Validates image type, resolution, position and region number; records a local storage key."),
        ("Open inspection", "POST /inspections", "Creates a unique inspection ID, status receiving and a copy of the board plan."),
        ("Receive regions", "POST /inspections/{id}/regions", "Checks file signature, size, position tolerance, required resolution and actual neighbour overlap."),
        ("Run inspection", "POST /inspections/{id}/run", "Requires every planned capture and golden reference, then starts background processing and returns 202."),
        ("Read result", "GET /inspections/{id}", "Returns status, decision, reasons, AI defects, CV candidates, timings, annotated-image URLs and sorting data."),
        ("Record tray", "POST /inspections/{id}/sorted", "Only accepts a tray that matches the decision rule; REVIEW must use FAIL."),
    ], widths=[1.12, 2.1, 3.8], font_size=8.4)
    add_heading(doc, "5.2 Processing inside POST /run", 2)
    add_flow(doc, ["Load regions + goldens", "OpenCV inspection", "AI stub", "Locate boxes in mm", "Decide", "Save annotations"], [PALE_BLUE, PALE_AMBER, PALE_AMBER, PALE_BLUE, PALE_GREEN, PALE_GREEN])
    add_caption(doc, "Figure 5. process_inspection() runs in a FastAPI background task after the service accepts a complete inspection.")
    add_bullet(doc, "OpenCV result. ", "The service keeps raw CV candidates in a separate field. It does not pretend that a visual difference has a classified defect type.")
    add_bullet(doc, "AI result. ", "mock_ai_inspect() is currently the extension point for M2. machine.yaml can force PASS, FAIL or REVIEW for demos; a null setting chooses a seeded/random mock outcome.")
    add_bullet(doc, "Location conversion. ", "AI boxes are originally in capture pixels. The backend adds bbox_mm from each region's actual camera position and scale, then merges duplicated same-class observations across overlap.")
    add_bullet(doc, "Annotations. ", "The backend draws CV and AI boxes onto aligned/canonical images and saves one local annotated image per region for the dashboard.")
    add_heading(doc, "5.3 Decision policy", 2)
    add_table(doc, ["Evidence", "Decision", "Reason"], [
        ("Any AI defect at or above its global or class-specific fail threshold", "FAIL", "A classified high-confidence defect is an automatic reject."),
        ("AI defect below the fail threshold but at or above the minimum threshold", "REVIEW", "Evidence exists but is not strong enough to reject automatically."),
        ("CV difference with no overlapping AI defect", "REVIEW", "The golden-reference comparison sees a change that AI has not explained."),
        ("Region cannot be aligned", "REVIEW", "The system cannot verify that region safely."),
        ("No remaining evidence", "PASS", "Only when no classification, CV or alignment concern remains."),
    ], widths=[3.65, 1.05, 2.3], font_size=8.8)
    add_callout(doc, "Safety principle", "The running code chooses a false review over a false pass. A crash still produces the error status rather than inventing a review decision; callers must handle it explicitly.", PALE_AMBER, AMBER)


def simulation(doc):
    add_heading(doc, "6. M1: simulation from board image to sorted tray", 1)
    add_paragraph(doc, "The simulator is not a mocked API caller. It is a machine model that creates boards, produces camera frames using the same scan-plan logic as the service, uploads real images and drives a physical-style state machine around the backend result.")
    add_heading(doc, "6.1 Inputs and board creation", 2)
    add_table(doc, ["Source", "What it contributes", "Notes"], [
        ("Synthetic BoardBuilder", "Creates a clean board image, optionally inserts known defects and writes ground truth in board millimetres.", "Useful for reproducible functional testing without datasets."),
        ("DeepPCBSource", "Finds template/test pairs from a DeepPCB checkout and converts annotation information to the same board format.", "Dataset must be supplied locally; it is not bundled in this repository."),
        ("Golden image", "The clean design image used to upload reference regions once per board design.", "Reference camera has effects and position error disabled."),
        ("Test image", "The board image that the virtual camera scans for an inspection.", "Can include known injected or dataset defects."),
    ], widths=[1.5, 3.5, 2.0])
    add_heading(doc, "6.2 Machine state flow", 2)
    add_flow(doc, ["TO_STATION", "SCANNING", "TO_SORTER", "AT_SORTER", "PASS_EXIT or REJECTING", "CONFIRMING"], [PALE_BLUE, PALE_AMBER, PALE_BLUE, PALE_AMBER, PALE_GREEN, PALE_GREEN])
    add_caption(doc, "Figure 6. Simplified IntegratedSimulator states. The belt is stopped during scanning and while the reject servo is active.")
    add_table(doc, ["Stage", "Implemented behaviour", "Why it exists"], [
        ("IR and stop", "When the board leading edge crosses the IR position, the simulator chooses 0 to allowed-max overshoot and sets the scan stop.", "It tests that the backend accepts realistic motion error while the plan retains enough overlap."),
        ("Scan", "ScanController moves the X-axis camera to each plan position, waits to settle, captures a frame and stores region metadata.", "The captured positions, not fixed pixel offsets, become upload scan_x_mm values."),
        ("Backend work", "A worker thread creates an inspection, uploads all captures and waits for FastAPI to return a decision while the board travels toward the sorter.", "The belt model and service processing can overlap without blocking the UI loop."),
        ("Sort", "PASS continues; FAIL and REVIEW invoke ServoController, which extends, rejects, returns and then confirms the recorded tray.", "It models the required physical rule that REVIEW goes to the FAIL tray."),
        ("Report", "The runner writes JSON containing ground truth, expected/actual decision, CV count, review reasons, timings and backend result.", "Batch evaluation can compare the system outcome to known board truth."),
    ], widths=[1.1, 3.65, 2.25], font_size=8.6)
    add_heading(doc, "6.3 Camera realism", 2)
    add_paragraph(doc, "VirtualCamera uses the shared scan planner, then crops physical camera windows from the board world. ImageEffects can add noise, blur and rotation. The camera carries overshoot and skew values through capture metadata, allowing alignment and overlap safeguards to be exercised rather than merely assumed.")
    add_heading(doc, "6.4 Batch and visual modes", 2)
    add_bullet(doc, "Batch mode. ", "Runs multiple boards through the real backend, records reports and calculates confusion-matrix-style metrics from ground truth and returned CV/AI evidence.")
    add_bullet(doc, "2D visual mode. ", "Uses pygame to show the production line directly on the local machine.")
    add_bullet(doc, "3D dashboard mode. ", "Starts a small HTTP state service. The dashboard polls /state about 16 times per second, loads board/preview images and sends start/pause commands to /control.")


def data_flow(doc):
    add_heading(doc, "7. End-to-end data flow", 1)
    add_paragraph(doc, "This is the operational story a newcomer should be able to trace. The numbered steps correspond to concrete objects and API calls in the repository.")
    add_table(doc, ["#", "Producer", "Data passed", "Consumer", "Purpose"], [
        ("1", "Board builder", "board_id, dimensions, clean image, test image, ground truth", "InspectionRunner", "Defines the physical board and expected outcome."),
        ("2", "InspectionRunner", "POST /boards plus one reference image per plan region", "FastAPI", "Registers the design and golden references."),
        ("3", "VirtualCamera / ScanController", "region image, region_no, planned_x_mm, scan_x_mm", "InspectionRunner", "Models the real camera acquisition."),
        ("4", "InspectionRunner", "POST /inspections then POST /regions for every capture", "FastAPI", "Transfers a complete inspection while preserving actual position."),
        ("5", "FastAPI", "stored region + matching golden reference", "inspection package", "Normalizes, aligns and finds visual differences."),
        ("6", "FastAPI", "CV candidates plus mock AI defects", "decision policy", "Selects PASS, FAIL or REVIEW and stores reasons."),
        ("7", "FastAPI", "decision, timings, annotation keys", "InspectionRunner", "Lets the simulator drive the physical tray action."),
        ("8", "ServoController", "POST /sorted with PASS or FAIL tray", "FastAPI", "Records the simulated physical disposition."),
        ("9", "Backend and state server", "inspection history / stats; live state / preview", "Next.js dashboard", "Shows business results and 3D machine progress."),
    ], widths=[0.35, 1.45, 2.35, 1.2, 1.3], font_size=8.1)
    add_heading(doc, "7.1 Storage-key flow", 2)
    add_flow(doc, ["references/{board}/region_n", "inspections/{id}/region_n", "inspections/{id}/annotated/region_n"], [PALE_GREEN, PALE_BLUE, PALE_AMBER])
    add_caption(doc, "Figure 7. Storage keys already use the S3-shaped layout even though the current runtime saves them below the local storage/ directory.")
    add_heading(doc, "7.2 Concurrency and state ownership", 2)
    add_paragraph(doc, "FastAPI owns the inspection record and uses STATE_LOCK for lifecycle transitions. The simulator owns machine position/state and keeps backend calls in worker threads. The dashboard does not mutate inspection state except indirectly through simulator start/pause controls on the state server. This split avoids the dashboard becoming a second machine controller.")


def configuration_and_api(doc):
    add_heading(doc, "8. Configuration, contracts and extension points", 1)
    add_heading(doc, "8.1 machine.yaml is a shared contract", 2)
    add_paragraph(doc, "The configuration is intentionally shared across M1, M3 and M4. Changing it changes the planner, simulated timings, camera acceptance rules and CV behaviour together. A calibration change should therefore be reviewed as an integration change, not a local tuning edit.")
    add_table(doc, ["Section", "Consumers", "Examples"], [
        ("camera", "scan_plan, simulator", "Resolution, mm/px, overlap, travel, speed, settle time and repeatability."),
        ("conveyor and servo", "integrated simulator", "Belt speed, sensor-to-stop distance, reject distance, board spacing and servo travel times."),
        ("processing", "backend, inspection", "Canonical and minimum resolution plus maximum accepted camera-position error."),
        ("cv", "defect_detection", "Difference floor, blob area, blur, morphology, colour comparison, lighting match and thin features."),
        ("decision and mock", "backend", "Confidence thresholds, optional class overrides and the temporary AI outcome source."),
    ], widths=[1.3, 1.8, 3.6])
    add_heading(doc, "8.2 API map for M1/M3/M4", 2)
    add_table(doc, ["Route", "Use", "Key response data"], [
        ("GET /camera; GET /scan-plan", "Read calibration or preview a board plan before registration.", "FOV, regions, positions, overlap, size limits."),
        ("POST /boards; GET /boards/{id}/scan-plan", "Register a design and retrieve the exact backend plan.", "Board ID, total regions, plan copy."),
        ("POST /boards/{id}/references", "Upload a planned golden reference region.", "Image geometry and storage key."),
        ("POST /inspections; POST /inspections/{id}/regions", "Start a run and deliver each capture.", "Inspection status, regions_received, validated geometry."),
        ("POST /inspections/{id}/run; GET /inspections/{id}", "Start background processing and poll progress/result.", "Decision, reasons, defects, CV candidates, timings, annotated URLs."),
        ("POST /inspections/{id}/sorted; GET /stats", "Confirm tray disposition and power dashboard summaries.", "Sorted tray/time; aggregate decision and defect counts."),
    ], widths=[2.2, 2.4, 2.1], font_size=8.3)
    add_heading(doc, "8.3 Safe extension points", 2)
    add_bullet(doc, "Replace mock AI at one seam. ", "Replace mock_ai_inspect() with an adapter that returns the same defects/model_version shape. Keep bounding boxes in uploaded region pixels; the backend will convert them to board millimetres.")
    add_bullet(doc, "Move storage without breaking clients. ", "Keep storage keys stable and change the backend's implementation from local files to S3. Consumers should continue using image_url fields, not construct paths themselves.")
    add_bullet(doc, "Tune CV through settings and evaluation. ", "Do not hard-code a threshold in a random call site. Change the cv section, run the evaluation command on representative cases and record why a threshold moved.")


def operations(doc):
    add_heading(doc, "9. Newcomer operating guide", 1)
    add_paragraph(doc, "The commands below describe the intended local workflow. Dependencies must be installed first from the root and sim requirement files, and the dashboard maintains its own Node dependencies.")
    add_heading(doc, "9.1 Bring up the local system", 2)
    add_code_paragraph(doc, "python -m pip install -r requirements.txt -r sim/requirements.txt")
    add_code_paragraph(doc, "uvicorn backend.main:app --reload")
    add_code_paragraph(doc, "python -m sim visual --view 3d --boards 6")
    add_code_paragraph(doc, "cd dashboard; npm install; npm run dev")
    add_paragraph(doc, "Run the backend first. The simulator uses http://127.0.0.1:8000 by default. The dashboard normally uses the backend URL plus the simulator state URL in dashboard/.env.example. The 3D page can point at another simulator with a ?sim=http://host:port parameter.")
    add_heading(doc, "9.2 Recommended first trace", 2)
    for item in [
        "Read config/machine.yaml and run python -m inspection.scan_plan 53 27 to see the physical plan.",
        "Open contracts/api.md and inspect the board, region and inspection-result examples.",
        "Start one simulator board, then watch its inspection change from receiving to inspecting to done through GET /inspections/{id} or the dashboard.",
        "Open the saved inspection report in sim/output/inspections and compare its ground truth to the backend result.",
        "Use an injected defect and verify that a visible CV difference becomes REVIEW unless a real AI classifier explains it.",
    ]:
        p = doc.add_paragraph(style="List Number")
        p.paragraph_format.space_after = Pt(3)
        add_run(p, item)
    add_heading(doc, "9.3 Tests and checks", 2)
    add_table(doc, ["Check", "What it covers", "Command or location"], [
        ("API tests", "Plans, image validation, overlap, lifecycle, CV review behaviour, thresholds and retrying failures.", "python -m pytest backend/tests/test_api.py -q"),
        ("Syntax check", "Python module parsing without running integrations.", "python -m compileall -q backend inspection sim"),
        ("CV evaluation", "Synthetic-board comparisons, sweeps, lighting variation and threshold calibration suggestions.", "python -m inspection.evaluate --sweep --lighting-jitter"),
        ("Dashboard", "Static lint/build when Node dependencies are installed.", "npm run lint; npm run build in dashboard/"),
    ], widths=[1.25, 3.9, 2.15], font_size=8.5)


def limitations(doc):
    add_heading(doc, "10. Current status, limitations and honest demo language", 1)
    add_table(doc, ["Area", "Implemented now", "Do not claim yet"], [
        ("Persistence", "Local image files and in-memory records with S3-shaped keys.", "Durable S3/DynamoDB-backed production persistence or restart recovery."),
        ("AI", "A stable integration seam and configurable mock result that exercises decision paths.", "A trained YOLO/ONNX model running inside the service."),
        ("Decision", "Conservative PASS/FAIL/REVIEW policy with CV safety net.", "Validated combined CV+AI accuracy or production thresholds."),
        ("Simulation", "One-board-at-a-time primary flow, physical timing, camera error, sorting, reports and live visualization.", "Validated control of real hardware or proven multi-board throughput."),
        ("Cloud", "Configurable helper modules and data layout compatible with future cloud storage.", "IAM-tested least-privilege deployment, budget evidence or Lambda packaging."),
        ("Metrics", "Test and evaluation utilities plus simulator reports.", "Final benchmark figures without actually running the selected dataset/batch in the target environment."),
    ], widths=[1.25, 3.0, 3.05], font_size=8.6)
    add_heading(doc, "10.1 Recommended next integration order", 2)
    for title, body in [
        ("1. Lock an AI adapter contract", "Make the ONNX/YOLO wrapper return the same shape as mock_ai_inspect(), then add deterministic tests for pixel-to-board conversion and decision thresholds."),
        ("2. Move persistence behind an interface", "Use the existing storage keys and AWS helpers, but keep the backend's validation and response shapes unchanged. Add an explicit local-vs-cloud configuration switch."),
        ("3. Add failure policy before hardware-like batching", "Decide whether service errors are retried, quarantined or surfaced as an operator task. Do not convert crashes into PASS."),
        ("4. Validate with a recorded batch", "Run the simulator on agreed data, keep the reports and compare the board truth, CV candidates, AI detections and final tray result."),
    ]:
        add_bullet(doc, title + ". ", body)
    add_callout(doc, "Core invariant", "No module should invent its own scan positions, defect vocabulary or storage-key format. Use the shared planner, contracts and configuration so a board moves consistently from image generation to dashboard result.", PALE_GREEN, GREEN)


def source_map(doc):
    add_heading(doc, "Appendix A. Code map", 1)
    add_table(doc, ["Path", "Role", "Start here when..."], [
        ("config/machine.yaml", "Shared calibration, motion, CV and decision configuration.", "A physical/tuning assumption changes."),
        ("contracts/api.md", "Human-readable API contract and lifecycle semantics.", "An endpoint or JSON field is unclear."),
        ("inspection/scan_plan.py", "Single source of truth for physical planning and board-coordinate helpers.", "Board size, overlap or region coordinates change."),
        ("inspection/preprocess.py", "Validation, normalization and alignment.", "A capture/reference pair aligns poorly."),
        ("inspection/defect_detection.py", "Configurable visual-difference extraction.", "CV thresholding or false alarms need tuning."),
        ("inspection/inspection.py", "Multi-region CV orchestration and duplicate handling.", "CV needs a new region-level output."),
        ("backend/main.py", "FastAPI routes, local storage and inspection orchestration.", "Lifecycle, decision, response or validation changes."),
        ("backend/aws/", "Prepared S3 and DynamoDB adapter functions.", "Cloud persistence is being wired in."),
        ("sim/inspection_runner.py", "Bridge from simulator to FastAPI.", "A simulated capture does not become an inspection."),
        ("sim/integrated.py", "Conveyor/scan/sort state machine and live snapshot.", "Machine stage transitions or dashboard state are wrong."),
        ("sim/state_server.py", "HTTP state and control surface for the 3D dashboard.", "Live visualization cannot connect."),
        ("sim/batch_runner.py", "Batch execution and metrics.", "You need reproducible system-level validation."),
    ], widths=[2.1, 2.55, 2.65], font_size=8.35)
    add_heading(doc, "Appendix B. Handoff checklist", 1)
    for item in [
        "Read the configuration and scan planner before changing coordinates or capture count.",
        "Preserve the distinction between CV candidates and classified AI defects.",
        "Preserve REVIEW as a physically rejected tray outcome.",
        "Keep API response shapes stable when moving from local storage to AWS.",
        "Use reports and tests to verify end-to-end changes; do not rely on dashboard appearance alone.",
        "Document any new calibration value, threshold or model version with its evaluation evidence.",
    ]:
        p = doc.add_paragraph(style="List Bullet")
        p.paragraph_format.space_after = Pt(3)
        add_run(p, item)
    add_paragraph(doc, "End of handoff.", before=12, after=0, align=WD_ALIGN_PARAGRAPH.CENTER)


def main():
    OUT.parent.mkdir(parents=True, exist_ok=True)
    doc = setup_document()
    title_page(doc)
    add_contents(doc)
    architecture(doc)
    chronology(doc)
    scan_planning(doc)
    cloud_cv(doc)
    backend(doc)
    simulation(doc)
    data_flow(doc)
    configuration_and_api(doc)
    operations(doc)
    limitations(doc)
    source_map(doc)
    doc.save(OUT)
    print(OUT.resolve())


if __name__ == "__main__":
    main()
