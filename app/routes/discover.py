from statistics import mean

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import Post, SocialAccount

router = APIRouter(prefix="/discover", tags=["discover"])

RECENT_POSTS_SHOWN = 3
HIGHLY_RESPONSIVE_RATE = 0.03
RESPONSIVE_RATE = 0.015

# Instagram's `country` breakdown returns ISO 3166-1 alpha-2 codes (e.g. "IN"), not names,
# so a plain substring match against a typed country name never matches. This maps common
# names/aliases to their code; anything not listed falls back to treating the input as
# already being a code.
COUNTRY_NAME_TO_CODE = {
    "india": "IN", "united states": "US", "usa": "US", "america": "US",
    "united kingdom": "GB", "uk": "GB", "britain": "GB", "great britain": "GB",
    "canada": "CA", "australia": "AU", "united arab emirates": "AE", "uae": "AE",
    "pakistan": "PK", "bangladesh": "BD", "sri lanka": "LK", "nepal": "NP",
    "singapore": "SG", "malaysia": "MY", "germany": "DE", "france": "FR",
    "qatar": "QA", "saudi arabia": "SA", "south africa": "ZA", "nigeria": "NG",
    "ghana": "GH", "kenya": "KE", "philippines": "PH", "indonesia": "ID",
    "brazil": "BR", "mexico": "MX", "spain": "ES", "italy": "IT",
    "netherlands": "NL", "new zealand": "NZ", "ireland": "IE", "japan": "JP",
    "south korea": "KR", "china": "CN", "russia": "RU", "turkey": "TR",
    "egypt": "EG", "kuwait": "KW", "oman": "OM", "bahrain": "BH",
}


def _normalize_country(country: str) -> str:
    key = country.strip().lower()
    return COUNTRY_NAME_TO_CODE.get(key, country.strip().upper())


def _location_match_pct(demographics: dict, country: str | None) -> float | None:
    """% of a creator's followers (by country) located in the given place. Computed from
    real synced demographics, not guessed."""
    if not (country or "").strip():
        return None
    target_code = _normalize_country(country)
    results = ((demographics or {}).get("country") or {}).get("results") or []
    if not results:
        return None
    total = sum(r.get("value", 0) for r in results) or 1
    matched = sum(
        r.get("value", 0)
        for r in results
        if any(str(d).strip().upper() == target_code for d in (r.get("dimension_values") or []))
    )
    return matched / total


def _parse_age_bucket(bucket: str) -> tuple[int, int] | None:
    bucket = (bucket or "").strip()
    if bucket.endswith("+"):
        try:
            return int(bucket[:-1]), 200
        except ValueError:
            return None
    parts = bucket.split("-")
    if len(parts) == 2:
        try:
            return int(parts[0]), int(parts[1])
        except ValueError:
            return None
    return None


def _age_gender_match_pct(
    demographics: dict, age_min: int | None, age_max: int | None, gender: str | None
) -> float | None:
    """% of a creator's followers (by age+gender) inside the given range/gender."""
    if age_min is None and age_max is None and not gender:
        return None
    results = ((demographics or {}).get("age_gender") or {}).get("results") or []
    if not results:
        return None

    lo = age_min if age_min is not None else 0
    hi = age_max if age_max is not None else 200
    gender_norm = (gender or "").strip().lower()
    gender_filter = "m" if gender_norm.startswith("m") else "f" if gender_norm.startswith("f") else None

    total = sum(r.get("value", 0) for r in results) or 1
    matched = 0
    for r in results:
        dims = r.get("dimension_values") or []
        if len(dims) < 2:
            continue
        age_bucket, g = dims[0], dims[1]
        parsed = _parse_age_bucket(age_bucket)
        age_ok = parsed is None or (lo <= parsed[1] and parsed[0] <= hi)
        gender_ok = gender_filter is None or (g or "").strip().lower().startswith(gender_filter)
        if age_ok and gender_ok:
            matched += r.get("value", 0)
    return matched / total


def _label_for(engagement_rate: float) -> str:
    if engagement_rate >= HIGHLY_RESPONSIVE_RATE:
        return "Highly responsive"
    if engagement_rate >= RESPONSIVE_RATE:
        return "Responsive"
    return "Growing audience"


@router.get("/creators")
def discover_creators(
    db: Session = Depends(get_db),
    country: str | None = Query(default=None, description="e.g. India"),
    min_followers: int | None = Query(default=None),
    max_followers: int | None = Query(default=None),
    age_min: int | None = Query(default=None),
    age_max: int | None = Query(default=None),
    gender: str | None = Query(default=None, description="male, female, or all"),
    keyword: str | None = Query(default=None, description="matched against recent captions"),
) -> dict:
    """Brand-side creator search: filters on real synced data only (follower count,
    audience demographics, caption text) — never on anything invented."""
    accounts = db.execute(select(SocialAccount).where(SocialAccount.is_active.is_(True))).scalars().all()

    results = []
    for account in accounts:
        if min_followers is not None and (account.follower_count or 0) < min_followers:
            continue
        if max_followers is not None and (account.follower_count or 0) > max_followers:
            continue

        demographics = account.audience_demographics or {}
        location_pct = _location_match_pct(demographics, country)
        if country and not location_pct:
            continue
        age_gender_pct = _age_gender_match_pct(demographics, age_min, age_max, gender)
        if (age_min is not None or age_max is not None or gender) and not age_gender_pct:
            continue

        posts = db.execute(
            select(Post).where(Post.social_account_id == account.id).order_by(Post.posted_at.desc())
        ).scalars().all()
        if not posts:
            continue

        if keyword:
            kw = keyword.strip().lower()
            if not any(kw in (p.caption or "").lower() for p in posts):
                continue

        avg_likes = mean(p.like_count or 0 for p in posts)
        avg_comments = mean(p.comments_count or 0 for p in posts)
        engagement_rate = (avg_likes + avg_comments) / account.follower_count if account.follower_count else 0.0

        results.append({
            "social_account_id": str(account.id),
            "creator_id": str(account.creator_id),
            "username": account.username,
            "follower_count": account.follower_count,
            "avg_likes": round(avg_likes, 1),
            "avg_comments": round(avg_comments, 1),
            "engagement_rate": round(engagement_rate, 4),
            "label": _label_for(engagement_rate),
            "location_match_pct": round(location_pct, 2) if location_pct is not None else None,
            "age_gender_match_pct": round(age_gender_pct, 2) if age_gender_pct is not None else None,
            "recent_posts": [
                {
                    "post_id": str(p.id),
                    "media_type": p.media_type,
                    "media_url": p.media_url,
                    "caption_snippet": (p.caption or "")[:80],
                }
                for p in posts[:RECENT_POSTS_SHOWN]
            ],
        })

    results.sort(key=lambda r: r["engagement_rate"], reverse=True)
    return {"count": len(results), "creators": results}
