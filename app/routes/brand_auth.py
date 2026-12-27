import re

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.auth import create_session_token, hash_password, verify_password, verify_session_token
from app.database import get_db
from app.models import Brand, User
from app.models.enums import UserType

router = APIRouter(prefix="/auth/brand", tags=["brand-auth"])

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class BrandSignup(BaseModel):
    email: str
    password: str
    company_name: str


class BrandLogin(BaseModel):
    email: str
    password: str


def _session_dict(user: User, brand: Brand) -> dict:
    return {
        "token": create_session_token(user.id),
        "brand_id": str(brand.id),
        "company_name": brand.company_name,
        "email": user.email,
    }


@router.post("/signup")
def signup(payload: BrandSignup, db: Session = Depends(get_db)) -> dict:
    email = payload.email.strip().lower()
    if not _EMAIL_RE.match(email):
        raise HTTPException(status_code=400, detail="Enter a valid email address.")
    if len(payload.password) < 8:
        raise HTTPException(status_code=400, detail="Password must be at least 8 characters.")
    if not payload.company_name.strip():
        raise HTTPException(status_code=400, detail="Company name is required.")

    existing = db.execute(select(User).where(User.email == email)).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(status_code=409, detail="An account with this email already exists.")

    user = User(email=email, password_hash=hash_password(payload.password), user_type=UserType.brand)
    db.add(user)
    db.flush()

    brand = Brand(user_id=user.id, company_name=payload.company_name.strip())
    db.add(brand)
    db.commit()
    db.refresh(brand)

    return _session_dict(user, brand)


@router.post("/login")
def login(payload: BrandLogin, db: Session = Depends(get_db)) -> dict:
    email = payload.email.strip().lower()
    user = db.execute(
        select(User).where(User.email == email, User.user_type == UserType.brand)
    ).scalar_one_or_none()
    if user is None or not verify_password(payload.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Incorrect email or password.")

    brand = db.execute(select(Brand).where(Brand.user_id == user.id)).scalar_one_or_none()
    if brand is None:
        raise HTTPException(status_code=404, detail="No brand profile for this account.")

    return _session_dict(user, brand)


def get_current_brand(
    authorization: str | None = Header(default=None), db: Session = Depends(get_db)
) -> Brand:
    """FastAPI dependency: resolves the bearer token in the Authorization header to the
    logged-in brand, or raises 401. Use on any route that should only be reachable by a
    signed-in brand."""
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Please log in to continue.")

    token = authorization[len("bearer "):].strip()
    user_id = verify_session_token(token)
    if user_id is None:
        raise HTTPException(status_code=401, detail="Your session has expired. Please log in again.")

    brand = db.execute(select(Brand).where(Brand.user_id == user_id)).scalar_one_or_none()
    if brand is None:
        raise HTTPException(status_code=401, detail="Please log in to continue.")
    return brand
