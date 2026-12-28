import uuid

from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.database import get_db
from app.langgraph_flows.matching import BrandNotFoundError, CreatorNotFoundError, run_matching_flow
from app.models import Brand, CreatorProfile, Match, Message, SocialAccount, User
from app.models.enums import SenderType
from app.routes.brand_auth import get_current_brand
from app.routes.match_response import match_to_dict, message_to_dict, partition_and_sort
from app.services.gemini_client import GeminiAPIError

router = APIRouter(prefix="/brands", tags=["brands"])


class BrandUpdate(BaseModel):
    company_name: str | None = None
    industry_category: str | None = None
    budget_range_min: int | None = None
    budget_range_max: int | None = None
    target_age_min: int | None = None
    target_age_max: int | None = None
    target_gender: str | None = None
    target_locations: str | None = None


class MessageCreate(BaseModel):
    body: str


def _brand_to_dict(brand: Brand) -> dict:
    return {
        "brand_id": str(brand.id),
        "company_name": brand.company_name,
        "industry_category": brand.industry_category,
        "budget_range_min": brand.budget_range_min,
        "budget_range_max": brand.budget_range_max,
        "target_age_min": brand.target_age_min,
        "target_age_max": brand.target_age_max,
        "target_gender": brand.target_gender,
        "target_locations": brand.target_locations,
    }


def _get_own_match(brand: Brand, match_id: uuid.UUID, db: Session) -> Match:
    match = db.get(Match, match_id)
    if match is None or match.brand_id != brand.id:
        raise HTTPException(status_code=404, detail="Match not found.")
    return match


def _connection_dict(match: Match, db: Session) -> dict:
    connected = match.creator_interested or match.brand_interested
    contact_email = None
    if connected:
        row = db.execute(
            select(User.email).join(CreatorProfile, CreatorProfile.user_id == User.id).where(CreatorProfile.id == match.creator_id)
        ).first()
        contact_email = row[0] if row else None
    return {
        "match_id": str(match.id),
        "creator_id": str(match.creator_id),
        "creator_interested": match.creator_interested,
        "brand_interested": match.brand_interested,
        "connected": connected,
        "contact_email": contact_email,
    }


@router.get("/me")
def get_my_brand(brand: Brand = Depends(get_current_brand)) -> dict:
    return _brand_to_dict(brand)


@router.patch("/{brand_id}")
def update_brand(
    brand_id: uuid.UUID, payload: BrandUpdate, db: Session = Depends(get_db), brand: Brand = Depends(get_current_brand)
) -> dict:
    """Update any subset of a brand's own fields. Fields left out of the request body are
    unchanged. A brand may only edit its own profile."""
    if brand.id != brand_id:
        raise HTTPException(status_code=403, detail="You can only edit your own brand profile.")

    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(brand, field, value)

    # Existing matches were scored against the old brand data, so they're stale once any
    # field changes — clear them and let the next "suggested creators" call recompute.
    # Matches either side has already expressed interest in are left alone so an in-progress
    # connection (and its message history) survives an unrelated profile edit.
    db.execute(
        delete(Match).where(
            Match.brand_id == brand_id,
            Match.creator_interested.is_(False),
            Match.brand_interested.is_(False),
        )
    )

    db.commit()
    db.refresh(brand)
    return _brand_to_dict(brand)


@router.get("/{brand_id}/suggested-creators")
async def suggested_creators(
    brand_id: uuid.UUID, db: Session = Depends(get_db), brand: Brand = Depends(get_current_brand)
) -> dict:
    """AI-scored creator suggestions for a brand, same matching engine as the creator-side
    suggested-brands — audience fit, engagement quality, content fit. Only considers
    creators with an active, connected Instagram account that Instagram itself doesn't
    classify as a business."""
    if brand.id != brand_id:
        raise HTTPException(status_code=403, detail="You can only view suggestions for your own brand.")

    rows = db.execute(
        select(CreatorProfile.id, SocialAccount.username, SocialAccount.follower_count, SocialAccount.account_type)
        .join(SocialAccount, SocialAccount.creator_id == CreatorProfile.id)
        .where(SocialAccount.is_active.is_(True))
    ).all()
    creator_info = {
        creator_id: {"username": username, "follower_count": follower_count}
        for creator_id, username, follower_count, account_type in rows
        if account_type != "BUSINESS"
    }
    creator_ids = list(creator_info.keys())

    existing_matches = db.execute(select(Match).where(Match.brand_id == brand_id)).scalars().all()
    matches_by_creator = {m.creator_id: m for m in existing_matches}

    all_results: list[dict] = []

    for creator_id in creator_ids:
        existing = matches_by_creator.get(creator_id)
        if existing is not None:
            all_results.append(
                match_to_dict(
                    existing.id, "creator_id", existing.creator_id, existing.match_score, existing.match_reasoning,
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
                result["match_id"], "creator_id", creator_id, result["match_score"], result["match_reasoning"],
                result["is_non_obvious"], result["status"],
            )
        )

    suggested, rejected_count = partition_and_sort(all_results)

    connected_creator_ids = {uuid.UUID(m["creator_id"]) for m in suggested if m["connected"]}
    contact_emails: dict[uuid.UUID, str] = {}
    if connected_creator_ids:
        rows = db.execute(
            select(CreatorProfile.id, User.email)
            .join(User, User.id == CreatorProfile.user_id)
            .where(CreatorProfile.id.in_(connected_creator_ids))
        ).all()
        contact_emails = {cid: email for cid, email in rows}

    for match in suggested:
        info = creator_info.get(uuid.UUID(match["creator_id"]), {})
        match["username"] = info.get("username")
        match["follower_count"] = info.get("follower_count")
        if match["connected"]:
            match["contact_email"] = contact_emails.get(uuid.UUID(match["creator_id"]))

    return {
        "brand_id": str(brand_id),
        "matches": suggested,
        "rejected_count": rejected_count,
    }


@router.post("/{brand_id}/matches/{match_id}/express-interest")
def express_interest(
    brand_id: uuid.UUID, match_id: uuid.UUID, db: Session = Depends(get_db), brand: Brand = Depends(get_current_brand)
) -> dict:
    if brand.id != brand_id:
        raise HTTPException(status_code=403, detail="You can only act as your own brand.")
    match = _get_own_match(brand, match_id, db)
    match.brand_interested = True
    db.commit()
    db.refresh(match)
    return _connection_dict(match, db)


@router.get("/{brand_id}/matches/{match_id}/messages")
def list_messages(
    brand_id: uuid.UUID, match_id: uuid.UUID, db: Session = Depends(get_db), brand: Brand = Depends(get_current_brand)
) -> dict:
    if brand.id != brand_id:
        raise HTTPException(status_code=403, detail="You can only act as your own brand.")
    match = _get_own_match(brand, match_id, db)
    if not (match.creator_interested or match.brand_interested):
        raise HTTPException(status_code=403, detail="Express interest first to unlock messaging.")
    rows = db.execute(select(Message).where(Message.match_id == match_id).order_by(Message.created_at)).scalars().all()
    return {"messages": [message_to_dict(m) for m in rows]}


@router.post("/{brand_id}/matches/{match_id}/messages")
def send_message(
    brand_id: uuid.UUID, match_id: uuid.UUID, payload: MessageCreate, db: Session = Depends(get_db),
    brand: Brand = Depends(get_current_brand),
) -> dict:
    if brand.id != brand_id:
        raise HTTPException(status_code=403, detail="You can only act as your own brand.")
    match = _get_own_match(brand, match_id, db)
    if not (match.creator_interested or match.brand_interested):
        raise HTTPException(status_code=403, detail="Express interest first to unlock messaging.")
    body = payload.body.strip()
    if not body:
        raise HTTPException(status_code=400, detail="Message body cannot be empty.")
    message = Message(match_id=match_id, sender_type=SenderType.brand, body=body)
    db.add(message)
    db.commit()
    db.refresh(message)
    return message_to_dict(message)
