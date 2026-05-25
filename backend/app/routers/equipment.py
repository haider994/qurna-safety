"""Equipment management endpoints (vehicles / machinery linked to drivers)."""

import io
from datetime import datetime
from typing import Annotated, Optional

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile, status
from fastapi.responses import StreamingResponse
from openpyxl import Workbook, load_workbook
from sqlalchemy import or_
from sqlalchemy.orm import Session

from pydantic import BaseModel

from app.audit import log_action
from app.auth import require_admin, require_data_entry, require_any
from app.database import get_db
from app.models import Contractor, Driver, DriverStatus, Equipment, User
from app.schemas import EquipmentCreate, EquipmentOut, EquipmentUpdate


class BulkIds(BaseModel):
    ids: list[int]

router = APIRouter(prefix="/api/equipment", tags=["equipment"])


# ----------------------------- helpers --------------------------------

def _to_out(db: Session, e: Equipment) -> EquipmentOut:
    out = EquipmentOut.model_validate(e)
    out.driver_name = e.driver.full_name if e.driver else None
    if e.contractor:
        out.contractor_name = e.contractor.name
    elif e.driver and e.driver.contractor:
        out.contractor_name = e.driver.contractor.name
    return out


def _parse_date(v):
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    if isinstance(v, datetime):
        return v
    s = str(v).strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y", "%Y/%m/%d", "%d-%m-%Y", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    return None


def _parse_bool(v):
    """Best-effort YES/NO/true/false/1/0 -> bool. Returns None on empty."""
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return bool(v)
    s = str(v).strip().lower()
    if not s:
        return None
    if s in {"yes", "y", "true", "1", "t", "نعم", "متوفر", "available"}:
        return True
    if s in {"no", "n", "false", "0", "f", "لا", "غير متوفر"}:
        return False
    return None


def _norm(v):
    """Strip whitespace; return None for empty string."""
    if v is None:
        return None
    s = str(v).strip()
    return s or None


# ----------------------------- list -----------------------------------

@router.get("", response_model=list[EquipmentOut])
def list_equipment(
    db: Annotated[Session, Depends(get_db)],
    _: Annotated[User, Depends(require_any)],
    q: Optional[str] = None,
    contractor_id: Optional[int] = None,
    driver_id: Optional[int] = None,
    condition: Optional[str] = None,
    ownership: Optional[str] = None,
    include_inactive: bool = True,
):
    query = db.query(Equipment)
    if q:
        like = f"%{q.strip()}%"
        query = query.filter(
            or_(
                Equipment.equipment_type.ilike(like),
                Equipment.chassis_number.ilike(like),
                Equipment.plate_number.ilike(like),
                Equipment.project.ilike(like),
            )
        )
    if contractor_id is not None:
        # Match either equipment.contractor_id OR driver.contractor_id
        query = query.outerjoin(Driver, Driver.id == Equipment.driver_id).filter(
            or_(Equipment.contractor_id == contractor_id, Driver.contractor_id == contractor_id)
        )
    if driver_id is not None:
        query = query.filter(Equipment.driver_id == driver_id)
    if condition:
        query = query.filter(Equipment.condition.ilike(condition))
    if ownership:
        query = query.filter(Equipment.ownership.ilike(ownership))
    if not include_inactive:
        query = query.filter(Equipment.is_active.is_(True))
    rows = query.order_by(Equipment.equipment_type, Equipment.id).all()
    return [_to_out(db, e) for e in rows]


# ---------------- Excel import (must come BEFORE /{eq_id} routes) -----

EQUIPMENT_IMPORT_COLUMNS = [
    "equipment_type",        # required
    "chassis_number",
    "plate_number",
    "ownership",             # Company / Private
    "condition",             # Excellent / Good / Fair
    "last_inspection_date",  # YYYY-MM-DD
    "ivms_installed",        # Yes / No
    "emergency_kit",         # Yes / No
    "project",
    "submission_date",       # YYYY-MM-DD
    "driver_full_name",      # name of the driver to link to (will auto-create if needed)
    "driver_license_number",
    "driver_phone",
    "driver_nationality",
    "driver_safety_training_date",
    "contractor_name",       # contractor for both driver + equipment (auto-create)
    "notes",
]


@router.get("/import-template.xlsx", include_in_schema=False)
def equipment_import_template(_: Annotated[User, Depends(require_any)]):
    wb = Workbook()
    ws = wb.active
    ws.title = "Equipment"
    ws.append(EQUIPMENT_IMPORT_COLUMNS)
    ws.append([
        "Hyundai Starex",
        "KMJWA37KBEU566735",
        "57158 / Basra",
        "Company",
        "Excellent",
        "2025-01-15",
        "Yes",
        "Yes",
        "WQ1",
        "2024-12-01",
        "Ali Hussein",
        "DL-123456",
        "+9647700000010",
        "Iraqi",
        "2024-10-01",
        "Example Contracting Co.",
        "Sample notes",
    ])
    for col_idx, _name in enumerate(EQUIPMENT_IMPORT_COLUMNS, start=1):
        ws.column_dimensions[ws.cell(row=1, column=col_idx).column_letter].width = 22
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="equipment_template.xlsx"'},
    )


# ----- Header alias map: user's original WQ1 Excel header style -> our keys -----
# Both English and Arabic variants are accepted. Comparison is case-insensitive
# on the lowercased + stripped + collapsed-whitespace version of the header.
HEADER_ALIASES: dict[str, str] = {
    # equipment_type
    "equipment type": "equipment_type",
    "vehicle type": "equipment_type",
    "machinery type": "equipment_type",
    "type of equipment": "equipment_type",
    "type": "equipment_type",
    "\u0646\u0648\u0639 \u0627\u0644\u0645\u0639\u062f\u0629": "equipment_type",
    "\u0646\u0648\u0639 \u0627\u0644\u0627\u0644\u064a\u0629": "equipment_type",
    # chassis
    "chassis number": "chassis_number",
    "chassis no": "chassis_number",
    "chassis": "chassis_number",
    "equipment chassis number": "chassis_number",
    "equipment chassis": "chassis_number",
    "vin": "chassis_number",
    "vin number": "chassis_number",
    "\u0631\u0642\u0645 \u0627\u0644\u0634\u0627\u0635\u064a": "chassis_number",
    "\u0627\u0644\u0634\u0627\u0635\u064a": "chassis_number",
    # plate
    "plate number": "plate_number",
    "plate no": "plate_number",
    "plate": "plate_number",
    "equipment plate number": "plate_number",
    "equipment plate": "plate_number",
    "license plate": "plate_number",
    "license plate number": "plate_number",
    "\u0631\u0642\u0645 \u0627\u0644\u0644\u0648\u062d\u0629": "plate_number",
    "\u0627\u0644\u0628\u0644\u064a\u062a": "plate_number",
    # ownership
    "ownership": "ownership",
    "owner": "ownership",
    "vehicle ownership": "ownership",
    "equipment ownership": "ownership",
    "\u0627\u0644\u0645\u0644\u0643\u064a\u0629": "ownership",
    # condition
    "condition": "condition",
    "vehicle condition": "condition",
    "equipment condition": "condition",
    "\u0627\u0644\u062d\u0627\u0644\u0629": "condition",
    # last inspection
    "last inspection date": "last_inspection_date",
    "inspection date": "last_inspection_date",
    "last inspection": "last_inspection_date",
    "equipment last inspection date": "last_inspection_date",
    "equipment last inspection": "last_inspection_date",
    # IVMS
    "ivms installed": "ivms_installed",
    "ivms": "ivms_installed",
    # emergency kit
    "emergency kit": "emergency_kit",
    "emergency kit available": "emergency_kit",
    "emergency kit fire extinguisher": "emergency_kit",
    "fire extinguisher": "emergency_kit",
    "\u0639\u062f\u0629 \u0637\u0648\u0627\u0631\u0626": "emergency_kit",
    # project
    "project": "project",
    "\u0627\u0644\u0645\u0634\u0631\u0648\u0639": "project",
    # submission date
    "submission date": "submission_date",
    "date of submission": "submission_date",
    "submitted on": "submission_date",
    "submission": "submission_date",
    # driver name
    "driver full name": "driver_full_name",
    "driver name": "driver_full_name",
    "driver": "driver_full_name",
    "full name": "driver_full_name",
    "name of driver": "driver_full_name",
    "\u0627\u0633\u0645 \u0627\u0644\u0633\u0627\u0626\u0642": "driver_full_name",
    # driver license
    "driver license number": "driver_license_number",
    "driver license": "driver_license_number",
    "license number": "driver_license_number",
    "license no": "driver_license_number",
    "license": "driver_license_number",
    "driving license": "driver_license_number",
    "driving license number": "driver_license_number",
    "\u0631\u0642\u0645 \u0627\u0644\u0631\u062e\u0635\u0629": "driver_license_number",
    # driver phone
    "driver phone": "driver_phone",
    "phone": "driver_phone",
    "phone number": "driver_phone",
    "mobile": "driver_phone",
    "mobile number": "driver_phone",
    # driver nationality
    "driver nationality": "driver_nationality",
    "nationality": "driver_nationality",
    # training date
    "safety training date": "driver_safety_training_date",
    "safety induction date": "driver_safety_training_date",
    "safety induction training date": "driver_safety_training_date",
    "safety induction training": "driver_safety_training_date",
    "safety induction": "driver_safety_training_date",
    "induction date": "driver_safety_training_date",
    "training date": "driver_safety_training_date",
    "training": "driver_safety_training_date",
    "\u062a\u062f\u0631\u064a\u0628 \u0627\u0644\u0633\u0644\u0627\u0645\u0629": "driver_safety_training_date",
    # contractor
    "contractor name": "contractor_name",
    "contractor": "contractor_name",
    "sub contractor": "contractor_name",
    "subcontractor": "contractor_name",
    "company": "contractor_name",
    "\u0627\u0644\u0645\u0642\u0627\u0648\u0644": "contractor_name",
    # notes
    "notes": "notes",
    "remarks": "notes",
    "comment": "notes",
    "comments": "notes",
    "additional notes": "notes",
    "\u0645\u0644\u0627\u062d\u0638\u0627\u062a": "notes",
}


# Standard import keys that should also pass through (underscore form used in our template)
_STANDARD_KEYS = {
    "equipment_type",
    "chassis_number",
    "plate_number",
    "ownership",
    "condition",
    "last_inspection_date",
    "ivms_installed",
    "emergency_kit",
    "project",
    "submission_date",
    "driver_full_name",
    "driver_license_number",
    "driver_phone",
    "driver_nationality",
    "driver_safety_training_date",
    "contractor_name",
    "notes",
}


def _norm_header(s) -> str:
    """Lowercase, strip, collapse whitespace, drop parenthetical clarifications and trailing newlines."""
    if s is None:
        return ""
    text = str(s).lower()
    # Replace newlines with spaces
    text = text.replace("\n", " ").replace("\r", " ").replace("\t", " ")
    # Drop parenthetical content e.g. "(yes/no)", "(company/private)"
    import re as _re
    text = _re.sub(r"\([^)]*\)", " ", text)
    # Replace punctuation that isn't useful
    text = text.replace("/", " ").replace("\\", " ").replace("#", " ").replace(".", " ")
    text = text.replace("-", " ").replace("_", " ")
    text = text.replace(",", " ").replace(";", " ").replace(":", " ")
    text = " ".join(text.split())
    return text.strip()


# Substring fallbacks: ordered list of (substring -> standard key).
# Only used when direct alias lookup fails. The first match wins.
_SUBSTRING_FALLBACKS = [
    ("emergency kit", "emergency_kit"),
    ("ivms", "ivms_installed"),
    ("fire extinguisher", "emergency_kit"),
    ("first aid", "emergency_kit"),
    ("inspection", "last_inspection_date"),
    ("ownership", "ownership"),
    ("condition", "condition"),
    ("chassis", "chassis_number"),
    ("plate", "plate_number"),
    ("equipment type", "equipment_type"),
    ("safety induction", "driver_safety_training_date"),
    ("contractor", "contractor_name"),
    ("driver full name", "driver_full_name"),
    ("driver name", "driver_full_name"),
    ("license number", "driver_license_number"),
    ("driving license", "driver_license_number"),
    ("phone", "driver_phone"),
    ("mobile", "driver_phone"),
    ("nationality", "driver_nationality"),
    ("submission", "submission_date"),
    ("project", "project"),
    ("additional notes", "notes"),
    ("remarks", "notes"),
]


def _lookup_header(key: str) -> str | None:
    """Map a normalised header text to a standard column key."""
    if not key:
        return None
    # Direct alias match
    if key in HEADER_ALIASES:
        return HEADER_ALIASES[key]
    # Match the underscore form against standard keys (after collapsing spaces->underscore)
    key_underscore = key.replace(" ", "_")
    if key_underscore in _STANDARD_KEYS:
        return key_underscore
    # Substring fallbacks for very descriptive headers like
    # "Emergency Kit Fire extinguisher, First aid kit, Reflective triangle"
    for needle, std in _SUBSTRING_FALLBACKS:
        if needle in key:
            return std
    return None


def _detect_header_row(ws) -> tuple[dict[str, int], int]:
    """Scan the first 8 rows; return (header_map, header_row_index_1based).

    Picks the row containing the highest number of recognised headers.
    A row is only treated as a header row if it contains at least 3 known
    headers AND a column mapping to `equipment_type` or `driver_full_name`.
    """
    best: tuple[dict[str, int], int, int] = ({}, 0, 0)
    for r_idx in range(1, 9):
        row = next(ws.iter_rows(min_row=r_idx, max_row=r_idx, values_only=True), None)
        if not row:
            continue
        mapping: dict[str, int] = {}
        for c_idx, h in enumerate(row):
            key = _norm_header(h)
            std = _lookup_header(key)
            if std:
                # prefer leftmost occurrence
                mapping.setdefault(std, c_idx)
        score = len(mapping)
        has_required = "equipment_type" in mapping or "driver_full_name" in mapping
        if has_required and score >= 3 and score > best[2]:
            best = (mapping, r_idx, score)
    return best[0], best[1]


@router.post("/import", status_code=status.HTTP_200_OK)
async def import_equipment(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    current: Annotated[User, Depends(require_data_entry)],
    file: UploadFile = File(...),
):
    if not file.filename or not file.filename.lower().endswith((".xlsx", ".xlsm")):
        raise HTTPException(status_code=400, detail="File must be .xlsx")

    try:
        content = await file.read()
        # read_only=True streams cells lazily instead of loading the whole
        # workbook (styles, data-validations, merged-cells) into memory.
        # The user's WQ1 file otherwise pushes the worker above the 512MB
        # Fly limit and the import is killed by the OOM-killer.
        wb = load_workbook(
            io.BytesIO(content), data_only=True, read_only=True
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Could not read workbook: {exc}") from exc

    # Pick the best worksheet across the workbook (some files have notes/sheets without data).
    # In read_only mode we keep just the chosen sheet name, then reopen so we have
    # a fresh row-iterator (the detection iterator has already consumed rows).
    best_sheet_name: str | None = None
    best_map: dict[str, int] = {}
    best_header_row = 0
    for sname in wb.sheetnames:
        ws_candidate = wb[sname]
        mapping, header_row_idx = _detect_header_row(ws_candidate)
        if header_row_idx and len(mapping) > len(best_map):
            best_sheet_name = sname
            best_map = mapping
            best_header_row = header_row_idx
    # Re-open the workbook so the row iterator starts from the top.
    try:
        wb.close()
    except Exception:
        pass
    wb = load_workbook(io.BytesIO(content), data_only=True, read_only=True)
    best_sheet = wb[best_sheet_name] if best_sheet_name else None
    if best_sheet is None or not best_map:
        raise HTTPException(
            status_code=400,
            detail=(
                "Could not detect a header row. Make sure the sheet contains either "
                "'equipment_type' or 'driver_full_name' headers (or their Arabic/English aliases). "
                "Expected standard headers: " + ", ".join(EQUIPMENT_IMPORT_COLUMNS)
            ),
        )

    ws = best_sheet
    header_map = best_map
    first_data_row = best_header_row + 1

    if "equipment_type" not in header_map and "driver_full_name" not in header_map:
        raise HTTPException(
            status_code=400,
            detail=(
                "Missing required 'equipment_type' or 'driver_full_name' column. Expected headers: "
                + ", ".join(EQUIPMENT_IMPORT_COLUMNS)
            ),
        )

    def cell(row, key):
        idx = header_map.get(key)
        if idx is None or idx >= len(row):
            return None
        return row[idx]

    # In-memory caches so we don't re-fetch each row
    contractors_by_name: dict[str, Contractor] = {
        c.name.strip().lower(): c for c in db.query(Contractor).all()
    }
    drivers_by_key: dict[tuple, Driver] = {}
    for d in db.query(Driver).all():
        key = (
            (d.full_name or "").strip().lower(),
            (d.license_number or "").strip().lower(),
        )
        drivers_by_key[key] = d

    created_equipment = 0
    created_drivers = 0
    created_contractors = 0
    skipped: list[dict] = []
    errors: list[dict] = []

    for row_num, row in enumerate(
        ws.iter_rows(min_row=first_data_row, values_only=True), start=first_data_row
    ):
        if not row or all((v is None or (isinstance(v, str) and not v.strip())) for v in row):
            continue
        try:
            eq_type = _norm(cell(row, "equipment_type"))
            driver_name_check = _norm(cell(row, "driver_full_name"))
            if not eq_type and not driver_name_check:
                # Skip rows that have neither equipment_type nor a driver
                # (these are typically continuation/notes rows)
                continue
            if not eq_type:
                # Allow driver-only rows: create the driver but skip equipment
                eq_type = None

            chassis = _norm(cell(row, "chassis_number"))
            plate = _norm(cell(row, "plate_number"))

            # --- Contractor (auto-create) ---
            contractor_name = _norm(cell(row, "contractor_name"))
            contractor: Contractor | None = None
            if contractor_name:
                key = contractor_name.strip().lower()
                contractor = contractors_by_name.get(key)
                if contractor is None:
                    contractor = Contractor(name=contractor_name, is_active=True)
                    db.add(contractor)
                    db.flush()
                    contractors_by_name[key] = contractor
                    created_contractors += 1
                    log_action(db, current, "import_create", "contractor", contractor.id, request=request)

            # --- Driver (auto-create or reuse) ---
            driver_name = _norm(cell(row, "driver_full_name"))
            driver_license = _norm(cell(row, "driver_license_number"))
            driver: Driver | None = None
            if driver_name:
                lookup_key = (
                    driver_name.lower(),
                    (driver_license or "").lower(),
                )
                driver = drivers_by_key.get(lookup_key)
                if driver is None and driver_license:
                    # Try matching by license alone (handles same license being reused for diff name)
                    for k, d in drivers_by_key.items():
                        if k[1] == driver_license.lower():
                            driver = d
                            break
                if driver is None:
                    # Some sheets have a license already attached to a different driver.
                    # If we can't reuse it, drop license_number to avoid unique violation.
                    safe_license = driver_license
                    if safe_license:
                        exists = db.query(Driver).filter(Driver.license_number == safe_license).first()
                        if exists is not None:
                            safe_license = None
                    driver = Driver(
                        full_name=driver_name,
                        license_number=safe_license,
                        phone=_norm(cell(row, "driver_phone")),
                        nationality=_norm(cell(row, "driver_nationality")),
                        safety_induction_training_date=_parse_date(cell(row, "driver_safety_training_date")),
                        contractor_id=contractor.id if contractor else None,
                        is_active=True,
                        status=DriverStatus.active,
                    )
                    db.add(driver)
                    db.flush()
                    drivers_by_key[(driver_name.lower(), (safe_license or "").lower())] = driver
                    created_drivers += 1
                    log_action(db, current, "import_create", "driver", driver.id, request=request)
                else:
                    # Backfill missing fields on existing driver
                    changed = False
                    for field, val in [
                        ("phone", _norm(cell(row, "driver_phone"))),
                        ("nationality", _norm(cell(row, "driver_nationality"))),
                        ("safety_induction_training_date", _parse_date(cell(row, "driver_safety_training_date"))),
                    ]:
                        if val and not getattr(driver, field):
                            setattr(driver, field, val)
                            changed = True
                    if contractor and not driver.contractor_id:
                        driver.contractor_id = contractor.id
                        changed = True
                    if changed:
                        db.flush()

            # If no equipment_type, only the driver/contractor were created.
            if not eq_type:
                continue

            # --- Equipment: dedup by chassis OR plate within same driver ---
            existing_eq = None
            if driver and (chassis or plate):
                q = db.query(Equipment).filter(Equipment.driver_id == driver.id)
                if chassis:
                    existing_eq = q.filter(Equipment.chassis_number == chassis).first()
                if not existing_eq and plate:
                    existing_eq = q.filter(Equipment.plate_number == plate).first()
            if existing_eq:
                skipped.append({
                    "row": row_num,
                    "equipment_type": eq_type,
                    "reason": "equipment already exists for this driver",
                })
                continue

            eq = Equipment(
                equipment_type=eq_type,
                chassis_number=chassis,
                plate_number=plate,
                ownership=_norm(cell(row, "ownership")),
                condition=_norm(cell(row, "condition")),
                last_inspection_date=_parse_date(cell(row, "last_inspection_date")),
                ivms_installed=_parse_bool(cell(row, "ivms_installed")),
                emergency_kit=_parse_bool(cell(row, "emergency_kit")),
                project=_norm(cell(row, "project")),
                submission_date=_parse_date(cell(row, "submission_date")),
                notes=_norm(cell(row, "notes")),
                driver_id=driver.id if driver else None,
                contractor_id=contractor.id if contractor else (driver.contractor_id if driver else None),
                is_active=True,
            )
            db.add(eq)
            db.flush()
            log_action(db, current, "import_create", "equipment", eq.id, request=request)
            created_equipment += 1
        except Exception as exc:  # noqa: BLE001
            db.rollback()
            errors.append({"row": row_num, "error": str(exc)})
            # rebuild caches in case rollback invalidated objects
            contractors_by_name = {c.name.strip().lower(): c for c in db.query(Contractor).all()}
            drivers_by_key = {}
            for d in db.query(Driver).all():
                drivers_by_key[((d.full_name or "").strip().lower(), (d.license_number or "").strip().lower())] = d

    db.commit()
    return {
        "created_equipment": created_equipment,
        "created_drivers": created_drivers,
        "created_contractors": created_contractors,
        "skipped": skipped,
        "errors": errors,
    }


# --------------------------- single CRUD ------------------------------

@router.get("/{eq_id}", response_model=EquipmentOut)
def get_equipment(
    eq_id: int,
    db: Annotated[Session, Depends(get_db)],
    _: Annotated[User, Depends(require_any)],
):
    e = db.query(Equipment).filter(Equipment.id == eq_id).first()
    if not e:
        raise HTTPException(status_code=404, detail="Equipment not found")
    return _to_out(db, e)


@router.post("", response_model=EquipmentOut, status_code=status.HTTP_201_CREATED)
def create_equipment(
    request: Request,
    payload: EquipmentCreate,
    db: Annotated[Session, Depends(get_db)],
    current: Annotated[User, Depends(require_data_entry)],
):
    if payload.driver_id is not None:
        if not db.query(Driver).filter(Driver.id == payload.driver_id).first():
            raise HTTPException(status_code=400, detail="Driver not found")
    if payload.contractor_id is not None:
        if not db.query(Contractor).filter(Contractor.id == payload.contractor_id).first():
            raise HTTPException(status_code=400, detail="Contractor not found")

    e = Equipment(**payload.model_dump())
    db.add(e)
    db.flush()
    log_action(db, current, "create", "equipment", e.id, request=request)
    db.commit()
    db.refresh(e)
    return _to_out(db, e)


@router.patch("/{eq_id}", response_model=EquipmentOut)
def update_equipment(
    eq_id: int,
    request: Request,
    payload: EquipmentUpdate,
    db: Annotated[Session, Depends(get_db)],
    current: Annotated[User, Depends(require_data_entry)],
):
    e = db.query(Equipment).filter(Equipment.id == eq_id).first()
    if not e:
        raise HTTPException(status_code=404, detail="Equipment not found")

    data = payload.model_dump(exclude_unset=True)
    if "driver_id" in data and data["driver_id"] is not None:
        if not db.query(Driver).filter(Driver.id == data["driver_id"]).first():
            raise HTTPException(status_code=400, detail="Driver not found")
    if "contractor_id" in data and data["contractor_id"] is not None:
        if not db.query(Contractor).filter(Contractor.id == data["contractor_id"]).first():
            raise HTTPException(status_code=400, detail="Contractor not found")

    for k, v in data.items():
        setattr(e, k, v)

    db.flush()
    log_action(db, current, "update", "equipment", e.id, request=request)
    db.commit()
    db.refresh(e)
    return _to_out(db, e)


@router.post("/bulk-delete", status_code=status.HTTP_200_OK)
def bulk_delete_equipment(
    payload: BulkIds,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    current: Annotated[User, Depends(require_admin)],
):
    """Delete multiple equipment rows by id. Returns the count deleted."""
    if not payload.ids:
        return {"deleted": 0}
    rows = db.query(Equipment).filter(Equipment.id.in_(payload.ids)).all()
    deleted = 0
    for e in rows:
        eid = e.id
        db.delete(e)
        log_action(db, current, "delete", "equipment", eid, request=request)
        deleted += 1
    db.commit()
    return {"deleted": deleted}


@router.delete("/{eq_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_equipment(
    eq_id: int,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    current: Annotated[User, Depends(require_admin)],
):
    e = db.query(Equipment).filter(Equipment.id == eq_id).first()
    if not e:
        raise HTTPException(status_code=404, detail="Equipment not found")
    db.delete(e)
    log_action(db, current, "delete", "equipment", eq_id, request=request)
    db.commit()
    return None
