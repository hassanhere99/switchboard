from fastapi import APIRouter
from sqlalchemy import select

from switchboard.api.deps import Session
from switchboard.api.schemas import CustomerOut
from switchboard.models import Customer

router = APIRouter(tags=["customers"])


@router.get("/customers")
async def list_customers(session: Session) -> list[CustomerOut]:
    customers = await session.scalars(
        select(Customer).where(Customer.deleted_at.is_(None)).order_by(Customer.name)
    )
    return [CustomerOut.model_validate(c) for c in customers]
