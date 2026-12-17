from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.models.check import Check
from app.models.enums import UserRole
from app.models.rental_contract import RentalContract
from app.models.user import User


def is_admin(user: User) -> bool:
    return user.role == UserRole.ADMIN


def require_admin(user: User) -> User:
    if not is_admin(user):
        raise HTTPException(status_code=403, detail="Administrator access required")
    return user


def get_contract_for_user(db: Session, contract_id: int, user: User) -> RentalContract:
    contract = db.get(RentalContract, contract_id)
    if contract is None or (not is_admin(user) and contract.created_by != user.id):
        raise HTTPException(status_code=404, detail="Contract not found")
    return contract


def ensure_check_access(check: Check | None, user: User) -> Check:
    if check is None or (not is_admin(user) and check.user_id != user.id):
        raise HTTPException(status_code=404, detail="Check not found")
    return check
