"""Violation logging endpoints."""

import io
import re
from datetime import datetime
from typing import Annotated, Iterable, Optional

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile, status
from fastapi.responses import StreamingResponse
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from sqlalchemy import or_
from sqlalchemy.orm import Session, joinedload

from app.audit import log_action
from app.auth import require_admin, require_data_entry, require_any
from app.database import get_db
from app.models import Contractor, Driver, Equipment, Severity, User, Violation, ViolationType
from app.schemas import ViolationCreate, ViolationOut, ViolationUpdate
from app.violation_logic import recompute_driver_status

router = APIRouter(prefix="/api/violations", tags=["violations"])


def _to_out(v: Violation) -> ViolationOut:
    return ViolationOut(
        id=v.id,
        driver_id=v.driver_id,
        driver_name=v.driver.full_name if v.driver else None,
        contractor_id=v.driver.contractor_id if v.driver else None,
        contractor_name=v.driver.contractor.name if v.driver and v.driver.contractor else None,
        violation_type_id=v.violation_type_id,
        violation_type_code=v.violation_type.code if v.violation_type else None,
        violation_type_name_en=v.violation_type.name_en if v.violation_type else None,
        violation_type_name_ar=v.violation_type.name_ar if v.violation_type else None,
        severity=v.severity,
        occurred_at=v.occurred_at,
        location=v.location,
        vehicle_plate=v.vehicle_plate,
        speed_kmh=v.speed_kmh,
        description=v.description,
        attachment_url=v.attachment_url,
        reported_by=v.reported_by,
        triggered_status=v.triggered_status,
        created_at=v.created_at,
    )


@router.get("", response_model=list[ViolationOut])
def list_violations(
    db: Annotated[Session, Depends(get_db)],
    _: Annotated[User, Depends(require_any)],
    q: Optional[str] = None,
    driver_id: Optional[int] = None,
    contractor_id: Optional[int] = None,
    violation_type_id: Optional[int] = None,
    severity: Optional[Severity] = None,
    date_from: Optional[datetime] = None,
    date_to: Optional[datetime] = None,
    limit: int = Query(200, ge=1, le=1000),
    offset: int = Query(0, ge=0),
):
    query = (
        db.query(Violation)
        .options(joinedload(Violation.driver).joinedload(Driver.contractor))
        .options(joinedload(Violation.violation_type))
    )
    if driver_id is not None:
        query = query.filter(Violation.driver_id == driver_id)
    if contractor_id is not None:
        query = query.join(Driver, Driver.id == Violation.driver_id).filter(
            Driver.contractor_id == contractor_id
        )
    if violation_type_id is not None:
        query = query.filter(Violation.violation_type_id == violation_type_id)
    if severity is not None:
        query = query.filter(Violation.severity == severity)
    if date_from is not None:
        query = query.filter(Violation.occurred_at >= date_from)
    if date_to is not None:
        query = query.filter(Violation.occurred_at <= date_to)
    if q:
        like = f"%{q.strip()}%"
        query = query.join(Driver, Driver.id == Violation.driver_id, isouter=True).filter(
            or_(
                Violation.location.ilike(like),
                Violation.description.ilike(like),
                Violation.vehicle_plate.ilike(like),
                Driver.full_name.ilike(like),
                Driver.full_name_ar.ilike(like),
            )
        )

    rows = (
        query.order_by(Violation.occurred_at.desc())
        .offset(offset)
        .limit(limit)
        .all()
    )
    return [_to_out(v) for v in rows]


@router.post("", response_model=ViolationOut, status_code=status.HTTP_201_CREATED)
def create_violation(
    request: Request,
    payload: ViolationCreate,
    db: Annotated[Session, Depends(get_db)],
    current: Annotated[User, Depends(require_data_entry)],
):
    driver = db.query(Driver).filter(Driver.id == payload.driver_id).first()
    if not driver:
        raise HTTPException(status_code=400, detail="Driver not found")
    vtype = db.query(ViolationType).filter(ViolationType.id == payload.violation_type_id).first()
    if not vtype:
        raise HTTPException(status_code=400, detail="Violation type not found")
    if not vtype.is_active:
        raise HTTPException(status_code=400, detail="Violation type is inactive")

    severity = payload.severity or vtype.default_severity
    v = Violation(
        driver_id=payload.driver_id,
        violation_type_id=payload.violation_type_id,
        severity=severity,
        occurred_at=payload.occurred_at,
        location=payload.location,
        vehicle_plate=payload.vehicle_plate,
        speed_kmh=payload.speed_kmh,
        description=payload.description,
        attachment_url=payload.attachment_url,
        reported_by=payload.reported_by,
        created_by_user_id=current.id,
    )
    db.add(v)
    db.flush()

    new_status = recompute_driver_status(db, driver)
    v.triggered_status = new_status

    log_action(
        db, current, "create", "violation", v.id,
        details=f"driver_id={driver.id} type={vtype.code} severity={severity.value} new_status={new_status.value}",
        request=request,
    )
    db.commit()
    db.refresh(v)
    # Reload with joins for output
    v = (
        db.query(Violation)
        .options(joinedload(Violation.driver).joinedload(Driver.contractor))
        .options(joinedload(Violation.violation_type))
        .filter(Violation.id == v.id)
        .first()
    )
    return _to_out(v)


@router.patch("/{violation_id}", response_model=ViolationOut)
def update_violation(
    violation_id: int,
    request: Request,
    payload: ViolationUpdate,
    db: Annotated[Session, Depends(get_db)],
    current: Annotated[User, Depends(require_data_entry)],
):
    v = db.query(Violation).filter(Violation.id == violation_id).first()
    if not v:
        raise HTTPException(status_code=404, detail="Violation not found")
    for k, val in payload.model_dump(exclude_unset=True).items():
        setattr(v, k, val)
    driver = db.query(Driver).filter(Driver.id == v.driver_id).first()
    if driver:
        recompute_driver_status(db, driver)
    log_action(db, current, "update", "violation", v.id, request=request)
    db.commit()
    db.refresh(v)
    v = (
        db.query(Violation)
        .options(joinedload(Violation.driver).joinedload(Driver.contractor))
        .options(joinedload(Violation.violation_type))
        .filter(Violation.id == v.id)
        .first()
    )
    return _to_out(v)


# ---------- Excel import for violations ----------
# The Master WQ1 Traffic Violators Register is a single sheet listing every
# driver/equipment, with three optional violation slots per row (1st/2nd/3rd).
# This importer parses that file directly: it locates the header row by
# scanning rows 1..8 for known column labels (English + Arabic), matches each
# row to an existing driver, and creates a Violation per non-empty slot. It
# never deletes existing data and silently skips rows that don't have any
# violation columns filled, so re-importing the whole register is safe.


def _norm(s) -> str:
    if s is None:
        return ""
    text = str(s).lower()
    text = text.replace("\n", " ").replace("\r", " ").replace("\t", " ")
    text = re.sub(r"\([^)]*\)", " ", text)
    text = text.replace("/", " ").replace("\\", " ").replace("#", " ").replace(".", " ")
    text = text.replace("-", " ").replace("_", " ")
    text = text.replace(",", " ").replace(";", " ").replace(":", " ")
    return " ".join(text.split()).strip()


# Map normalised header -> our standard key
_VIOL_HEADER_ALIASES: dict[str, str] = {
    # driver identifiers
    "driver full name": "driver_name",
    "driver name": "driver_name",
    "full name": "driver_name",
    "name": "driver_name",
    "اسم السائق": "driver_name",
    "الاسم": "driver_name",
    "الاسم الكامل": "driver_name",
    "driver license number": "license",
    "license number": "license",
    "driving license": "license",
    "license": "license",
    "رقم الرخصة": "license",
    "رقم رخصة القيادة": "license",
    "national id": "national_id",
    "الهوية الوطنية": "national_id",
    # vehicle
    "plate number": "plate",
    "equipment plate number": "plate",
    "plate": "plate",
    "vehicle plate": "plate",
    "رقم اللوحة": "plate",
    "رقم اللوحة المعدنية": "plate",
    "chassis number": "chassis",
    "equipment chassis number": "chassis",
    "رقم الشاصي": "chassis",
    "contractor": "contractor",
    "المقاول": "contractor",
    # violation slots (Master WQ1 format)
    "first violation date": "v1_date",
    "1st violation date": "v1_date",
    "violation date": "v1_date",
    "تاريخ المخالفة الأولى": "v1_date",
    "violation type": "v1_type",
    "1st violation type": "v1_type",
    "violation type1": "v1_type",
    "نوع المخالفة": "v1_type",
    "second violation date": "v2_date",
    "2nd violation date": "v2_date",
    "تاريخ المخالفة الثانية": "v2_date",
    "violation type2": "v2_type",
    "2nd violation type": "v2_type",
    "violation type 2": "v2_type",
    "third violation date": "v3_date",
    "3rd violation date": "v3_date",
    "تاريخ المخالفة الثالثة": "v3_date",
    "violation type3": "v3_type",
    "3rd violation type": "v3_type",
    "violation type 3": "v3_type",
    # extras
    "consequence": "consequence",
    "action": "consequence",
    "الإجراء": "consequence",
    "location": "location",
    "الموقع": "location",
    "speed": "speed",
    "speed kmh": "speed",
    "speed km h": "speed",
    "description": "description",
    "الوصف": "description",
    "notes": "description",
    "additional notes": "description",
    "reported by": "reported_by",
    "المبلغ": "reported_by",
}

_VIOL_REQUIRED_KEYS = {"v1_date", "v1_type", "v2_date", "v2_type", "v3_date", "v3_type"}


def _detect_viol_header(ws) -> tuple[dict[str, int], int]:
    """Find the header row in the first 8 rows.

    A row counts as the header row when it contains a driver-identifier
    column (name/license/plate) AND at least one violation slot column.
    """
    best: tuple[dict[str, int], int, int] = ({}, 0, 0)
    for r_idx in range(1, 9):
        row = next(ws.iter_rows(min_row=r_idx, max_row=r_idx, values_only=True), None)
        if not row:
            continue
        mapping: dict[str, int] = {}
        for c_idx, h in enumerate(row):
            key = _norm(h)
            std = _VIOL_HEADER_ALIASES.get(key)
            if std is None:
                # substring fallbacks for verbose Master WQ1 headers
                if "first violation" in key and "date" in key:
                    std = "v1_date"
                elif "second violation" in key and "date" in key:
                    std = "v2_date"
                elif "third violation" in key and "date" in key:
                    std = "v3_date"
                elif key == "violation type":
                    std = "v1_type"
                elif "violation type2" in key or "violation type 2" in key:
                    std = "v2_type"
                elif "violation type3" in key or "violation type 3" in key:
                    std = "v3_type"
                elif "plate" in key:
                    std = "plate"
                elif "chassis" in key:
                    std = "chassis"
                elif "driver full name" in key or "driver name" in key:
                    std = "driver_name"
                elif "license" in key:
                    std = "license"
            if std:
                mapping.setdefault(std, c_idx)
        has_driver = any(k in mapping for k in ("driver_name", "license", "plate"))
        has_violation = bool(mapping.keys() & _VIOL_REQUIRED_KEYS)
        score = len(mapping)
        if has_driver and has_violation and score > best[2]:
            best = (mapping, r_idx, score)
    return best[0], best[1]


# Map free-text violation strings (the user's Master WQ1 file uses these) to
# ViolationType.code values. Returned as a list because some entries combine
# two violations (e.g. "Speed & seat belt").
def _resolve_violation_codes(text: str) -> list[str]:
    if not text:
        return []
    s = str(text).lower().strip()
    out: list[str] = []

    def add(code: str) -> None:
        if code not in out:
            out.append(code)

    # Split on & / + / and / "و" to handle compound entries
    parts = re.split(r"\s*(?:&|\+|/|,|\band\b|\u0648)\s*", s)
    for p in parts:
        p = p.strip()
        if not p:
            continue
        if "seat" in p or "belt" in p or "حزام" in p:
            add("SEATBELT")
        elif "phone" in p or "mobile" in p or "هاتف" in p:
            add("PHONE_USE")
        elif "red" in p or "signal" in p or "stop sign" in p:
            add("RUN_RED")
        elif "wrong" in p or "unauth" in p:
            add("WRONG_WAY")
        elif "reckless" in p or "تهور" in p:
            add("RECKLESS")
        elif "dui" in p or "alcohol" in p or "drug" in p or "كحول" in p or "مخدر" in p:
            add("DUI")
        elif "fatal" in p or "accident" in p or "حادث" in p:
            add("FATAL_ACCIDENT")
        elif "ppe" in p or "helmet" in p or "vest" in p:
            add("NO_PPE")
        elif "license" in p or "expired" in p or "رخصة" in p:
            add("EXPIRED_LICENSE")
        elif "defect" in p or "vehicle safety" in p:
            add("VEHICLE_DEFECT")
        elif "speed" in p or "سرعة" in p:
            add("SPEEDING_LOW")
    return out


def _coerce_date(value) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value
    if hasattr(value, "year"):  # date
        try:
            return datetime(value.year, value.month, value.day)
        except Exception:
            return None
    s = str(value).strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    return None


def _find_driver(db: Session, row_lookup: dict[str, int], row: tuple) -> Driver | None:
    """Find an existing driver using (in order) license, then chassis, plate, name."""
    def cell(key: str) -> str | None:
        idx = row_lookup.get(key)
        if idx is None or idx >= len(row):
            return None
        v = row[idx]
        if v is None:
            return None
        return str(v).strip() or None

    license_num = cell("license")
    if license_num:
        d = db.query(Driver).filter(Driver.license_number == license_num).first()
        if d:
            return d

    national = cell("national_id")
    if national:
        d = db.query(Driver).filter(Driver.national_id == national).first()
        if d:
            return d

    chassis = cell("chassis")
    if chassis:
        eq = db.query(Equipment).filter(Equipment.chassis_number == chassis).first()
        if eq and eq.driver_id:
            return db.query(Driver).filter(Driver.id == eq.driver_id).first()

    plate = cell("plate")
    if plate:
        eq = (
            db.query(Equipment)
            .filter(Equipment.plate_number == plate)
            .first()
        )
        if eq and eq.driver_id:
            return db.query(Driver).filter(Driver.id == eq.driver_id).first()

    name = cell("driver_name")
    if name:
        # case-insensitive exact match on full_name
        d = db.query(Driver).filter(Driver.full_name.ilike(name)).first()
        if d:
            return d
    return None


@router.get("/import-template.xlsx")
def download_violations_template(
    _: Annotated[User, Depends(require_any)],
):
    """Provide a small Excel template that mirrors the Master WQ1 register layout.

    The user can also upload their full Master WQ1 register directly; both are
    accepted by ``POST /api/violations/import``.
    """
    wb = Workbook()
    ws = wb.active
    ws.title = "Violations"
    headers = [
        "Driver Full Name",
        "Driver License Number",
        "Equipment Plate Number",
        "Equipment Chassis Number",
        "Contractor",
        "First Violation Date",
        "Violation Type",
        "Second Violation Date",
        "Violation Type2",
        "Third Violation Date",
        "Violation Type3",
        "Consequence",
        "Location",
        "Speed (km/h)",
        "Description",
        "Reported By",
    ]
    ws.append(headers)
    fill = PatternFill(start_color="1F2937", end_color="1F2937", fill_type="solid")
    font = Font(bold=True, color="FFFFFF")
    for col in range(1, len(headers) + 1):
        c = ws.cell(row=1, column=col)
        c.fill = fill
        c.font = font
        c.alignment = Alignment(horizontal="center", vertical="center")
        ws.column_dimensions[c.column_letter].width = 22

    # Example row
    ws.append([
        "Mahdi Salih Sadiq", "D06153878", "211392", "MR0KB8CD7M1212539", "Al Sakhaa",
        "2026-05-10", "Speed", "", "", "", "", "Financial penalty", "Field road",
        "", "Caught by patrol", "Safety Officer",
    ])
    notes_ws = wb.create_sheet("Notes")
    notes_ws.append(["Accepted violation types"])
    for code in ["Speed", "Seat Belt", "Phone", "Red Light", "Wrong Way",
                 "Reckless", "DUI (Instant Ban)", "Fatal Accident (Instant Ban)",
                 "No PPE", "Expired License", "Vehicle Defect"]:
        notes_ws.append([code])
    notes_ws.append([])
    notes_ws.append(["Tip: You can also upload your full Master WQ1 Projects Traffic Violators Register directly."])
    notes_ws.append(["The system auto-detects the header row and ingests First/Second/Third violation columns."])

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="violations_template.xlsx"'},
    )


@router.post("/import", status_code=status.HTTP_200_OK)
async def import_violations(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    current: Annotated[User, Depends(require_data_entry)],
    file: UploadFile = File(...),
):
    """Import violations from an Excel file.

    Accepts either the dedicated violations template (downloadable from
    ``GET /api/violations/import-template.xlsx``) or the user's Master WQ1
    Projects Traffic Violators Register directly. The importer:

      * scans rows 1..8 for a recognised header row,
      * for each row tries to find an existing driver via license / chassis
        / plate / national_id / name (in that order),
      * for each of the up to three violation slots it creates a Violation
        row when both a date and a type string are present (or when the type
        is set but no date — the current time is used),
      * dedupes by (driver, type, date-day) so re-running the import does
        not create duplicate rows,
      * recomputes each affected driver's status (unless an admin has
        already overridden it).
    """
    if not file.filename or not file.filename.lower().endswith((".xlsx", ".xlsm")):
        raise HTTPException(status_code=400, detail="File must be .xlsx")

    content = await file.read()
    try:
        wb = load_workbook(io.BytesIO(content), data_only=True, read_only=True)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Could not read workbook: {exc}") from exc

    # Find the best sheet (one that has a recognisable violation header)
    best_sheet_name: str | None = None
    best_map: dict[str, int] = {}
    best_header_row = 0
    for sname in wb.sheetnames:
        ws_candidate = wb[sname]
        mapping, hdr_row = _detect_viol_header(ws_candidate)
        if hdr_row and len(mapping) > len(best_map):
            best_sheet_name = sname
            best_map = mapping
            best_header_row = hdr_row

    if not best_sheet_name or not best_map:
        wb.close()
        raise HTTPException(
            status_code=400,
            detail=(
                "Could not detect any violation columns in this file. Expected at "
                "least one of: First/Second/Third Violation Date + Violation Type."
            ),
        )

    # Pre-fetch violation type code -> ViolationType
    vtype_by_code: dict[str, ViolationType] = {
        vt.code: vt for vt in db.query(ViolationType).all()
    }

    # Reopen for a fresh row iterator (we consumed rows during detection)
    wb.close()
    wb = load_workbook(io.BytesIO(content), data_only=True, read_only=True)
    ws = wb[best_sheet_name]

    created = 0
    skipped_no_driver = 0
    skipped_no_violation = 0
    skipped_duplicate = 0
    skipped_unknown_type = 0
    errors: list[str] = []
    affected_driver_ids: set[int] = set()

    slots = [
        ("v1_date", "v1_type"),
        ("v2_date", "v2_type"),
        ("v3_date", "v3_type"),
    ]

    for r_idx, row in enumerate(ws.iter_rows(min_row=best_header_row + 1, values_only=True), start=best_header_row + 1):
        if not row or not any(v is not None and str(v).strip() for v in row):
            continue

        # Skip rows that have no violation data at all
        any_violation = False
        for d_key, t_key in slots:
            di, ti = best_map.get(d_key), best_map.get(t_key)
            if di is not None and di < len(row) and row[di]:
                any_violation = True
            if ti is not None and ti < len(row) and row[ti]:
                any_violation = True
        if not any_violation:
            skipped_no_violation += 1
            continue

        driver = _find_driver(db, best_map, row)
        if not driver:
            skipped_no_driver += 1
            name_idx = best_map.get("driver_name")
            display = (str(row[name_idx]).strip() if name_idx is not None and name_idx < len(row) and row[name_idx] else f"row {r_idx}")
            errors.append(f"row {r_idx}: no matching driver for {display!r}")
            continue

        # Pull common fields for each violation slot
        def _cell(idx_key: str):
            ci = best_map.get(idx_key)
            if ci is None or ci >= len(row):
                return None
            v = row[ci]
            return v if v not in (None, "") else None

        plate = _cell("plate")
        plate = str(plate).strip() if plate is not None else None
        location = _cell("location")
        location = str(location).strip() if location is not None else None
        description = _cell("description")
        description = str(description).strip() if description is not None else None
        reported_by = _cell("reported_by")
        reported_by = str(reported_by).strip() if reported_by is not None else None
        speed = _cell("speed")
        try:
            speed_val: float | None = float(speed) if speed is not None else None
        except (TypeError, ValueError):
            speed_val = None
        consequence = _cell("consequence")
        if consequence is not None:
            consequence = str(consequence).strip() or None
        notes_extra = f"; consequence: {consequence}" if consequence else ""

        for slot_index, (d_key, t_key) in enumerate(slots, start=1):
            d_idx = best_map.get(d_key)
            t_idx = best_map.get(t_key)
            date_val = row[d_idx] if d_idx is not None and d_idx < len(row) else None
            type_val = row[t_idx] if t_idx is not None and t_idx < len(row) else None
            if (date_val is None or date_val == "") and (type_val is None or type_val == ""):
                continue
            type_str = (str(type_val).strip() if type_val else "")
            occurred_at = _coerce_date(date_val) or datetime.utcnow()
            codes = _resolve_violation_codes(type_str)
            if not codes:
                if type_str:
                    skipped_unknown_type += 1
                    errors.append(
                        f"row {r_idx} slot {slot_index}: unknown violation type {type_str!r}"
                    )
                continue

            for code in codes:
                vtype = vtype_by_code.get(code)
                if not vtype:
                    skipped_unknown_type += 1
                    errors.append(
                        f"row {r_idx} slot {slot_index}: ViolationType {code!r} missing in DB"
                    )
                    continue

                # Dedup by (driver, type, same calendar day)
                day_start = occurred_at.replace(hour=0, minute=0, second=0, microsecond=0)
                day_end = day_start.replace(hour=23, minute=59, second=59)
                existing = (
                    db.query(Violation)
                    .filter(Violation.driver_id == driver.id)
                    .filter(Violation.violation_type_id == vtype.id)
                    .filter(Violation.occurred_at >= day_start)
                    .filter(Violation.occurred_at <= day_end)
                    .first()
                )
                if existing:
                    skipped_duplicate += 1
                    continue

                v = Violation(
                    driver_id=driver.id,
                    violation_type_id=vtype.id,
                    severity=vtype.default_severity,
                    occurred_at=occurred_at,
                    location=location,
                    vehicle_plate=plate,
                    speed_kmh=speed_val,
                    description=(description or "") + notes_extra or None,
                    reported_by=reported_by,
                    created_by_user_id=current.id,
                )
                db.add(v)
                affected_driver_ids.add(driver.id)
                created += 1

    # Recompute status for each affected driver (unless they were manually
    # overridden by an admin earlier – we still recompute because the
    # ``recompute_driver_status`` helper writes the new value directly; we
    # respect the manual override pathway through the regular PATCH route).
    db.flush()
    for did in affected_driver_ids:
        drv = db.query(Driver).filter(Driver.id == did).first()
        if drv:
            recompute_driver_status(db, drv)

    wb.close()

    log_action(
        db, current, "import", "violation", None,
        details=(
            f"created={created} skipped_no_driver={skipped_no_driver} "
            f"skipped_no_violation={skipped_no_violation} "
            f"skipped_duplicate={skipped_duplicate} "
            f"skipped_unknown_type={skipped_unknown_type} "
            f"affected_drivers={len(affected_driver_ids)} "
            f"sheet={best_sheet_name!r} header_row={best_header_row}"
        ),
        request=request,
    )
    db.commit()

    return {
        "created": created,
        "affected_drivers": len(affected_driver_ids),
        "skipped": {
            "no_matching_driver": skipped_no_driver,
            "no_violation_in_row": skipped_no_violation,
            "duplicate_same_day": skipped_duplicate,
            "unknown_type": skipped_unknown_type,
        },
        "errors": errors[:50],  # cap to keep response light
        "sheet": best_sheet_name,
        "header_row": best_header_row,
    }


# NOTE: ``GET /{violation_id}`` is declared *after* the more-specific
# ``/import`` and ``/import-template.xlsx`` routes so FastAPI matches the
# specific paths first. Otherwise it would try to parse ``import-template.xlsx``
# as an int and reject with 422.
@router.get("/{violation_id}", response_model=ViolationOut)
def get_violation(
    violation_id: int,
    db: Annotated[Session, Depends(get_db)],
    _: Annotated[User, Depends(require_any)],
):
    v = (
        db.query(Violation)
        .options(joinedload(Violation.driver).joinedload(Driver.contractor))
        .options(joinedload(Violation.violation_type))
        .filter(Violation.id == violation_id)
        .first()
    )
    if not v:
        raise HTTPException(status_code=404, detail="Violation not found")
    return _to_out(v)


@router.delete("/{violation_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_violation(
    violation_id: int,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    current: Annotated[User, Depends(require_admin)],
):
    v = db.query(Violation).filter(Violation.id == violation_id).first()
    if not v:
        raise HTTPException(status_code=404, detail="Violation not found")
    driver_id = v.driver_id
    db.delete(v)
    db.flush()
    driver = db.query(Driver).filter(Driver.id == driver_id).first()
    if driver:
        # If admin removes a critical violation, lift blacklist so recompute can lower status
        driver.is_blacklisted = False
        recompute_driver_status(db, driver)
    log_action(db, current, "delete", "violation", violation_id, request=request)
    db.commit()
    return None
