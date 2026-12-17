from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session, joinedload
from sqlalchemy.orm.attributes import set_committed_value
from sqlalchemy import text
from datetime import datetime
from decimal import Decimal

from app.db.database import get_db
from app.models.user import User
from app.routes.auth import get_current_user
from app.core.permissions import get_contract_for_user, require_admin
from app.models.rental_contract import RentalContract
from app.models.contract_closure import ContractClosure
from app.models.vehicle import Vehicle
from app.services.supabase_storage import create_signed_storage_url, get_supabase_client
from app.schemas.rental_contract import (
    RentalContractCreate,
    RentalContractResponse,
    RentalContractUpdate,
)

router = APIRouter(prefix="/contracts", tags=["Contracts"])


def _sign_contract_license_urls(contract: RentalContract, storage_client=None) -> RentalContract:
    for field in (
        "license_front_photo_url",
        "license_back_photo_url",
        "secondary_license_front_photo_url",
        "secondary_license_back_photo_url",
    ):
        set_committed_value(
            contract, field,
            create_signed_storage_url(getattr(contract, field), client=storage_client),
        )
    return contract


def generate_contract_number(db: Session) -> str:
    year = datetime.utcnow().year

    contracts = (
        db.query(RentalContract.contract_number)
        .filter(RentalContract.contract_number.like(f"MCR-CTR-{year}-LOC-%"))
        .all()
    )

    numbers = []

    for contract in contracts:
        try:
            number = int(contract.contract_number.split("-")[-1])
            numbers.append(number)
        except Exception:
            continue

    next_number = max(numbers) + 1 if numbers else 1

    return f"MCR-CTR-{year}-LOC-{next_number}"


def _ensure_vehicle_available(
    db: Session,
    vehicle_id: int,
    start_date: datetime,
    end_date: datetime,
    *,
    exclude_contract_id: int | None = None,
) -> None:
    if start_date >= end_date:
        raise HTTPException(status_code=400, detail="Contract end date must be after start date")

    # Serialize reservation checks per vehicle to avoid simultaneous agents
    # passing the overlap query at the same time.
    db.execute(
        text("SELECT pg_advisory_xact_lock(:namespace, :vehicle_id)"),
        {"namespace": 731_204, "vehicle_id": vehicle_id},
    )

    query = db.query(RentalContract).filter(
        RentalContract.vehicle_id == vehicle_id,
        RentalContract.status != "cancelled",
        RentalContract.start_date < end_date,
        RentalContract.end_date > start_date,
    )
    if exclude_contract_id is not None:
        query = query.filter(RentalContract.id != exclude_contract_id)

    if query.first() is not None:
        raise HTTPException(
            status_code=409,
            detail="Vehicle is already reserved for this period",
        )


def _get_vehicle_or_404(db: Session, vehicle_id: int) -> Vehicle:
    vehicle = db.get(Vehicle, vehicle_id)
    if vehicle is None:
        raise HTTPException(status_code=404, detail="Vehicle not found")
    return vehicle


def _copy_vehicle_financial_defaults(
    data: dict,
    vehicle: Vehicle,
    *,
    force_deposit: bool = False,
    force_franchise: bool = False,
) -> dict:
    vehicle_deposit_amount = getattr(vehicle, "deposit_amount", None)
    vehicle_franchise_amount = getattr(vehicle, "franchise_amount", None)

    if force_deposit or data.get("deposit_amount") is None:
        data["deposit_amount"] = vehicle_deposit_amount

    if force_franchise or data.get("franchise_amount") is None:
        data["franchise_amount"] = vehicle_franchise_amount

    return data


# ✅ CREATE
@router.post("/", response_model=RentalContractResponse)
def create_contract(payload: RentalContractCreate, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):

    contract_data = payload.model_dump()
    contract_data["created_by"] = current_user.id

    contract_number = contract_data.get("contract_number")

    if not contract_number or contract_number.startswith("TEMP"):
        contract_data["contract_number"] = generate_contract_number(db)
    else:
        existing_contract = (
            db.query(RentalContract)
            .filter(RentalContract.contract_number == contract_number)
            .first()
        )
        if existing_contract:
            raise HTTPException(status_code=400, detail="Contract number already exists")

    vehicle = _get_vehicle_or_404(db, payload.vehicle_id)
    if contract_data.get("status") != "cancelled":
        _ensure_vehicle_available(db, payload.vehicle_id, payload.start_date, payload.end_date)

    contract_data = _copy_vehicle_financial_defaults(contract_data, vehicle)

    db_contract = RentalContract(**contract_data)

    db.add(db_contract)
    db.commit()
    db.refresh(db_contract)

    return _sign_contract_license_urls(db_contract, get_supabase_client())


# ✅ GET ALL
@router.get("/", response_model=list[RentalContractResponse])
def get_contracts(db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    query = db.query(RentalContract).options(joinedload(RentalContract.vehicle))
    if current_user.role.value != "admin":
        query = query.filter(RentalContract.created_by == current_user.id)
    contracts = query.order_by(RentalContract.id.desc()).all()
    storage_client = get_supabase_client()
    return [_sign_contract_license_urls(contract, storage_client) for contract in contracts]


# ✅ GET ONE
@router.get("/{contract_id}", response_model=RentalContractResponse)
def get_contract(contract_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    get_contract_for_user(db, contract_id, current_user)
    contract = (
        db.query(RentalContract)
        .options(
            joinedload(RentalContract.vehicle),
            joinedload(RentalContract.checks),
        )
        .filter(RentalContract.id == contract_id)
        .first()
    )

    if contract is None:
        raise HTTPException(status_code=404, detail="Contract not found")

    return _sign_contract_license_urls(contract, get_supabase_client())


# ✅ UPDATE
@router.put("/{contract_id}", response_model=RentalContractResponse)
def update_contract(
    contract_id: int,
    payload: RentalContractUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    contract = get_contract_for_user(db, contract_id, current_user)

    update_data = payload.model_dump(exclude_unset=True)


    if "contract_number" in update_data:
        existing_contract = (
            db.query(RentalContract)
            .filter(
                RentalContract.contract_number == update_data["contract_number"],
                RentalContract.id != contract_id,
            )
            .first()
        )
        if existing_contract:
            raise HTTPException(status_code=400, detail="Contract number already exists")

    next_vehicle_id = update_data.get("vehicle_id", contract.vehicle_id)
    next_start_date = update_data.get("start_date", contract.start_date)
    next_end_date = update_data.get("end_date", contract.end_date)
    if update_data.get("status", contract.status) != "cancelled":
        _ensure_vehicle_available(
            db,
            next_vehicle_id,
            next_start_date,
            next_end_date,
            exclude_contract_id=contract_id,
        )

    if "vehicle_id" in update_data:
        vehicle = _get_vehicle_or_404(db, update_data["vehicle_id"])
        update_data = _copy_vehicle_financial_defaults(
            update_data,
            vehicle,
            force_deposit=("deposit_amount" not in update_data),
            force_franchise=("franchise_amount" not in update_data),
        )

    for key, value in update_data.items():
        setattr(contract, key, value)

    # Net revenue is a derived value for external-platform contracts.
    # Always recalculate it on every edit so a stale value sent by the
    # frontend can never override the rental price minus platform commission.
    if contract.is_external:
        rental_price = Decimal(str(contract.rental_price or 0))
        platform_fee = Decimal(str(contract.platform_fee or 0))
        contract.net_revenue = rental_price - platform_fee

    # If the contract already has a closure, update its rental base and
    # recalculate the final amount without losing the fees entered at return.
    closure = (
        db.query(ContractClosure)
        .filter(ContractClosure.contract_id == contract_id)
        .first()
    )
    if closure is not None:
        if contract.is_external:
            base_revenue = (
                Decimal(str(contract.net_revenue))
                if contract.net_revenue is not None
                else Decimal(str(contract.rental_price or 0))
                    - Decimal(str(contract.platform_fee or 0))
            )
        else:
            base_revenue = Decimal(str(contract.rental_price or 0))

        closure.rental_price = base_revenue
        closure.final_total = (
            base_revenue
            + Decimal(str(closure.extra_km_fee or 0))
            + Decimal(str(closure.fuel_fee or 0))
            + Decimal(str(closure.cleaning_fee or 0))
            + Decimal(str(closure.other_fee or 0))
            - Decimal(str(closure.discount_amount or 0))
        )

    db.commit()
    db.refresh(contract)

    return _sign_contract_license_urls(contract, get_supabase_client())


# ✅ DELETE
@router.delete("/{contract_id}")
def delete_contract(contract_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    require_admin(current_user)
    contract = db.get(RentalContract, contract_id)

    if contract is None:
        raise HTTPException(status_code=404, detail="Contract not found")

    db.delete(contract)
    db.commit()

    return {"message": "Contract deleted"}