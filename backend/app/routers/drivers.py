"""Driver management endpoints."""

import io
from datetime import datetime
from typing import Annotated, Optional

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile, status
from fastapi.responses import StreamingResponse
from openpyxl import Workbook, load_workbook
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from pydantic import BaseModel

from app.audit import log_action
from app.auth import require_admin, require_data_entry, require_any
from app.database import get_db
from app.models import Contractor, Driver, DriverStatus, Equipment, User, Violation
from app.schemas import DriverCreate, DriverOut, DriverUpdate, EquipmentMini
from app.violation_logic import recompute_driver_status


class BulkIds(BaseModel):
    ids: list[int]

router = APIRouter(prefix="/api/drivers", tags=["drivers"])


def _to_out(db: Session, d: Driver) -> DriverOut:
    count = db.query(func.count(Violation.id)).filter(Violation.driver_id == d.id).scalar() or 0
    equipments = db.query(Equipment).filter(Equipment.driver_id == d.id).order_by(Equipment.id).all()
    out = DriverOut.model_validate(d)
    out.violation_count = int(count)
    out.contractor_name = d.contractor.name if d.contractor else None
    out.equipments = [EquipmentMini.model_validate(e) for e in equipments]
    return out


@router.get("", response_model=list[DriverOut])
def list_drivers(
    db: Annotated[Session, Depends(get_db)],
    _: Annotated[User, Depends(require_any)],
    q: Optional[str] = None,
    contractor_id: Optional[int] = None,
    status_filter: Optional[DriverStatus] = None,
    include_inactive: bool = True,
):
    query = db.query(Driver)
    if q:
        like = f"%{q.strip()}%"
        # Also search across linked equipment's chassis/plate numbers.
        eq_subq = (
            db.query(Equipment.driver_id)
            .filter(
                or_(
                    Equipment.plate_number.ilike(like),
                    Equipment.chassis_number.ilike(like),
                    Equipment.equipment_type.ilike(like),
                )
            )
            .distinct()
        )
        query = query.filter(
            or_(
                Driver.full_name.ilike(like),
                Driver.full_name_ar.ilike(like),
                Driver.national_id.ilike(like),
                Driver.license_number.ilike(like),
                Driver.phone.ilike(like),
                Driver.id.in_(eq_subq),
            )
        )
    if contractor_id is not None:
        query = query.filter(Driver.contractor_id == contractor_id)
    if status_filter is not None:
        query = query.filter(Driver.status == status_filter)
    if not include_inactive:
        query = query.filter(Driver.is_active.is_(True))
    rows = query.order_by(Driver.full_name).all()
    return [_to_out(db, d) for d in rows]


# ---------------- Excel import (must come BEFORE /{driver_id} routes) ----
DRIVER_IMPORT_COLUMNS = [
    "full_name",
    "full_name_ar",
    "national_id",
    "license_number",
    "license_expiry",        # YYYY-MM-DD
    "dd_cert_expiry",        # defensive driving cert expiry, YYYY-MM-DD
    "safety_induction_training_date",  # YYYY-MM-DD
    "nationality",
    "phone",
    "contractor_name",       # match or create Contractor.name (case-insensitive)
    "notes",
    # Optional equipment fields — if any of these are filled, an Equipment row
    # will be created and linked to the driver.
    "equipment_type",
    "chassis_number",
    "plate_number",
    "ownership",             # Company / Private
    "condition",             # Excellent / Good / Fair
    "ivms_installed",        # Yes / No
    "emergency_kit",         # Yes / No
    "project",
]


@router.get("/import-template.xlsx", include_in_schema=False)
def driver_import_template(_: Annotated[User, Depends(require_any)]):
    wb = Workbook()
    ws = wb.active
    ws.title = "Drivers"
    ws.append(DRIVER_IMPORT_COLUMNS)
    ws.append([
        "Ali Hussein",
        "علي حسين",
        "19850101001",
        "DL-123456",
        "2027-06-30",
        "2026-12-31",
        "2024-10-01",
        "Iraqi",
        "+9647700000010",
        "Example Contracting Co.",
        "Sample notes",
        "Hyundai Starex",
        "KMJWA37KBEU566735",
        "57158 / Basra",
        "Company",
        "Excellent",
        "Yes",
        "Yes",
        "WQ1",
    ])
    for col_idx, _name in enumerate(DRIVER_IMPORT_COLUMNS, start=1):
        ws.column_dimensions[ws.cell(row=1, column=col_idx).column_letter].width = 22
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type=(
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        ),
        headers={
            "Content-Disposition": 'attachment; filename="drivers_template.xlsx"',
        },
    )


def _parse_date(v):
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    if isinstance(v, datetime):
        return v
    s = str(v).strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y", "%Y/%m/%d", "%d-%m-%Y"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    return None


def _parse_bool(v):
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


@router.post("/import", status_code=status.HTTP_200_OK)
async def import_drivers(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    current: Annotated[User, Depends(require_data_entry)],
    file: UploadFile = File(...),
):
    if not file.filename or not file.filename.lower().endswith((".xlsx", ".xlsm")):
        raise HTTPException(status_code=400, detail="File must be .xlsx")

    try:
        content = await file.read()
        # read_only=True streams cells lazily so big workbooks (with lots of
        # data-validations / merged cells / styles) do not blow past the
        # 512MB Fly memory limit and trigger the OOM-killer.
        wb = load_workbook(io.BytesIO(content), data_only=True, read_only=True)
        ws = wb.active
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Could not read workbook: {exc}") from exc

    header_row = next(ws.iter_rows(min_row=1, max_row=1, values_only=True), None)
    if not header_row:
        raise HTTPException(status_code=400, detail="Empty workbook")
    header_map = {str(h).strip().lower(): i for i, h in enumerate(header_row) if h}
    if "full_name" not in header_map:
        raise HTTPException(
            status_code=400,
            detail=(
                "Missing required 'full_name' column. Expected headers: "
                + ", ".join(DRIVER_IMPORT_COLUMNS)
            ),
        )

    def cell(row, key):
        idx = header_map.get(key)
        if idx is None or idx >= len(row):
            return None
        v = row[idx]
        if v is None:
            return None
        if isinstance(v, datetime):
            return v
        s = str(v).strip()
        return s or None

    contractors_by_name: dict[str, Contractor] = {
        c.name.strip().lower(): c for c in db.query(Contractor).all()
    }

    created = 0
    created_contractors = 0
    created_equipment = 0
    skipped: list[dict] = []
    errors: list[dict] = []

    for row_num, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
        if not row or all((v is None or (isinstance(v, str) and not v.strip())) for v in row):
            continue
        full_name = cell(row, "full_name")
        if not full_name:
            errors.append({"row": row_num, "error": "Missing required 'full_name'"})
            continue
        national_id = cell(row, "national_id")
        license_number = cell(row, "license_number")
        existing_driver: Driver | None = None
        if national_id:
            existing_driver = (
                db.query(Driver).filter(Driver.national_id == national_id).first()
            )
        if existing_driver is None and license_number:
            existing_driver = (
                db.query(Driver)
                .filter(Driver.license_number == license_number)
                .first()
            )
        if existing_driver is None:
            existing_driver = (
                db.query(Driver).filter(Driver.full_name == full_name).first()
            )

        # Contractor: auto-create if missing
        contractor_name = cell(row, "contractor_name")
        contractor_id = None
        if contractor_name:
            key = contractor_name.strip().lower()
            c = contractors_by_name.get(key)
            if c is None:
                c = Contractor(name=contractor_name, is_active=True)
                db.add(c)
                db.flush()
                contractors_by_name[key] = c
                created_contractors += 1
                log_action(db, current, "import_create", "contractor", c.id, request=request)
            contractor_id = c.id

        try:
            if existing_driver is not None:
                # Backfill missing fields on existing driver
                d = existing_driver
                changed = False
                for field, val in [
                    ("phone", cell(row, "phone")),
                    ("nationality", cell(row, "nationality")),
                    ("national_id", national_id),
                    ("full_name_ar", cell(row, "full_name_ar")),
                    ("notes", cell(row, "notes")),
                ]:
                    if val and not getattr(d, field):
                        setattr(d, field, val)
                        changed = True
                for field, val in [
                    ("license_expiry", _parse_date(cell(row, "license_expiry"))),
                    ("defensive_driving_expiry", _parse_date(cell(row, "dd_cert_expiry"))),
                    ("safety_induction_training_date", _parse_date(cell(row, "safety_induction_training_date"))),
                ]:
                    if val and not getattr(d, field):
                        setattr(d, field, val)
                        changed = True
                if contractor_id and not d.contractor_id:
                    d.contractor_id = contractor_id
                    changed = True
                if changed:
                    db.flush()
                skipped.append({
                    "row": row_num,
                    "name": full_name,
                    "reason": "driver already exists; missing fields back-filled",
                })
            else:
                d = Driver(
                    full_name=full_name,
                    full_name_ar=cell(row, "full_name_ar"),
                    national_id=national_id,
                    license_number=license_number,
                    license_expiry=_parse_date(cell(row, "license_expiry")),
                    defensive_driving_expiry=_parse_date(cell(row, "dd_cert_expiry")),
                    safety_induction_training_date=_parse_date(cell(row, "safety_induction_training_date")),
                    nationality=cell(row, "nationality"),
                    phone=cell(row, "phone"),
                    notes=cell(row, "notes"),
                    contractor_id=contractor_id,
                    is_active=True,
                    status=DriverStatus.active,
                )
                db.add(d)
                db.flush()
                log_action(db, current, "import_create", "driver", d.id, request=request)
                created += 1

            # Optional equipment row
            eq_type = cell(row, "equipment_type")
            chassis = cell(row, "chassis_number")
            plate = cell(row, "plate_number")
            if eq_type or chassis or plate:
                if not eq_type:
                    eq_type = "Vehicle"  # fallback when only chassis/plate provided
                existing_eq = None
                if chassis:
                    existing_eq = (
                        db.query(Equipment)
                        .filter(
                            Equipment.driver_id == d.id,
                            Equipment.chassis_number == chassis,
                        )
                        .first()
                    )
                if existing_eq is None and plate:
                    existing_eq = (
                        db.query(Equipment)
                        .filter(
                            Equipment.driver_id == d.id,
                            Equipment.plate_number == plate,
                        )
                        .first()
                    )
                if existing_eq is None:
                    eq = Equipment(
                        equipment_type=eq_type,
                        chassis_number=chassis,
                        plate_number=plate,
                        ownership=cell(row, "ownership"),
                        condition=cell(row, "condition"),
                        ivms_installed=_parse_bool(cell(row, "ivms_installed")),
                        emergency_kit=_parse_bool(cell(row, "emergency_kit")),
                        project=cell(row, "project"),
                        driver_id=d.id,
                        contractor_id=contractor_id or d.contractor_id,
                        is_active=True,
                    )
                    db.add(eq)
                    db.flush()
                    log_action(db, current, "import_create", "equipment", eq.id, request=request)
                    created_equipment += 1
        except Exception as exc:
            db.rollback()
            errors.append({"row": row_num, "error": str(exc)})
            contractors_by_name = {c.name.strip().lower(): c for c in db.query(Contractor).all()}

    db.commit()
    return {
        "created": created,
        "created_contractors": created_contractors,
        "created_equipment": created_equipment,
        "skipped": skipped,
        "errors": errors,
    }


@router.get("/{driver_id}", response_model=DriverOut)
def get_driver(
    driver_id: int,
    db: Annotated[Session, Depends(get_db)],
    _: Annotated[User, Depends(require_any)],
):
    d = db.query(Driver).filter(Driver.id == driver_id).first()
    if not d:
        raise HTTPException(status_code=404, detail="Driver not found")
    return _to_out(db, d)


@router.post("", response_model=DriverOut, status_code=status.HTTP_201_CREATED)
def create_driver(
    request: Request,
    payload: DriverCreate,
    db: Annotated[Session, Depends(get_db)],
    current: Annotated[User, Depends(require_data_entry)],
):
    if payload.national_id:
        if db.query(Driver).filter(Driver.national_id == payload.national_id).first():
            raise HTTPException(status_code=400, detail="Driver with this national ID already exists")
    if payload.license_number:
        if db.query(Driver).filter(Driver.license_number == payload.license_number).first():
            raise HTTPException(status_code=400, detail="Driver with this license number already exists")
    if payload.contractor_id is not None:
        if not db.query(Contractor).filter(Contractor.id == payload.contractor_id).first():
            raise HTTPException(status_code=400, detail="Contractor not found")

    d = Driver(**payload.model_dump())
    db.add(d)
    db.flush()
    log_action(db, current, "create", "driver", d.id, request=request)
    db.commit()
    db.refresh(d)
    return _to_out(db, d)


@router.patch("/{driver_id}", response_model=DriverOut)
def update_driver(
    driver_id: int,
    request: Request,
    payload: DriverUpdate,
    db: Annotated[Session, Depends(get_db)],
    current: Annotated[User, Depends(require_data_entry)],
):
    d = db.query(Driver).filter(Driver.id == driver_id).first()
    if not d:
        raise HTTPException(status_code=404, detail="Driver not found")

    data = payload.model_dump(exclude_unset=True)

    # Uniqueness checks
    if "national_id" in data and data["national_id"]:
        exists = (
            db.query(Driver)
            .filter(Driver.national_id == data["national_id"], Driver.id != driver_id)
            .first()
        )
        if exists:
            raise HTTPException(status_code=400, detail="National ID already in use")
    if "license_number" in data and data["license_number"]:
        exists = (
            db.query(Driver)
            .filter(Driver.license_number == data["license_number"], Driver.id != driver_id)
            .first()
        )
        if exists:
            raise HTTPException(status_code=400, detail="License number already in use")
    if "contractor_id" in data and data["contractor_id"] is not None:
        if not db.query(Contractor).filter(Contractor.id == data["contractor_id"]).first():
            raise HTTPException(status_code=400, detail="Contractor not found")

    status_override = data.pop("status", None)
    blacklist_change = data.get("is_blacklisted")

    for k, v in data.items():
        setattr(d, k, v)

    # Recompute status unless admin explicitly overrode it
    if status_override is not None and current.role.value == "admin":
        d.status = status_override
        if status_override == DriverStatus.banned:
            d.is_blacklisted = True
    else:
        recompute_driver_status(db, d)
        if status_override is not None:
            # non-admin tried to override; ignore silently
            pass

    log_action(db, current, "update", "driver", d.id, request=request)
    db.commit()
    db.refresh(d)
    return _to_out(db, d)


@router.post("/bulk-delete", status_code=status.HTTP_200_OK)
def bulk_delete_drivers(
    payload: BulkIds,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    current: Annotated[User, Depends(require_admin)],
):
    """Delete multiple drivers by id. Returns the count deleted.

    Equipment linked to these drivers gets its driver_id set to NULL
    (per the model's ON DELETE SET NULL); violations cascade-delete.
    """
    if not payload.ids:
        return {"deleted": 0}
    # Explicitly unlink equipment first so it survives the driver deletion
    # regardless of whether SQLite is enforcing FKs in this deployment.
    db.query(Equipment).filter(Equipment.driver_id.in_(payload.ids)).update(
        {Equipment.driver_id: None}, synchronize_session=False
    )
    drivers = db.query(Driver).filter(Driver.id.in_(payload.ids)).all()
    deleted = 0
    for d in drivers:
        did = d.id
        db.delete(d)
        log_action(db, current, "delete", "driver", did, request=request)
        deleted += 1
    db.commit()
    return {"deleted": deleted}


@router.delete("/{driver_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_driver(
    driver_id: int,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    current: Annotated[User, Depends(require_admin)],
):
    d = db.query(Driver).filter(Driver.id == driver_id).first()
    if not d:
        raise HTTPException(status_code=404, detail="Driver not found")
    # Keep equipment around; just unlink it from the deleted driver.
    db.query(Equipment).filter(Equipment.driver_id == driver_id).update(
        {Equipment.driver_id: None}, synchronize_session=False
    )
    db.delete(d)
    log_action(db, current, "delete", "driver", driver_id, request=request)
    db.commit()
    return None


@router.post("/{driver_id}/reinstate", response_model=DriverOut)
def reinstate_driver(
    driver_id: int,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    current: Annotated[User, Depends(require_admin)],
):
    """Admin override to clear blacklist and reset status (does not delete violations)."""
    d = db.query(Driver).filter(Driver.id == driver_id).first()
    if not d:
        raise HTTPException(status_code=404, detail="Driver not found")
    d.is_blacklisted = False
    d.status = DriverStatus.active
    log_action(db, current, "reinstate", "driver", d.id, request=request)
    db.commit()
    db.refresh(d)
    return _to_out(db, d)


# Excel import endpoints are defined earlier in this file (before /{driver_id} routes)
