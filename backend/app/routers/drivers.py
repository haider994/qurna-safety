"""Driver management endpoints."""

import io
from datetime import datetime
from typing import Annotated, Optional

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile, status
from fastapi.responses import StreamingResponse
from openpyxl import Workbook, load_workbook
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.audit import log_action
from app.auth import require_admin, require_data_entry, require_any
from app.database import get_db
from app.models import Contractor, Driver, DriverStatus, Equipment, User, Violation
from app.schemas import DriverCreate, DriverOut, DriverUpdate, EquipmentMini
from app.violation_logic import recompute_driver_status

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
        query = query.filter(
            or_(
                Driver.full_name.ilike(like),
                Driver.full_name_ar.ilike(like),
                Driver.national_id.ilike(like),
                Driver.license_number.ilike(like),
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
    "nationality",
    "phone",
    "contractor_name",       # match Contractor.name (case-insensitive)
    "notes",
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
        "Iraqi",
        "+9647700000010",
        "Example Contracting Co.",
        "Sample notes",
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
        wb = load_workbook(io.BytesIO(content), data_only=True)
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

    contractors_by_name = {c.name.lower(): c for c in db.query(Contractor).all()}

    created = 0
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
        if national_id and db.query(Driver).filter(Driver.national_id == national_id).first():
            skipped.append({"row": row_num, "name": full_name, "reason": "duplicate national_id"})
            continue
        if license_number and db.query(Driver).filter(Driver.license_number == license_number).first():
            skipped.append({"row": row_num, "name": full_name, "reason": "duplicate license_number"})
            continue

        contractor_name = cell(row, "contractor_name")
        contractor_id = None
        if contractor_name:
            c = contractors_by_name.get(contractor_name.lower())
            if c is None:
                errors.append({
                    "row": row_num,
                    "error": f"contractor_name '{contractor_name}' not found — create the contractor first",
                })
                continue
            contractor_id = c.id

        try:
            d = Driver(
                full_name=full_name,
                full_name_ar=cell(row, "full_name_ar"),
                national_id=national_id,
                license_number=license_number,
                license_expiry=_parse_date(cell(row, "license_expiry")),
                defensive_driving_expiry=_parse_date(cell(row, "dd_cert_expiry")),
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
        except Exception as exc:
            db.rollback()
            errors.append({"row": row_num, "error": str(exc)})

    db.commit()
    return {"created": created, "skipped": skipped, "errors": errors}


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
