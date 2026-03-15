"""
VaultVerify — Response Package Exporter
Takes the reviewed answers JSON and produces:
  • A clean PDF report with approved answers + evidence citations
  • A CSV for import into GRC tools (Vanta, Drata, Tugboat Logic, etc.)
"""

from __future__ import annotations
import csv
import json
import sys
from datetime import datetime
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (
    SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle,
    HRFlowable, KeepTogether,
)
from reportlab.lib.enums import TA_LEFT, TA_CENTER

# ── Styles ─────────────────────────────────────────────────────────────────────

NAVY   = colors.HexColor("#0a1628")
BLUE   = colors.HexColor("#3b82f6")
GREEN  = colors.HexColor("#10b981")
RED    = colors.HexColor("#f43f5e")
AMBER  = colors.HexColor("#f59e0b")
GRAY   = colors.HexColor("#64748b")
LIGHT  = colors.HexColor("#f1f5f9")
WHITE  = colors.white

def _styles() -> dict:
    base = getSampleStyleSheet()
    return {
        "title": ParagraphStyle(
            "VVTitle",
            parent=base["Title"],
            fontName="Helvetica-Bold",
            fontSize=22,
            textColor=NAVY,
            spaceAfter=4,
        ),
        "subtitle": ParagraphStyle(
            "VVSub",
            parent=base["Normal"],
            fontName="Helvetica",
            fontSize=10,
            textColor=GRAY,
            spaceAfter=16,
        ),
        "control": ParagraphStyle(
            "VVControl",
            parent=base["Normal"],
            fontName="Courier-Bold",
            fontSize=9,
            textColor=BLUE,
            spaceAfter=2,
        ),
        "question": ParagraphStyle(
            "VVQ",
            parent=base["Normal"],
            fontName="Helvetica-Bold",
            fontSize=11,
            textColor=NAVY,
            spaceAfter=6,
        ),
        "answer": ParagraphStyle(
            "VVA",
            parent=base["Normal"],
            fontName="Helvetica",
            fontSize=10,
            textColor=colors.HexColor("#1e293b"),
            leading=16,
            spaceAfter=8,
        ),
        "evidence_label": ParagraphStyle(
            "VVEvLabel",
            parent=base["Normal"],
            fontName="Helvetica-Oblique",
            fontSize=8,
            textColor=BLUE,
            spaceAfter=2,
        ),
        "evidence_text": ParagraphStyle(
            "VVEvText",
            parent=base["Normal"],
            fontName="Courier",
            fontSize=8,
            textColor=GRAY,
            leading=12,
            leftIndent=8,
            spaceAfter=4,
        ),
        "unresolved": ParagraphStyle(
            "VVUnres",
            parent=base["Normal"],
            fontName="Helvetica",
            fontSize=10,
            textColor=RED,
            spaceAfter=4,
        ),
        "footer": ParagraphStyle(
            "VVFooter",
            parent=base["Normal"],
            fontName="Helvetica",
            fontSize=8,
            textColor=GRAY,
            alignment=TA_CENTER,
        ),
    }

# ── PDF builder ───────────────────────────────────────────────────────────────

def export_pdf(
    answers: list[dict],
    output_path: str = "vaultverify_response_package.pdf",
    org_name: str = "Your Organization",
    framework: str = "SOC 2 Type II",
) -> str:
    styles   = _styles()
    approved = [a for a in answers if a.get("status") == "approved"]
    rejected = [a for a in answers if a.get("status") == "rejected"]

    doc = SimpleDocTemplate(
        output_path,
        pagesize=A4,
        leftMargin=20*mm,
        rightMargin=20*mm,
        topMargin=20*mm,
        bottomMargin=20*mm,
    )

    story = []

    # ── Cover block
    story.append(Spacer(1, 10*mm))
    story.append(Paragraph("VaultVerify", styles["title"]))
    story.append(Paragraph(
        f"{framework} · Audit Response Package · {org_name}",
        styles["subtitle"],
    ))
    story.append(Paragraph(
        f"Generated: {datetime.now().strftime('%B %d, %Y at %H:%M UTC')}",
        styles["subtitle"],
    ))
    story.append(HRFlowable(width="100%", thickness=1, color=NAVY, spaceAfter=12))

    # ── Summary stats table
    total  = len(answers)
    n_app  = len(approved)
    n_rej  = len(rejected)
    n_ev   = sum(len(a.get("evidence", [])) for a in approved)

    stats_data = [
        ["Total Questions", "Approved", "Unresolved", "Evidence Citations"],
        [str(total), str(n_app), str(n_rej), str(n_ev)],
    ]
    stat_table = Table(stats_data, colWidths=[42*mm]*4)
    stat_table.setStyle(TableStyle([
        ("BACKGROUND",  (0, 0), (-1, 0), NAVY),
        ("TEXTCOLOR",   (0, 0), (-1, 0), WHITE),
        ("FONTNAME",    (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE",    (0, 0), (-1, 0), 9),
        ("BACKGROUND",  (0, 1), (-1, 1), LIGHT),
        ("FONTNAME",    (0, 1), (-1, 1), "Helvetica-Bold"),
        ("FONTSIZE",    (0, 1), (-1, 1), 16),
        ("ALIGN",       (0, 0), (-1, -1), "CENTER"),
        ("VALIGN",      (0, 0), (-1, -1), "MIDDLE"),
        ("ROWBACKGROUNDS", (0, 1), (-1, 1), [LIGHT]),
        ("GRID",        (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
        ("TOPPADDING",  (0, 0), (-1, -1), 8),
        ("BOTTOMPADDING",(0, 0), (-1, -1), 8),
    ]))
    story.append(stat_table)
    story.append(Spacer(1, 10*mm))

    # ── Approved responses
    story.append(Paragraph("Approved Responses", ParagraphStyle(
        "VVSectionHead", fontName="Helvetica-Bold", fontSize=13,
        textColor=GREEN, spaceAfter=8,
    )))

    for a in approved:
        block = []
        block.append(Paragraph(a.get("control_id", "—"), styles["control"]))
        block.append(Paragraph(a.get("question", ""), styles["question"]))
        block.append(Paragraph(a.get("answer", ""), styles["answer"]))

        evidence = a.get("evidence", [])
        if evidence:
            block.append(Paragraph("Evidence Citations:", styles["evidence_label"]))
            for ev in evidence:
                label = f"{ev.get('doc') or ev.get('doc_name','?')}  ·  p.{ev.get('page','?')}  ·  {ev.get('section','—')}"
                block.append(Paragraph(label, styles["evidence_label"]))
                excerpt = ev.get("excerpt", "")[:200] + ("…" if len(ev.get("excerpt","")) > 200 else "")
                block.append(Paragraph(f'"{excerpt}"', styles["evidence_text"]))

        block.append(HRFlowable(width="100%", thickness=0.5, color=colors.HexColor("#e2e8f0"), spaceAfter=8))
        story.append(KeepTogether(block))

    # ── Unresolved
    if rejected:
        story.append(Spacer(1, 6*mm))
        story.append(Paragraph("Unresolved Items", ParagraphStyle(
            "VVUnresHead", fontName="Helvetica-Bold", fontSize=13,
            textColor=RED, spaceAfter=8,
        )))
        for a in rejected:
            block = [
                Paragraph(a.get("control_id", "—"), styles["control"]),
                Paragraph(a.get("question", ""), styles["unresolved"]),
                Paragraph(
                    "⚠ This item was rejected during review and requires rework before submission.",
                    styles["evidence_text"],
                ),
                HRFlowable(width="100%", thickness=0.5, color=colors.HexColor("#fecdd3"), spaceAfter=8),
            ]
            story.append(KeepTogether(block))

    doc.build(story)
    print(f"✓ PDF exported → {output_path}")
    return output_path


# ── CSV builder ───────────────────────────────────────────────────────────────

def export_csv(
    answers: list[dict],
    output_path: str = "vaultverify_response_package.csv",
) -> str:
    approved = [a for a in answers if a.get("status") == "approved"]

    fieldnames = [
        "control_id", "question", "answer",
        "evidence_source_1", "evidence_page_1", "evidence_section_1",
        "evidence_source_2", "evidence_page_2", "evidence_section_2",
        "evidence_count", "grounded",
    ]

    with open(output_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for a in approved:
            ev = a.get("evidence", [])
            row = {
                "control_id":        a.get("control_id", ""),
                "question":          a.get("question", ""),
                "answer":            a.get("answer", ""),
                "evidence_count":    len(ev),
                "grounded":          a.get("grounded", False),
                "evidence_source_1": ev[0].get("doc", "") if len(ev) > 0 else "",
                "evidence_page_1":   ev[0].get("page", "") if len(ev) > 0 else "",
                "evidence_section_1":ev[0].get("section", "") if len(ev) > 0 else "",
                "evidence_source_2": ev[1].get("doc", "") if len(ev) > 1 else "",
                "evidence_page_2":   ev[1].get("page", "") if len(ev) > 1 else "",
                "evidence_section_2":ev[1].get("section", "") if len(ev) > 1 else "",
            }
            writer.writerow(row)

    print(f"✓ CSV exported → {output_path}")
    return output_path


# ── CLI ───────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python exporter.py answers.json [pdf|csv|both]")
        sys.exit(1)

    answers_file = sys.argv[1]
    mode         = sys.argv[2] if len(sys.argv) > 2 else "both"

    with open(answers_file) as f:
        answers = json.load(f)

    if mode in ("pdf", "both"):
        export_pdf(answers)
    if mode in ("csv", "both"):
        export_csv(answers)