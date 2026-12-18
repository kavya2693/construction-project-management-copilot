"""Executive PDF summary and scenario workbook."""

from __future__ import annotations

import io
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

DISCLAIMER = (
    "Planning analysis for a fictional project. Recovery figures are model results, not guarantees. "
    "Pending inspections and approvals are shown as outstanding; nothing in this document approves them or instructs site work."
)


def _safe(v: Any) -> str:
    """Neutralise spreadsheet formula prefixes in text cells."""
    s = "" if v is None else str(v)
    return "'" + s if s[:1] in ("=", "+", "-", "@") and not _numeric(s) else s


def _numeric(s: str) -> bool:
    try:
        float(s)
        return True
    except ValueError:
        return False


def pdf_summary(overview: dict[str, Any], scenarios: list[dict[str, Any]], run: dict[str, Any] | None, generated_by: str) -> bytes:
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=16 * mm,
        rightMargin=16 * mm,
        topMargin=16 * mm,
        bottomMargin=16 * mm,
        title=f"Recovery summary - {overview['name']}",
        author="Project Management Copilot",
    )
    st = getSampleStyleSheet()
    small = ParagraphStyle("small", parent=st["BodyText"], fontSize=8, leading=10, textColor=colors.HexColor("#444444"))
    body = ParagraphStyle("body", parent=st["BodyText"], fontSize=9.5, leading=12.5)
    h = ParagraphStyle("h", parent=st["Heading2"], fontSize=12, spaceBefore=8, spaceAfter=4)
    story: list[Any] = [
        Paragraph(f"Schedule recovery summary: {overview['name']}", st["Title"]),
        Paragraph(
            f"Project {overview['project_id']} &middot; input revision {overview['revision']} &middot; status date {overview['status_date']} &middot; prepared by {generated_by}",
            small,
        ),
        Spacer(1, 6),
        Paragraph(DISCLAIMER, small),
        Paragraph("Position", h),
    ]
    la = overview.get("latest_analysis") or {}
    facts = [
        ["Contract completion", overview["contract_completion"]],
        ["Forecast completion (precedence only)", f"{overview['precedence_forecast_finish']} ({overview['precedence_variance_days']} calendar days late)"],
        ["Forecast completion (with resources)", f"{la.get('resource_forecast_finish', 'not yet analysed')}"],
        ["Approved recovery budget", f"AED {overview['recovery_budget_aed']}"],
        ["Outstanding inspections and gates", str(len(overview["outstanding_gates"]))],
    ]
    story.append(_table(facts, [70 * mm, 105 * mm]))
    if run and run.get("result", {}).get("target_outcome"):
        story += [Paragraph("Answer to the recovery question", h), Paragraph(run["result"]["target_outcome"]["statement"], body)]
        inf = run["result"].get("infeasibility")
        if inf:
            story.append(Paragraph("Blocking constraint groups (isolated sensitivity runs): " + (", ".join(inf.get("blocking_groups", [])) or "none identified"), body))
    if scenarios:
        story.append(Paragraph("Scenarios", h))
        rows: list[list[Any]] = [["Scenario", "Finish", "Recovery (days)", "Residual (days)", "Cost (AED)", "Status"]]
        for sc in scenarios:
            rows.append(
                [
                    Paragraph(f"{sc['label']} (v{sc['version']})", small),
                    sc.get("finish") or "-",
                    str(sc.get("recovery_days", "-")),
                    str(sc.get("residual_delay_days", "-")),
                    sc.get("cost_aed") or "-",
                    Paragraph(sc.get("approval_label") or "-", small),
                ]
            )
        story.append(_table(rows, [54 * mm, 21 * mm, 24 * mm, 23 * mm, 22 * mm, 36 * mm], header=True))
        for sc in scenarios[:3]:
            story.append(Paragraph(f"{sc['label']}: interventions", h))
            items = sc.get("interventions") or []
            if not items:
                story.append(Paragraph("No interventions.", body))
            for it in items[:25]:
                story.append(Paragraph(f"&bull; {it.get('label', '') if isinstance(it, dict) else it}", body))
            if sc.get("controlling"):
                story.append(Paragraph(f"Controlling constraint: {sc['controlling']}", small))
    if overview["outstanding_gates"]:
        story.append(Paragraph("Outstanding inspections and approvals (not approved by this analysis)", h))
        gate_rows: list[list[Any]] = [["Gate", "Name", "Earliest review slot", "Responsible role"]]
        for g in overview["outstanding_gates"][:20]:
            gate_rows.append([g["gate_id"], Paragraph(g["name"], small), g["earliest_review_slot"], Paragraph(g["responsible_role"], small)])
        story.append(_table(gate_rows, [24 * mm, 76 * mm, 32 * mm, 48 * mm], header=True))
    if run:
        story.append(Paragraph("Assumptions", h))
        for a in run.get("assumptions", []):
            story.append(Paragraph(f"&bull; {a}", body))
    doc.build(story)
    return buf.getvalue()


def _table(rows: list[list[Any]], widths: list[float], header: bool = False) -> Table:
    t = Table(rows, colWidths=widths, hAlign="LEFT")
    style: list[Any] = [("FONTSIZE", (0, 0), (-1, -1), 8.5), ("VALIGN", (0, 0), (-1, -1), "TOP"), ("LINEBELOW", (0, 0), (-1, -1), 0.25, colors.HexColor("#cccccc"))]
    if header:
        style += [("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1f3b57")), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white)]
    t.setStyle(TableStyle(style))
    return t


def xlsx_workbook(overview: dict[str, Any], scenarios: list[dict[str, Any]], plans: dict[str, dict[str, Any]], run: dict[str, Any] | None) -> bytes:
    wb = Workbook()
    ws: Any = wb.active
    ws.title = "Summary"
    bold = Font(bold=True)
    head_fill = PatternFill("solid", fgColor="1F3B57")
    ws.append(["Schedule recovery workbook"])
    ws["A1"].font = Font(bold=True, size=13)
    for k, v in [
        ("Project", f"{overview['project_id']} {overview['name']}"),
        ("Input revision", overview["revision"]),
        ("Status date", overview["status_date"]),
        ("Contract completion", overview["contract_completion"]),
        ("Forecast (precedence only)", overview["precedence_forecast_finish"]),
        ("Variance (calendar days)", overview["precedence_variance_days"]),
        ("Approved recovery budget (AED)", float(overview["recovery_budget_aed"])),
        ("Note", DISCLAIMER),
    ]:
        ws.append([k, _safe(v) if isinstance(v, str) else v])
        ws.cell(ws.max_row, 1).font = bold
    ws.column_dimensions["A"].width = 34
    ws.column_dimensions["B"].width = 90

    sc_ws = wb.create_sheet("Scenarios")
    cols = [
        "Scenario id",
        "Label",
        "Version",
        "Input revision",
        "Finish",
        "Recovery (calendar days)",
        "Residual delay (calendar days)",
        "Cost (AED)",
        "Status",
        "Approval label",
        "Scenario hash",
    ]
    sc_ws.append(cols)
    for sc in scenarios:
        sc_ws.append(
            [
                sc["scenario_id"],
                _safe(sc["label"]),
                sc["version"],
                sc["revision"],
                sc.get("finish"),
                sc.get("recovery_days"),
                sc.get("residual_delay_days"),
                float(sc["cost_aed"]) if sc.get("cost_aed") else None,
                sc.get("status"),
                _safe(sc.get("approval_label")),
                sc["scenario_hash"],
            ]
        )
    _header(sc_ws, head_fill, [14, 46, 9, 12, 12, 14, 16, 14, 12, 44, 66])

    cost_ws = wb.create_sheet("Cost lines")
    cost_ws.append(["Scenario id", "Source", "Kind", "Basis", "Cost (AED)"])
    for sid, alt in plans.items():
        for line in alt.get("cost_lines", []):
            cost_ws.append([sid, line.get("source"), line.get("kind"), _safe(line.get("basis")), int(line.get("fils", 0)) / 100])
    _header(cost_ws, head_fill, [14, 16, 18, 70, 14])

    plan_ws = wb.create_sheet("Plan dates")
    plan_ws.append(["Scenario id", "Activity", "Mode", "Start", "Finish"])
    for sid, alt in plans.items():
        p = alt.get("plan_dates") or {}
        for aid, row in sorted(p.items()):
            plan_ws.append([sid, aid, row.get("mode"), row.get("start"), row.get("finish")])
    _header(plan_ws, head_fill, [14, 12, 10, 12, 12])

    as_ws = wb.create_sheet("Assumptions")
    as_ws.append(["Assumption"])
    for a in (run or {}).get("assumptions", []):
        as_ws.append([_safe(a)])
    as_ws.append([])
    as_ws.append(["Outstanding gates (not approved by this analysis)"])
    for g in overview["outstanding_gates"]:
        as_ws.append([_safe(f"{g['gate_id']}: {g['name']} - earliest slot {g['earliest_review_slot']} - {g['responsible_role']}")])
    as_ws.column_dimensions["A"].width = 120
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def _header(ws: Any, fill: PatternFill, widths: list[int]) -> None:
    for i, w in enumerate(widths, start=1):
        c = ws.cell(1, i)
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = fill
        c.alignment = Alignment(wrap_text=True)
        ws.column_dimensions[c.column_letter].width = w
    ws.freeze_panes = "A2"
