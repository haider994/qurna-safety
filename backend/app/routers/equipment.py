"""Equipment management endpoints (vehicles / machinery linked to drivers)."""

import io
from datetime import datetime
from typing import Annotated, Optional

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile, status
from fastapi.responses import StreamingResponse
from openpyxl import Workbook, load_workbook
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.audit import log_action
from app.auth import require_admin, require_data_entry, require_any
from app.database import get_db
from app.models import Contractor, Driver, DriverStatus, Equipment, User
from app.schemas import EquipmentCreate, EquipmentOut, EquipmentUpdate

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
        wb = load_workbook(io.BytesIO(content), data_only=True)
        ws = wb.active
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Could not read workbook: {exc}") from exc

    header_row = next(ws.iter_rows(min_row=1, max_row=1, values_only=True), None)
    if not header_row:
        raise HTTPException(status_code=400, detail="Empty workbook")
    header_map = {str(h).strip().lower(): i for i, h in enumerate(header_row) if h}
    if "equipment_type" not in header_map:
        raise HTTPException(
            status_code=400,
            detail=(
                "Missing required 'equipment_type' column. Expected headers: "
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

    for row_num, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
        if not row or all((v is None or (isinstance(v, str) and not v.strip())) for v in row):
            continue
        try:
            eq_type = _norm(cell(row, "equipment_type"))
            if not eq_type:
                errors.append({"row": row_num, "error": "Missing required 'equipment_type'"})
                continue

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
