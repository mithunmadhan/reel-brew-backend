import uuid

from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import get_db
from app.langgraph_flows.matching import BrandNotFoundError, CreatorNotFoundError, run_matching_flow
from app.models import Brand, Match, Message, User
from app.models.enums import SenderType
from app.routes.match_response import match_to_dict, message_to_dict, partition_and_sort
from app.services.gemini_client import GeminiAPIError

router = APIRouter(prefix="/creators", tags=["creators"])


class MessageCreate(BaseModel):
    body: str


def _get_own_match(creator_id: uuid.UUID, match_id: uuid.UUID, db: Session) -> Match:
    match = db.get(Match, match_id)
    if match is None or match.creator_id != creator_id:
        raise HTTPException(status_code=404, detail="Match not found.")
    return match


def _connection_dict(match: Match, db: Session) -> dict:
    connected = match.creator_interested or match.brand_interested
    contact_email = None
    if connected:
        row = db.execute(
            select(User.email).join(Brand, Brand.user_id == User.id).where(Brand.id == match.brand_id)
        ).first()
        contact_email = row[0] if row else None
    return {
        "match_id": str(match.id),
        "brand_id": str(match.brand_id),
        "creator_interested": match.creator_interested,
        "brand_interested": match.brand_interested,
        "connected": connected,
        "contact_email": contact_email,
    }


@router.get("/{creator_id}/suggested-brands")
async def suggested_brands(creator_id: uuid.UUID, db: Session = Depends(get_db)) -> dict:
    brand_rows = db.execute(select(Brand.id, Brand.company_name, Brand.industry_category)).all()
    brand_info = {brand_id: {"company_name": name, "industry_category": industry} for brand_id, name, industry in brand_rows}
    brand_ids = list(brand_info.keys())

    existing_matches = db.execute(select(Match).where(Match.creator_id == creator_id)).scalars().all()
    matches_by_brand = {m.brand_id: m for m in existing_matches}

    all_results: list[dict] = []

    for brand_id in brand_ids:
        existing = matches_by_brand.get(brand_id)
        if existing is not None:
            all_results.append(
                match_to_dict(
                    existing.id, "brand_id", existing.brand_id, existing.match_score, existing.match_reasoning,
                    existing.is_non_obvious, existing.status.value,
                    existing.creator_interested, existing.brand_interested,
                )
            )
            continue

        try:
            result = await run_in_threadpool(run_matching_flow, creator_id, brand_id, db)
        except (CreatorNotFoundError, BrandNotFoundError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except GeminiAPIError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

        all_results.append(
            match_to_dict(
                result["match_id"], "brand_id", brand_id, result["match_score"], result["match_reasoning"],
                result["is_non_obvious"], result["status"],
            )
        )

    suggested, rejected_count = partition_and_sort(all_results)

    connected_brand_ids = {uuid.UUID(m["brand_id"]) for m in suggested if m["connected"]}
    contact_emails: dict[uuid.UUID, str] = {}
    if connected_brand_ids:
        rows = db.execute(
            select(Brand.id, User.email).join(User, User.id == Brand.user_id).where(Brand.id.in_(connected_brand_ids))
        ).all()
        contact_emails = {bid: email for bid, email in rows}

    for match in suggested:
        info = brand_info.get(uuid.UUID(match["brand_id"]), {})
        match["company_name"] = info.get("company_name")
        match["industry_category"] = info.get("industry_category")
        if match["connected"]:
            match["contact_email"] = contact_emails.get(uuid.UUID(match["brand_id"]))

    return {
        "creator_id": str(creator_id),
        "matches": suggested,
        "rejected_count": rejected_count,
    }


@router.post("/{creator_id}/matches/{match_id}/express-interest")
def express_interest(creator_id: uuid.UUID, match_id: uuid.UUID, db: Session = Depends(get_db)) -> dict:
    match = _get_own_match(creator_id, match_id, db)
    match.creator_interested = True
    db.commit()
    db.refresh(match)
    return _connection_dict(match, db)


@router.get("/{creator_id}/matches/{match_id}/messages")
def list_messages(creator_id: uuid.UUID, match_id: uuid.UUID, db: Session = Depends(get_db)) -> dict:
    match = _get_own_match(creator_id, match_id, db)
    if not (match.creator_interested or match.brand_interested):
        raise HTTPException(status_code=403, detail="Express interest first to unlock messaging.")
    rows = db.execute(select(Message).where(Message.match_id == match_id).order_by(Message.created_at)).scalars().all()
    return {"messages": [message_to_dict(m) for m in rows]}


@router.post("/{creator_id}/matches/{match_id}/messages")
def send_message(creator_id: uuid.UUID, match_id: uuid.UUID, payload: MessageCreate, db: Session = Depends(get_db)) -> dict:
    match = _get_own_match(creator_id, match_id, db)
    if not (match.creator_interested or match.brand_interested):
        raise HTTPException(status_code=403, detail="Express interest first to unlock messaging.")
    body = payload.body.strip()
    if not body:
        raise HTTPException(status_code=400, detail="Message body cannot be empty.")
    message = Message(match_id=match_id, sender_type=SenderType.creator, body=body)
    db.add(message)
    db.commit()
    db.refresh(message)
    return message_to_dict(message)
