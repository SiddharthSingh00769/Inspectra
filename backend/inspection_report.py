"""Print-ready inspection records generated on demand, without storing a PDF."""
from io import BytesIO
from xml.sax.saxutils import escape

from PIL import Image as Photo
from reportlab.lib.colors import HexColor, white
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import Image, KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table


INK = HexColor("#112941")
MUTED = HexColor("#50657A")
TEAL = HexColor("#007D79")
PALE = HexColor("#F0F5F8")
WIDTH = A4[0] - 84


def paragraph(value, size=10, colour=INK, bold=False):
    style = ParagraphStyle("report", fontName="Helvetica-Bold" if bold else "Helvetica",
                           fontSize=size, leading=size * 1.35, textColor=colour)
    return Paragraph(escape(str(value)), style)


def evidence(record, image_path):
    """Prefer the complete saved board. Only region annotations can substitute."""
    stitched = (record.get("stitched_image") or {}).get("s3_key")
    keys = list(dict.fromkeys(filter(None, [stitched, *(record.get("annotated_images") or [])])))
    for index, key in enumerate(keys):
        whole = key == stitched or record.get("comparison_mode") == "whole_board"
        label = "Inspected board" if whole else f"Annotated region {index + 1 - bool(stitched)}"
        try:
            with Photo.open(image_path(key)) as photo:
                photo.thumbnail((1500, 900))
                scale = min(WIDTH / photo.width, 218 / photo.height)
                data = BytesIO()
                photo.convert("RGB").save(data, format="JPEG", quality=92, subsampling=0)
                data.seek(0)
                image = Image(data, width=photo.width * scale, height=photo.height * scale)
        except (OSError, ValueError, Photo.DecompressionBombError):
            if whole:
                continue
            yield [paragraph(f"{label} unavailable.", colour=MUTED)]
            continue
        yield [image] if whole else [paragraph(label, 9, MUTED), image]
        if whole:
            return


def inspection_section(record, number, image_path):
    decision = record["decision"]
    colour = HexColor("#B42334" if decision == "FAIL" else "#087653")
    stamp = record["created_at"].replace("T", " ").replace("Z", " UTC")
    title = f"{number}.  {record['board_id']}    /    {record['inspection_id']}"
    header = Table([[paragraph(title, 12, bold=True), paragraph(decision, 11, white, True)]],
                   colWidths=[WIDTH - 68, 68], style=[
                       ("BACKGROUND", (0, 0), (0, 0), PALE),
                       ("BACKGROUND", (1, 0), (1, 0), colour),
                       ("LEFTPADDING", (1, 0), (1, 0), 18),
                       ("TOPPADDING", (0, 0), (-1, -1), 7),
                       ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
                       ("VALIGN", (0, 0), (-1, -1), "MIDDLE")])
    counts = (f"AI detections  {len(record.get('defects') or [])}     /     "
              f"OpenCV findings  {len(record.get('cv_candidates') or [])}")
    if record.get("failure_stage") == "identification":
        counts = "Identification failed"
    elif record.get("unverified_cv_boxes"):
        counts += f"     /     Unverified OpenCV differences (CV?)  {len(record['unverified_cv_boxes'])}"
    block = [header, Spacer(1, 6), paragraph(f"{stamp}     /     {counts}", 10, MUTED)]
    if decision == "FAIL":
        reasons = [record.get("failure_reason"), *(record.get("failure_reasons") or [])]
        for reason in dict.fromkeys(filter(None, reasons)) or ["No reason recorded."]:
            block.extend([Spacer(1, 3), paragraph(reason)])
    images = evidence(record, image_path)
    block.append(Spacer(1, 9))
    block.extend(next(images, [paragraph("Annotated image unavailable.", colour=MUTED)]))
    yield KeepTogether(block)
    for region in images:
        yield KeepTogether([Spacer(1, 10), paragraph(title, 10, bold=True), *region])
    yield Spacer(1, 18)


def inspection_pdf(records, image_path):
    stream = BytesIO()
    passed = sum(record["decision"] == "PASS" for record in records)
    doc = SimpleDocTemplate(stream, pagesize=A4, leftMargin=36, rightMargin=36,
                            topMargin=66, bottomMargin=52, author="Inspectra",
                            title="Inspectra inspection history")

    def frame(canvas, document):
        w, h = A4
        canvas.setFillColor(INK)
        canvas.rect(0, h - 52, w, 52, fill=1, stroke=0)
        canvas.setFillColor(HexColor("#48D6C3"))
        canvas.roundRect(42, h - 34, 15, 15, 3, fill=1, stroke=0)
        canvas.setFillColor(INK)
        canvas.rect(46, h - 30, 7, 7, fill=1, stroke=0)
        canvas.setFillColor(white)
        canvas.setFont("Helvetica-Bold", 16)
        canvas.drawString(65, h - 32, "Inspectra")
        canvas.setFont("Helvetica", 10)
        canvas.drawRightString(w - 42, h - 30, "PCB OPTICAL INSPECTION")
        canvas.setStrokeColor(HexColor("#CBD9E2"))
        canvas.line(42, 42, w - 42, 42)
        canvas.setFillColor(MUTED)
        canvas.setFont("Helvetica", 9)
        canvas.drawString(42, 25, "Inspectra   /   Inspection history")
        canvas.drawRightString(w - 42, 25, f"Page {document.page}")

    story = [
        paragraph("Inspection history", 21, bold=True),
        Spacer(1, 5),
        paragraph(f"{len(records)} total     /     {passed} passed     /     {len(records) - passed} failed",
                  11, TEAL, True),
        Spacer(1, 4),
        paragraph("Red marks show AI detections. Yellow marks show OpenCV differences.", 9, MUTED),
        Spacer(1, 14),
    ]
    for number, record in enumerate(records, 1):
        story.extend(inspection_section(record, number, image_path))
    doc.build(story, onFirstPage=frame, onLaterPages=frame)
    return stream.getvalue()
