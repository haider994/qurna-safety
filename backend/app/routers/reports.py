"""Report generation: Excel + PDF."""

import io
from datetime import datetime, timezone
from typing import Annotated, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT, TA_RIGHT, TA_CENTER
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (
    Image,
    KeepTogether,
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)
from pathlib import Path
from sqlalchemy.orm import Session, joinedload

from app.auth import require_any
from app.database import get_db
from app.models import Contractor, Driver, User, Violation, ViolationType
from app.pdf_fonts import ar, ensure_arabic_fonts

router = APIRouter(prefix="/api/reports", tags=["reports"])


def _stream_xlsx(wb: Workbook, filename: str) -> StreamingResponse:
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def _header_style(ws, row: int, end_col: int):
    fill = PatternFill(start_color="1F2937", end_color="1F2937", fill_type="solid")
    font = Font(bold=True, color="FFFFFF")
    for col in range(1, end_col + 1):
        c = ws.cell(row=row, column=col)
        c.fill = fill
        c.font = font
        c.alignment = Alignment(horizontal="center", vertical="center")


@router.get("/violations.xlsx")
def export_violations_xlsx(
    db: Annotated[Session, Depends(get_db)],
    _: Annotated[User, Depends(require_any)],
    driver_id: Optional[int] = None,
    contractor_id: Optional[int] = None,
    date_from: Optional[datetime] = None,
    date_to: Optional[datetime] = None,
):
    q = (
        db.query(Violation)
        .options(joinedload(Violation.driver).joinedload(Driver.contractor))
        .options(joinedload(Violation.violation_type))
    )
    if driver_id:
        q = q.filter(Violation.driver_id == driver_id)
    if contractor_id:
        q = q.join(Driver, Driver.id == Violation.driver_id).filter(
            Driver.contractor_id == contractor_id
        )
    if date_from:
        q = q.filter(Violation.occurred_at >= date_from)
    if date_to:
        q = q.filter(Violation.occurred_at <= date_to)
    rows = q.order_by(Violation.occurred_at.desc()).all()

    wb = Workbook()
    ws = wb.active
    ws.title = "Violations"
    headers = [
        "ID",
        "Date/Time",
        "Driver",
        "Contractor",
        "Violation Type",
        "Severity",
        "Location",
        "Vehicle Plate",
        "Speed (km/h)",
        "Reported By",
        "Description",
        "Triggered Status",
    ]
    ws.append(headers)
    _header_style(ws, 1, len(headers))
    for v in rows:
        ws.append([
            v.id,
            v.occurred_at.replace(tzinfo=None) if v.occurred_at else "",
            v.driver.full_name if v.driver else "",
            v.driver.contractor.name if v.driver and v.driver.contractor else "",
            v.violation_type.name_en if v.violation_type else "",
            v.severity.value if v.severity else "",
            v.location or "",
            v.vehicle_plate or "",
            v.speed_kmh if v.speed_kmh is not None else "",
            v.reported_by or "",
            v.description or "",
            v.triggered_status.value if v.triggered_status else "",
        ])
    for col_idx, _ in enumerate(headers, start=1):
        ws.column_dimensions[ws.cell(row=1, column=col_idx).column_letter].width = 20

    return _stream_xlsx(wb, f"violations_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx")


@router.get("/drivers.xlsx")
def export_drivers_xlsx(
    db: Annotated[Session, Depends(get_db)],
    _: Annotated[User, Depends(require_any)],
):
    rows = db.query(Driver).options(joinedload(Driver.contractor)).order_by(Driver.full_name).all()
    wb = Workbook()
    ws = wb.active
    ws.title = "Drivers"
    headers = [
        "ID", "Full Name", "Full Name (AR)", "National ID", "License #",
        "License Expiry", "Defensive Driving Expiry", "Nationality", "Phone",
        "Contractor", "Status", "Blacklisted", "Active", "Notes",
    ]
    ws.append(headers)
    _header_style(ws, 1, len(headers))
    for d in rows:
        from sqlalchemy import func as _f
        count = db.query(_f.count(Violation.id)).filter(Violation.driver_id == d.id).scalar() or 0
        ws.append([
            d.id, d.full_name, d.full_name_ar or "", d.national_id or "", d.license_number or "",
            d.license_expiry.replace(tzinfo=None) if d.license_expiry else "",
            d.defensive_driving_expiry.replace(tzinfo=None) if d.defensive_driving_expiry else "",
            d.nationality or "", d.phone or "",
            d.contractor.name if d.contractor else "",
            d.status.value, "Yes" if d.is_blacklisted else "No",
            "Yes" if d.is_active else "No", d.notes or "",
        ])
    for col_idx in range(1, len(headers) + 1):
        ws.column_dimensions[ws.cell(row=1, column=col_idx).column_letter].width = 20
    return _stream_xlsx(wb, f"drivers_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx")


@router.get("/contractors.xlsx")
def export_contractors_xlsx(
    db: Annotated[Session, Depends(get_db)],
    _: Annotated[User, Depends(require_any)],
):
    from sqlalchemy import func as _f
    rows = db.query(Contractor).order_by(Contractor.name).all()
    wb = Workbook()
    ws = wb.active
    ws.title = "Contractors"
    headers = [
        "ID", "Name", "Name (AR)", "Contact Person", "Phone", "Email",
        "Drivers", "Violating Drivers", "Total Violations", "Blacklisted", "Active",
    ]
    ws.append(headers)
    _header_style(ws, 1, len(headers))
    for c in rows:
        d_count = db.query(_f.count(Driver.id)).filter(Driver.contractor_id == c.id).scalar() or 0
        v_drv = (
            db.query(_f.count(Driver.id.distinct()))
            .join(Violation, Violation.driver_id == Driver.id)
            .filter(Driver.contractor_id == c.id)
            .scalar() or 0
        )
        total_v = (
            db.query(_f.count(Violation.id))
            .join(Driver, Driver.id == Violation.driver_id)
            .filter(Driver.contractor_id == c.id)
            .scalar() or 0
        )
        ws.append([
            c.id, c.name, c.name_ar or "", c.contact_person or "",
            c.contact_phone or "", c.contact_email or "",
            int(d_count), int(v_drv), int(total_v),
            "Yes" if c.is_blacklisted else "No",
            "Yes" if c.is_active else "No",
        ])
    for col_idx in range(1, len(headers) + 1):
        ws.column_dimensions[ws.cell(row=1, column=col_idx).column_letter].width = 20
    return _stream_xlsx(wb, f"contractors_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx")


# ---- PDF helpers ---------------------------------------------------------

_BRAND_DARK = colors.HexColor("#0F172A")
_BRAND_ACCENT = colors.HexColor("#1D4ED8")
_BRAND_AMBER = colors.HexColor("#B45309")
_BRAND_RED = colors.HexColor("#B91C1C")
_BRAND_GREEN = colors.HexColor("#047857")
_BRAND_GRAY = colors.HexColor("#6B7280")
_BRAND_BG = colors.HexColor("#F3F4F6")
_BRAND_BORDER = colors.HexColor("#CBD5E1")
_LOGO_PATH = Path(__file__).resolve().parent.parent / "assets" / "logo.png"


def _fmt_dt(value, with_time: bool = False) -> str:
    """Format datetimes as `YYYY-MM-DD` or `YYYY-MM-DD HH:MM` for English-only reports."""
    if not value:
        return "-"
    try:
        if with_time:
            return value.strftime("%Y-%m-%d %H:%M")
        return value.strftime("%Y-%m-%d")
    except Exception:
        return str(value)


def _expiry_state(value) -> tuple[str, colors.Color]:
    """Return (label, color) describing whether a datetime is valid/expiring/expired."""
    if not value:
        return ("Not set", _BRAND_GRAY)
    now = datetime.now(timezone.utc)
    try:
        days = (value - now).days
    except Exception:
        return ("-", _BRAND_GRAY)
    if days < 0:
        return (f"Expired ({-days}d ago)", _BRAND_RED)
    if days <= 30:
        return (f"Expires in {days}d", _BRAND_AMBER)
    return (f"Valid ({days}d left)", _BRAND_GREEN)


def _draw_page_footer(canvas, doc):
    """Footer painted on every page: brand line + page number."""
    canvas.saveState()
    width = doc.pagesize[0]
    canvas.setStrokeColor(_BRAND_BORDER)
    canvas.setLineWidth(0.5)
    canvas.line(15 * mm, 12 * mm, width - 15 * mm, 12 * mm)
    canvas.setFont("Helvetica", 8)
    canvas.setFillColor(_BRAND_GRAY)
    canvas.drawString(15 * mm, 7 * mm, "Issued by the Safety Department - West Qurna 1 (WQ1)")
    canvas.drawRightString(width - 15 * mm, 7 * mm, f"Page {canvas.getPageNumber()}")
    canvas.restoreState()


def _section_title(text: str, font_bold: str) -> Table:
    """A small dark band used as a section divider in the PDF."""
    tbl = Table([[text]], colWidths=[180 * mm])
    tbl.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), _BRAND_DARK),
        ("TEXTCOLOR", (0, 0), (-1, -1), colors.white),
        ("FONTNAME", (0, 0), (-1, -1), font_bold),
        ("FONTSIZE", (0, 0), (-1, -1), 11),
        ("LEFTPADDING", (0, 0), (-1, -1), 8),
        ("RIGHTPADDING", (0, 0), (-1, -1), 8),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ]))
    return tbl


def _kv_table(pairs: list[tuple[str, str]], font_reg: str, font_bold: str,
              col1_mm: float = 45, col2_mm: float = 50) -> Table:
    """Two-column key/value table used inside profile cards."""
    data = [[k, v if v not in (None, "") else "-"] for k, v in pairs]
    tbl = Table(data, colWidths=[col1_mm * mm, col2_mm * mm])
    tbl.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (0, -1), _BRAND_BG),
        ("FONTNAME", (0, 0), (0, -1), font_bold),
        ("FONTNAME", (1, 0), (1, -1), font_reg),
        ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("TEXTCOLOR", (0, 0), (0, -1), _BRAND_DARK),
        ("TEXTCOLOR", (1, 0), (1, -1), colors.HexColor("#111827")),
        ("GRID", (0, 0), (-1, -1), 0.4, _BRAND_BORDER),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))
    return tbl


@router.get("/driver/{driver_id}.pdf")
def driver_pdf(
    driver_id: int,
    db: Annotated[Session, Depends(get_db)],
    _: Annotated[User, Depends(require_any)],
):
    d = (
        db.query(Driver)
        .options(joinedload(Driver.contractor))
        .filter(Driver.id == driver_id)
        .first()
    )
    if not d:
        raise HTTPException(status_code=404, detail="Driver not found")
    equipments = list(d.equipments) if d.equipments else []
    violations = (
        db.query(Violation)
        .options(joinedload(Violation.violation_type))
        .filter(Violation.driver_id == driver_id)
        .order_by(Violation.occurred_at.desc())
        .all()
    )

    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf, pagesize=A4,
        leftMargin=15 * mm, rightMargin=15 * mm,
        topMargin=14 * mm, bottomMargin=18 * mm,
        title=f"WQ1 Driver Safety Report - {d.full_name}",
        author="West Qurna 1 (WQ1) - Safety Department",
    )
    # Ensure Arabic fonts are registered (kept for other reports); for this report we use Helvetica.
    ensure_arabic_fonts()
    font_reg = "Helvetica"
    font_bold = "Helvetica-Bold"

    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "title", parent=styles["Heading1"], alignment=TA_LEFT,
        textColor=_BRAND_DARK, fontName=font_bold, fontSize=16, leading=20, spaceAfter=0,
    )
    subtitle_style = ParagraphStyle(
        "subtitle", parent=styles["Heading3"], alignment=TA_LEFT,
        textColor=_BRAND_ACCENT, fontName=font_bold, fontSize=10, leading=12, spaceAfter=0,
    )
    meta_style = ParagraphStyle(
        "meta", parent=styles["Normal"], alignment=TA_LEFT,
        textColor=_BRAND_GRAY, fontName=font_reg, fontSize=8, leading=10,
    )
    notes_style = ParagraphStyle(
        "notes", parent=styles["Normal"], fontName=font_reg, fontSize=9, leading=12,
        textColor=colors.HexColor("#111827"),
    )

    story: list = []

    # ---- Header banner: logo + title -----------------------------------
    header_cells: list = []
    if _LOGO_PATH.exists():
        try:
            logo = Image(str(_LOGO_PATH), width=22 * mm, height=22 * mm)
            header_cells.append(logo)
        except Exception:
            header_cells.append(Paragraph("WQ1", title_style))
    else:
        header_cells.append(Paragraph("WQ1", title_style))

    header_text = [
        Paragraph("WEST QURNA 1 (WQ1)", title_style),
        Paragraph("Driver Safety Report", subtitle_style),
        Paragraph(
            f"Generated: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')} | "
            f"Report ID: DRV-{d.id:06d}",
            meta_style,
        ),
    ]
    header_tbl = Table(
        [[header_cells[0], header_text]],
        colWidths=[26 * mm, 154 * mm],
    )
    header_tbl.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
    ]))
    story.append(header_tbl)
    story.append(Spacer(1, 2 * mm))
    rule = Table([[""]], colWidths=[180 * mm], rowHeights=[1])
    rule.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, -1), 1.2, _BRAND_ACCENT)]))
    story.append(rule)
    story.append(Spacer(1, 4 * mm))

    # ---- Status banner -------------------------------------------------
    status_value = d.status.value.upper()
    if d.is_blacklisted or d.status.value == "banned":
        banner_bg, banner_text = _BRAND_RED, "BLACKLISTED / BANNED"
    elif d.status.value == "suspended":
        banner_bg, banner_text = _BRAND_AMBER, "SUSPENDED"
    elif d.status.value == "warning":
        banner_bg, banner_text = colors.HexColor("#D97706"), "WARNING"
    elif d.status.value == "notice":
        banner_bg, banner_text = colors.HexColor("#0891B2"), "NOTICE"
    else:
        banner_bg, banner_text = _BRAND_GREEN, "ACTIVE"
    banner = Table(
        [[f"Current Status: {banner_text}", f"Total Violations: {len(violations)}"]],
        colWidths=[120 * mm, 60 * mm],
    )
    banner.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (0, 0), banner_bg),
        ("BACKGROUND", (1, 0), (1, 0), _BRAND_DARK),
        ("TEXTCOLOR", (0, 0), (-1, -1), colors.white),
        ("FONTNAME", (0, 0), (-1, -1), font_bold),
        ("FONTSIZE", (0, 0), (-1, -1), 11),
        ("ALIGN", (0, 0), (0, 0), "LEFT"),
        ("ALIGN", (1, 0), (1, 0), "RIGHT"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 10),
        ("RIGHTPADDING", (0, 0), (-1, -1), 10),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
    ]))
    story.append(banner)
    story.append(Spacer(1, 6 * mm))

    # ---- Driver profile (two adjacent cards) ---------------------------
    story.append(_section_title("DRIVER PROFILE", font_bold))
    story.append(Spacer(1, 2 * mm))

    personal_pairs = [
        ("Full Name", d.full_name or "-"),
        ("National ID", d.national_id or "-"),
        ("License Number", d.license_number or "-"),
        ("Nationality", d.nationality or "-"),
        ("Phone", d.phone or "-"),
        ("Contractor", d.contractor.name if d.contractor else "-"),
    ]
    admin_pairs = [
        ("Status", status_value),
        ("Blacklisted", "YES" if d.is_blacklisted else "NO"),
        ("Active Record", "YES" if d.is_active else "NO"),
        ("Driver ID", f"DRV-{d.id:06d}"),
        ("Record Created", _fmt_dt(d.created_at, with_time=True)),
        ("Last Updated", _fmt_dt(d.updated_at, with_time=True)),
    ]
    profile = Table(
        [[_kv_table(personal_pairs, font_reg, font_bold),
          _kv_table(admin_pairs, font_reg, font_bold)]],
        colWidths=[90 * mm, 90 * mm],
    )
    profile.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
    ]))
    story.append(profile)
    story.append(Spacer(1, 5 * mm))

    # ---- Compliance & Training ----------------------------------------
    lic_label, lic_color = _expiry_state(d.license_expiry)
    def_label, def_color = _expiry_state(d.defensive_driving_expiry)
    sit_label = "Completed" if d.safety_induction_training_date else "Not recorded"
    sit_color = _BRAND_GREEN if d.safety_induction_training_date else _BRAND_GRAY
    story.append(_section_title("COMPLIANCE & TRAINING", font_bold))
    story.append(Spacer(1, 2 * mm))
    comp_header = ["Requirement", "Date", "Status"]
    comp_rows = [
        comp_header,
        ["Driver License Expiry", _fmt_dt(d.license_expiry), lic_label],
        ["Defensive Driving Expiry", _fmt_dt(d.defensive_driving_expiry), def_label],
        ["Safety Induction Training", _fmt_dt(d.safety_induction_training_date), sit_label],
    ]
    comp_tbl = Table(comp_rows, repeatRows=1,
                     colWidths=[70 * mm, 50 * mm, 60 * mm])
    comp_style = [
        ("BACKGROUND", (0, 0), (-1, 0), _BRAND_DARK),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), font_bold),
        ("FONTNAME", (0, 1), (-1, -1), font_reg),
        ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("GRID", (0, 0), (-1, -1), 0.4, _BRAND_BORDER),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, _BRAND_BG]),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ("TEXTCOLOR", (2, 1), (2, 1), lic_color),
        ("TEXTCOLOR", (2, 2), (2, 2), def_color),
        ("TEXTCOLOR", (2, 3), (2, 3), sit_color),
        ("FONTNAME", (2, 1), (2, -1), font_bold),
    ]
    comp_tbl.setStyle(TableStyle(comp_style))
    story.append(comp_tbl)
    story.append(Spacer(1, 5 * mm))

    # ---- Linked Equipment ---------------------------------------------
    story.append(_section_title("LINKED EQUIPMENT", font_bold))
    story.append(Spacer(1, 2 * mm))
    if not equipments:
        story.append(Paragraph("No equipment linked to this driver.", notes_style))
    else:
        eq_header = ["#", "Equipment Type", "Plate Number", "Chassis Number",
                     "Ownership", "Condition", "IVMS", "Emergency Kit", "Last Inspection"]
        eq_rows = [eq_header]
        for i, e in enumerate(equipments, start=1):
            eq_rows.append([
                str(i),
                (e.equipment_type or "-")[:24],
                e.plate_number or "-",
                (e.chassis_number or "-")[:22],
                (e.ownership or "-"),
                (e.condition or "-"),
                "Yes" if e.ivms_installed else ("No" if e.ivms_installed is False else "-"),
                "Yes" if e.emergency_kit else ("No" if e.emergency_kit is False else "-"),
                _fmt_dt(e.last_inspection_date),
            ])
        eq_tbl = Table(eq_rows, repeatRows=1,
                       colWidths=[8 * mm, 28 * mm, 24 * mm, 32 * mm,
                                  18 * mm, 18 * mm, 14 * mm, 18 * mm, 20 * mm])
        eq_tbl.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), _BRAND_DARK),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("FONTNAME", (0, 0), (-1, 0), font_bold),
            ("FONTNAME", (0, 1), (-1, -1), font_reg),
            ("FONTSIZE", (0, 0), (-1, -1), 8),
            ("GRID", (0, 0), (-1, -1), 0.3, _BRAND_BORDER),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, _BRAND_BG]),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("ALIGN", (0, 0), (0, -1), "CENTER"),
            ("ALIGN", (6, 0), (7, -1), "CENTER"),
            ("LEFTPADDING", (0, 0), (-1, -1), 4),
            ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ]))
        story.append(eq_tbl)
    story.append(Spacer(1, 5 * mm))

    # ---- Violation summary --------------------------------------------
    story.append(_section_title("VIOLATIONS SUMMARY", font_bold))
    story.append(Spacer(1, 2 * mm))
    minor_n = sum(1 for v in violations if v.severity and v.severity.value == "minor")
    major_n = sum(1 for v in violations if v.severity and v.severity.value == "major")
    crit_n = sum(1 for v in violations if v.severity and v.severity.value == "critical")
    last_v = violations[0] if violations else None
    summary_pairs = [
        ("Total Violations", str(len(violations))),
        ("Minor", str(minor_n)),
        ("Major", str(major_n)),
        ("Critical", str(crit_n)),
        ("Last Violation", _fmt_dt(last_v.occurred_at, with_time=True) if last_v else "-"),
        ("Latest Triggered Status",
         last_v.triggered_status.value.upper() if (last_v and last_v.triggered_status) else "-"),
    ]
    summary_tbl = Table(
        [
            [summary_pairs[0][0], summary_pairs[1][0], summary_pairs[2][0],
             summary_pairs[3][0], summary_pairs[4][0], summary_pairs[5][0]],
            [summary_pairs[0][1], summary_pairs[1][1], summary_pairs[2][1],
             summary_pairs[3][1], summary_pairs[4][1], summary_pairs[5][1]],
        ],
        colWidths=[26 * mm, 22 * mm, 22 * mm, 22 * mm, 50 * mm, 38 * mm],
    )
    summary_tbl.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), _BRAND_BG),
        ("FONTNAME", (0, 0), (-1, 0), font_bold),
        ("FONTNAME", (0, 1), (-1, 1), font_bold),
        ("FONTSIZE", (0, 0), (-1, 0), 8),
        ("FONTSIZE", (0, 1), (-1, 1), 12),
        ("TEXTCOLOR", (0, 0), (-1, 0), _BRAND_GRAY),
        ("TEXTCOLOR", (0, 1), (-1, 1), _BRAND_DARK),
        ("TEXTCOLOR", (3, 1), (3, 1), _BRAND_RED if crit_n else _BRAND_DARK),
        ("TEXTCOLOR", (2, 1), (2, 1), _BRAND_AMBER if major_n else _BRAND_DARK),
        ("GRID", (0, 0), (-1, -1), 0.4, _BRAND_BORDER),
        ("ALIGN", (0, 0), (-1, -1), "CENTER"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    story.append(summary_tbl)
    story.append(Spacer(1, 5 * mm))

    # ---- Violation history --------------------------------------------
    story.append(_section_title("VIOLATIONS HISTORY", font_bold))
    story.append(Spacer(1, 2 * mm))
    if not violations:
        story.append(Paragraph("No violations recorded for this driver.", notes_style))
    else:
        v_header = ["#", "Date / Time", "Type", "Severity", "Location",
                    "Plate", "Speed", "Reported By", "Resulting Status"]
        v_rows = [v_header]
        for i, v in enumerate(violations, start=1):
            if v.violation_type:
                vt_label = v.violation_type.name_en or v.violation_type.code
            else:
                vt_label = "-"
            speed_txt = f"{int(v.speed_kmh)} km/h" if v.speed_kmh else "-"
            v_rows.append([
                str(i),
                _fmt_dt(v.occurred_at, with_time=True),
                vt_label,
                (v.severity.value.capitalize() if v.severity else "-"),
                (v.location or "-")[:28],
                v.vehicle_plate or "-",
                speed_txt,
                (v.reported_by or "-")[:18],
                (v.triggered_status.value.upper() if v.triggered_status else "-"),
            ])
        v_tbl = Table(v_rows, repeatRows=1,
                      colWidths=[8 * mm, 26 * mm, 30 * mm, 16 * mm, 30 * mm,
                                 18 * mm, 14 * mm, 22 * mm, 22 * mm])
        v_styles = [
            ("BACKGROUND", (0, 0), (-1, 0), _BRAND_DARK),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("FONTNAME", (0, 0), (-1, 0), font_bold),
            ("FONTNAME", (0, 1), (-1, -1), font_reg),
            ("FONTSIZE", (0, 0), (-1, -1), 8),
            ("GRID", (0, 0), (-1, -1), 0.3, _BRAND_BORDER),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, _BRAND_BG]),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("ALIGN", (0, 0), (0, -1), "CENTER"),
            ("ALIGN", (3, 1), (3, -1), "CENTER"),
            ("ALIGN", (6, 1), (6, -1), "CENTER"),
            ("LEFTPADDING", (0, 0), (-1, -1), 4),
            ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ]
        # Color the Severity column per row
        for ri, v in enumerate(violations, start=1):
            sev = v.severity.value if v.severity else ""
            sc = (
                _BRAND_RED if sev == "critical"
                else _BRAND_AMBER if sev == "major"
                else _BRAND_GREEN if sev == "minor"
                else _BRAND_GRAY
            )
            v_styles.append(("TEXTCOLOR", (3, ri), (3, ri), sc))
            v_styles.append(("FONTNAME", (3, ri), (3, ri), font_bold))
        v_tbl.setStyle(TableStyle(v_styles))
        story.append(v_tbl)

        # Descriptions / Notes block (only if any)
        has_desc = any(v.description for v in violations)
        if has_desc:
            story.append(Spacer(1, 4 * mm))
            story.append(_section_title("VIOLATION NOTES", font_bold))
            story.append(Spacer(1, 2 * mm))
            for i, v in enumerate(violations, start=1):
                if not v.description:
                    continue
                label = (
                    f"<b>#{i}</b> &nbsp; {_fmt_dt(v.occurred_at, with_time=True)} &nbsp; "
                    f"<i>{(v.violation_type.name_en if v.violation_type else '-')}</i>"
                )
                story.append(Paragraph(label, notes_style))
                story.append(Paragraph(v.description, notes_style))
                story.append(Spacer(1, 2 * mm))

    # ---- Driver notes (free-text) -------------------------------------
    if d.notes:
        story.append(Spacer(1, 4 * mm))
        story.append(_section_title("DRIVER NOTES", font_bold))
        story.append(Spacer(1, 2 * mm))
        story.append(Paragraph(d.notes, notes_style))

    doc.build(story, onFirstPage=_draw_page_footer, onLaterPages=_draw_page_footer)
    buf.seek(0)
    return StreamingResponse(
        buf, media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="driver_{driver_id}_report.pdf"'},
    )


@router.get("/contractor/{contractor_id}.pdf")
def contractor_pdf(
    contractor_id: int,
    db: Annotated[Session, Depends(get_db)],
    _: Annotated[User, Depends(require_any)],
):
    from sqlalchemy import func as _f
    c = db.query(Contractor).filter(Contractor.id == contractor_id).first()
    if not c:
        raise HTTPException(status_code=404, detail="Contractor not found")
    drivers = db.query(Driver).filter(Driver.contractor_id == contractor_id).all()
    total_v = (
        db.query(_f.count(Violation.id))
        .join(Driver, Driver.id == Violation.driver_id)
        .filter(Driver.contractor_id == contractor_id)
        .scalar() or 0
    )

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm,
                            topMargin=15 * mm, bottomMargin=15 * mm)
    font_reg, font_bold = ensure_arabic_fonts()
    styles = getSampleStyleSheet()
    title = ParagraphStyle("title", parent=styles["Heading1"], alignment=TA_CENTER,
                           textColor=colors.HexColor("#1F2937"),
                           fontName=font_bold)
    sub = ParagraphStyle("sub", parent=styles["Heading3"], textColor=colors.HexColor("#374151"),
                         fontName=font_bold)
    normal = ParagraphStyle("normal", parent=styles["Normal"], fontName=font_reg)
    story = [
        Paragraph("West Qurna 1 (WQ1) - Contractor Safety Report", title),
        Paragraph(ar("حقل غرب القرنة 1 - تقرير سلامة المقاول"), title),
        Spacer(1, 8 * mm),
    ]

    info = [
        [ar("Contractor / المقاول"), ar(c.name + (f"  ({c.name_ar})" if c.name_ar else ""))],
        ["Contact Person", c.contact_person or "-"],
        ["Phone", c.contact_phone or "-"],
        ["Email", c.contact_email or "-"],
        ["Total Drivers", str(len(drivers))],
        ["Total Violations", str(int(total_v))],
        ["Status", "BLACKLISTED" if c.is_blacklisted else ("ACTIVE" if c.is_active else "INACTIVE")],
        ["Report Date", datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")],
    ]
    t = Table(info, colWidths=[60 * mm, 110 * mm])
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#E5E7EB")),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#9CA3AF")),
        ("FONTNAME", (0, 0), (-1, -1), font_reg),
        ("FONTNAME", (0, 0), (0, -1), font_bold),
        ("FONTSIZE", (0, 0), (-1, -1), 10),
    ]))
    story.append(t)
    story.append(Spacer(1, 8 * mm))

    story.append(Paragraph(ar("Drivers Under This Contractor / السائقون التابعون"), sub))
    story.append(Spacer(1, 3 * mm))

    rows = [["#", "Driver", "License #", "Status", "Violations"]]
    for i, d in enumerate(drivers, start=1):
        v_count = db.query(_f.count(Violation.id)).filter(Violation.driver_id == d.id).scalar() or 0
        rows.append([str(i), ar(d.full_name), d.license_number or "-", d.status.value, str(int(v_count))])
    dt = Table(rows, repeatRows=1, colWidths=[10 * mm, 70 * mm, 35 * mm, 30 * mm, 25 * mm])
    dt.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1F2937")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), font_bold),
        ("FONTNAME", (0, 1), (-1, -1), font_reg),
        ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("GRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#9CA3AF")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F3F4F6")]),
    ]))
    story.append(dt)
    story.append(Spacer(1, 8 * mm))
    story.append(Paragraph(
        "Issued by the Safety Department - West Qurna 1 (WQ1)",
        ParagraphStyle("footer", parent=normal, alignment=TA_CENTER,
                       textColor=colors.HexColor("#6B7280"), fontSize=9,
                       fontName=font_reg),
    ))
    doc.build(story)
    buf.seek(0)
    return StreamingResponse(
        buf, media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="contractor_{contractor_id}_report.pdf"'},
    )
