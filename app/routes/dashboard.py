from collections import defaultdict
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session, joinedload

from app.db.database import get_db
from app.models.user import User
from app.routes.auth import get_current_user
from app.core.permissions import require_admin
from app.models.contract_closure import ContractClosure
from app.models.rental_contract import RentalContract
from app.models.vehicle import Vehicle

router = APIRouter(
    prefix="/dashboard",
    tags=["dashboard"],
)


def decimal_to_float(value: Decimal | None) -> float:
    if value is None:
        return 0.0

    return float(value)


@router.get("/stats")
def get_dashboard_stats(db: Session = Depends(get_db), current_user: User = Depends(get_current_user)) -> dict[str, Any]:
    require_admin(current_user)
    contracts = (
        db.query(RentalContract)
        .options(
            joinedload(RentalContract.vehicle),
            joinedload(RentalContract.closure),
        )
        .all()
    )

    vehicles = db.query(Vehicle).all()

    total_revenue = 0.0
    total_net_revenue = 0.0
    total_contracts = len(contracts)
    total_km = 0
    total_damage_fees = 0.0
    total_fuel_reimbursements = 0.0
    total_collected = 0.0

    source_distribution: dict[str, float] = defaultdict(float)
    revenue_by_vehicle: dict[str, float] = defaultdict(float)
    net_by_vehicle: dict[str, float] = defaultdict(float)
    damage_fees_by_vehicle: dict[int, float] = defaultdict(float)
    fuel_reimbursements_by_vehicle: dict[str, float] = defaultdict(float)
    collected_by_vehicle: dict[str, float] = defaultdict(float)
    damage_fee_contracts_by_vehicle: dict[int, list[dict[str, Any]]] = defaultdict(list)
    km_by_vehicle: dict[str, int] = defaultdict(int)
    contracts_by_vehicle: dict[str, int] = defaultdict(int)

    revenue_by_month: dict[str, float] = defaultdict(float)
    contracts_by_month: dict[str, int] = defaultdict(int)

    for contract in contracts:
        vehicle_name = (
            f"{contract.vehicle.brand} {contract.vehicle.model}"
            if contract.vehicle
            else "Véhicule inconnu"
        )

        month_key = contract.start_date.strftime("%Y-%m")

        contracts_by_vehicle[vehicle_name] += 1
        contracts_by_month[month_key] += 1

        revenue = 0.0
        net_revenue = 0.0
        collected = 0.0
        fuel_reimbursement = 0.0
        driven_km = 0

        # =========================
        # CONTRAT EXTERNE
        # =========================
        if contract.is_external:
            gross_rental = decimal_to_float(contract.rental_price)
            net_rental = decimal_to_float(contract.net_revenue)
            closure: ContractClosure | None = contract.closure

            extra_km_revenue = decimal_to_float(closure.extra_km_fee) if closure else 0.0
            cleaning_revenue = decimal_to_float(closure.cleaning_fee) if closure else 0.0
            other_revenue = decimal_to_float(closure.other_fee) if closure else 0.0
            discount = decimal_to_float(closure.discount_amount) if closure else 0.0
            fuel_reimbursement = decimal_to_float(closure.fuel_fee) if closure else 0.0

            # CA = location brute + prestations/suppléments, hors remboursement carburant.
            revenue = gross_rental + extra_km_revenue + cleaning_revenue + other_revenue - discount
            # Net = location après commission plateforme + mêmes recettes additionnelles.
            net_revenue = net_rental + extra_km_revenue + cleaning_revenue + other_revenue - discount
            collected = (decimal_to_float(closure.final_total) if closure else net_rental)

            if (
                contract.external_start_mileage is not None
                and contract.external_end_mileage is not None
            ):
                driven_km = max(
                    0,
                    contract.external_end_mileage
                    - contract.external_start_mileage,
                )

            source_key = contract.source or "Autre"
            source_distribution[source_key] += net_revenue

        # =========================
        # CONTRAT INTERNE
        # =========================
        else:
            closure: ContractClosure | None = contract.closure

            if closure is not None:
                base_rental = decimal_to_float(closure.rental_price)
                extra_km_revenue = decimal_to_float(closure.extra_km_fee)
                cleaning_revenue = decimal_to_float(closure.cleaning_fee)
                other_revenue = decimal_to_float(closure.other_fee)
                discount = decimal_to_float(closure.discount_amount)
                fuel_reimbursement = decimal_to_float(closure.fuel_fee)

                revenue = base_rental + extra_km_revenue + cleaning_revenue + other_revenue - discount
                net_revenue = revenue
                collected = decimal_to_float(closure.final_total)
                driven_km = closure.driven_km or 0

            else:
                base_rental = decimal_to_float(contract.rental_price)
                revenue = base_rental
                net_revenue = base_rental
                collected = base_rental

            source_distribution["Interne"] += net_revenue

        if contract.closure is not None and contract.closure.status == "closed":
            damage_fee = decimal_to_float(contract.closure.damage_fee)
            total_damage_fees += damage_fee
            if contract.vehicle is not None:
                damage_fees_by_vehicle[contract.vehicle.id] += damage_fee
            if contract.vehicle is not None and damage_fee > 0:
                damage_fee_contracts_by_vehicle[contract.vehicle.id].append(
                    {
                        "id": contract.id,
                        "contract_number": contract.contract_number,
                        "customer_name": f"{contract.customer_first_name} {contract.customer_last_name}".strip(),
                        "start_date": contract.start_date.isoformat(),
                        "end_date": contract.end_date.isoformat(),
                        "damage_fee": round(damage_fee, 2),
                        "notes": contract.closure.notes,
                    }
                )

        total_revenue += revenue
        total_net_revenue += net_revenue
        total_fuel_reimbursements += fuel_reimbursement
        total_collected += collected
        total_km += driven_km

        revenue_by_vehicle[vehicle_name] += revenue
        net_by_vehicle[vehicle_name] += net_revenue
        fuel_reimbursements_by_vehicle[vehicle_name] += fuel_reimbursement
        collected_by_vehicle[vehicle_name] += collected
        km_by_vehicle[vehicle_name] += driven_km

        revenue_by_month[month_key] += revenue

    vehicles_stats = []

    for vehicle in vehicles:
        vehicle_name = f"{vehicle.brand} {vehicle.model}"

        vehicles_stats.append(
            {
                "vehicle": vehicle_name,
                "vehicle_id": vehicle.id,
                "contracts": contracts_by_vehicle.get(vehicle_name, 0),
                "revenue": round(
                    revenue_by_vehicle.get(vehicle_name, 0),
                    2,
                ),
                "net_revenue": round(
                    net_by_vehicle.get(vehicle_name, 0),
                    2,
                ),
                "fuel_reimbursements": round(fuel_reimbursements_by_vehicle.get(vehicle_name, 0), 2),
                "total_collected": round(collected_by_vehicle.get(vehicle_name, 0), 2),
                "damage_fees": round(
                    damage_fees_by_vehicle.get(vehicle.id, 0),
                    2,
                ),
                "damage_fee_contracts": sorted(
                    damage_fee_contracts_by_vehicle.get(vehicle.id, []),
                    key=lambda item: item["start_date"],
                    reverse=True,
                ),
                "km": km_by_vehicle.get(vehicle_name, 0),
            }
        )

    vehicles_stats.sort(
        key=lambda item: item["revenue"],
        reverse=True,
    )

    return {
        "kpis": {
            "total_revenue": round(total_revenue, 2),
            "total_net_revenue": round(total_net_revenue, 2),
            "total_fuel_reimbursements": round(total_fuel_reimbursements, 2),
            "total_collected": round(total_collected, 2),
            "total_contracts": total_contracts,
            "total_km": total_km,
            "total_damage_fees": round(total_damage_fees, 2),
        },
        "source_distribution": [
            {
                "name": key,
                "value": round(value, 2),
            }
            for key, value in source_distribution.items()
        ],
        "vehicles": vehicles_stats,
        "revenue_by_vehicle": [
            {
                "name": key,
                "value": round(value, 2),
            }
            for key, value in revenue_by_vehicle.items()
        ],
        "km_by_vehicle": [
            {
                "name": key,
                "value": value,
            }
            for key, value in km_by_vehicle.items()
        ],
        "revenue_by_month": [
            {
                "month": key,
                "value": round(value, 2),
            }
            for key, value in sorted(revenue_by_month.items())
        ],
        "contracts_by_month": [
            {
                "month": key,
                "value": value,
            }
            for key, value in sorted(contracts_by_month.items())
        ],
    }