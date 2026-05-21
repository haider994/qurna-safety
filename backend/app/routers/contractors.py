"""Contractor management endpoints."""

import io
from typing import Annotated, Optional

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile, status
from fastapi.responses import StreamingResponse
from openpyxl import Workbook, load_workbook
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.audit import log_action
from app.auth import require_admin, require_data_entry, require_any
from app.database import get_db
from app.models import Contractor, Driver, DriverStatus, User, Violation
from app.schemas import ContractorCreate, ContractorOut, ContractorUpdate

router = APIRouter(prefix="/api/contractors", tags=["contractors"])


def _to_out(db: Session, c: Contractor) -> ContractorOut:
    driver_count = db.query(func.count(Driver.id)).filter(Driver.contractor_id == c.id).scalar() or 0
    violating_driver_count = (
        db.query(func.count(Driver.id.distinct()))
        .join(Violation, Violation.driver_id == Driver.id)
        .filter(Driver.contractor_id == c.id)
        .scalar()
        or 0
    )
    total_violations = (
        db.query(func.count(Violation.id))
        .join(Driver, Driver.id == Violation.driver_id)
        .filter(Driver.contractor_id == c.id)
        .scalar()
        or 0
    )
    data = ContractorOut.model_validate(c)
    data.driver_count = int(driver_count)
    data.violating_driver_count = int(violating_driver_count)
    data.total_violations = int(total_violations)
    return data


@router.get("", response_model=list[ContractorOut])
def list_contractors(
    db: Annotated[Session, Depends(get_db)],
    _: Annotated[User, Depends(require_any)],
    q: Optional[str] = None,
    include_inactive: bool = True,
):
    query = db.query(Contractor)
    if q:
        like = f"%{q.strip()}%"
        query = query.filter(or_(Contractor.name.ilike(like), Contractor.name_ar.ilike(like)))
    if not include_inactive:
        query = query.filter(Contractor.is_active.is_(True))
    rows = query.order_by(Contractor.name).all()
    return [_to_out(db, c) for c in rows]


# ---------------- Excel import (must come BEFORE /{contractor_id} route) ----
CONTRACTOR_IMPORT_COLUMNS = [
    "name",
    "name_ar",
    "contact_person",
    "phone",
    "email",
    "notes",
]


@router.get("/import-template.xlsx", include_in_schema=False)
def contractor_import_template(_: Annotated[User, Depends(require_any)]):
    wb = Workbook()
    ws = wb.active
    ws.title = "Contractors"
    ws.append(CONTRACTOR_IMPORT_COLUMNS)
    ws.append([
        "Example Contracting Co.",
        "شركة المثال للمقاولات",
        "John Doe",
        "+9647700000000",
        "contact@example.com",
        "Notes / remarks here",
    ])
    for col_idx, _name in enumerate(CONTRACTOR_IMPORT_COLUMNS, start=1):
        ws.column_dimensions[ws.cell(row=1, column=col_idx).column_letter].width = 24
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type=(
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        ),
        headers={
            "Content-Disposition": 'attachment; filename="contractors_template.xlsx"',
        },
    )


@router.post("/import", status_code=status.HTTP_200_OK)
async def import_contractors(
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
    if "name" not in header_map:
        raise HTTPException(
            status_code=400,
            detail=(
                "Missing required 'name' column. Expected headers: "
                + ", ".join(CONTRACTOR_IMPORT_COLUMNS)
            ),
        )

    def cell(row, key):
        idx = header_map.get(key)
        if idx is None or idx >= len(row):
            return None
        v = row[idx]
        if v is None:
            return None
        s = str(v).strip()
        return s or None

    created = 0
    skipped: list[dict] = []
    errors: list[dict] = []

    for row_num, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
        if not row or all((v is None or (isinstance(v, str) and not v.strip())) for v in row):
            continue
        name = cell(row, "name")
        if not name:
            errors.append({"row": row_num, "error": "Missing required 'name'"})
            continue
        existing = (
            db.query(Contractor)
            .filter(func.lower(Contractor.name) == name.lower())
            .first()
        )
        if existing:
            skipped.append({"row": row_num, "name": name, "reason": "duplicate name"})
            continue
        try:
            c = Contractor(
                name=name,
                name_ar=cell(row, "name_ar"),
                contact_person=cell(row, "contact_person"),
                contact_phone=cell(row, "phone"),
                contact_email=cell(row, "email"),
                notes=cell(row, "notes"),
                is_active=True,
                is_blacklisted=False,
            )
            db.add(c)
            db.flush()
            log_action(db, current, "import_create", "contractor", c.id, request=request)
            created += 1
        except Exception as exc:
            db.rollback()
            errors.append({"row": row_num, "error": str(exc)})

    db.commit()
    return {"created": created, "skipped": skipped, "errors": errors}


@router.get("/{contractor_id}", response_model=ContractorOut)
def get_contractor(
    contractor_id: int,
    db: Annotated[Session, Depends(get_db)],
    _: Annotated[User, Depends(require_any)],
):
    c = db.query(Contractor).filter(Contractor.id == contractor_id).first()
    if not c:
        raise HTTPException(status_code=404, detail="Contractor not found")
    return _to_out(db, c)


@router.post("", response_model=ContractorOut, status_code=status.HTTP_201_CREATED)
def create_contractor(
    request: Request,
    payload: ContractorCreate,
    db: Annotated[Session, Depends(get_db)],
    current: Annotated[User, Depends(require_data_entry)],
):
    if db.query(Contractor).filter(func.lower(Contractor.name) == payload.name.strip().lower()).first():
        raise HTTPException(status_code=400, detail="Contractor with this name already exists")
    c = Contractor(**payload.model_dump())
    db.add(c)
    db.flush()
    log_action(db, current, "create", "contractor", c.id, request=request)
    db.commit()
    db.refresh(c)
    return _to_out(db, c)


@router.patch("/{contractor_id}", response_model=ContractorOut)
def update_contractor(
    contractor_id: int,
    request: Request,
    payload: ContractorUpdate,
    db: Annotated[Session, Depends(get_db)],
    current: Annotated[User, Depends(require_data_entry)],
):
    c = db.query(Contractor).filter(Contractor.id == contractor_id).first()
    if not c:
        raise HTTPException(status_code=404, detail="Contractor not found")
    data = payload.model_dump(exclude_unset=True)
    for k, v in data.items():
        setattr(c, k, v)
    log_action(db, current, "update", "contractor", c.id, request=request)
    db.commit()
    db.refresh(c)
    return _to_out(db, c)


@router.delete("/{contractor_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_contractor(
    contractor_id: int,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    current: Annotated[User, Depends(require_admin)],
):
    c = db.query(Contractor).filter(Contractor.id == contractor_id).first()
    if not c:
        raise HTTPException(status_code=404, detail="Contractor not found")
    db.delete(c)
    log_action(db, current, "delete", "contractor", contractor_id, request=request)
    db.commit()
    return None


# Note: Excel import endpoints are defined above (before /{contractor_id})
