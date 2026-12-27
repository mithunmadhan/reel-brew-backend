from statistics import mean

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import Brand, Post, SocialAccount
from app.routes.brand_auth import get_current_brand

router = APIRouter(prefix="/discover", tags=["discover"])

RECENT_POSTS_SHOWN = 3
HIGHLY_RESPONSIVE_RATE = 0.03
RESPONSIVE_RATE = 0.015

# Instagram's `country` breakdown returns ISO 3166-1 alpha-2 codes (e.g. "IN"), not names,
# so a plain substring match against a typed country name never matches. This maps every
# ISO 3166-1 short English name (plus a few common aliases) to its code; anything not
# listed falls back to treating the input as already being a code.
COUNTRY_NAME_TO_CODE = {
    "afghanistan": "AF", "albania": "AL", "algeria": "DZ", "andorra": "AD", "angola": "AO",
    "argentina": "AR", "armenia": "AM", "australia": "AU", "austria": "AT", "azerbaijan": "AZ",
    "bahamas": "BS", "bahrain": "BH", "bangladesh": "BD", "barbados": "BB", "belarus": "BY",
    "belgium": "BE", "belize": "BZ", "benin": "BJ", "bhutan": "BT", "bolivia": "BO",
    "bosnia": "BA", "bosnia and herzegovina": "BA", "botswana": "BW", "brazil": "BR",
    "brunei": "BN", "bulgaria": "BG", "burkina faso": "BF", "burundi": "BI", "cambodia": "KH",
    "cameroon": "CM", "canada": "CA", "chad": "TD", "chile": "CL", "china": "CN",
    "colombia": "CO", "congo": "CG", "costa rica": "CR", "croatia": "HR", "cuba": "CU",
    "cyprus": "CY", "czech republic": "CZ", "czechia": "CZ", "denmark": "DK", "djibouti": "DJ",
    "dominican republic": "DO", "ecuador": "EC", "egypt": "EG", "el salvador": "SV",
    "estonia": "EE", "eswatini": "SZ", "ethiopia": "ET", "fiji": "FJ", "finland": "FI",
    "france": "FR", "gabon": "GA", "gambia": "GM", "georgia": "GE", "germany": "DE",
    "ghana": "GH", "greece": "GR", "guatemala": "GT", "guinea": "GN", "haiti": "HT",
    "honduras": "HN", "hong kong": "HK", "hungary": "HU", "iceland": "IS", "india": "IN",
    "indonesia": "ID", "iran": "IR", "iraq": "IQ", "ireland": "IE", "israel": "IL",
    "italy": "IT", "ivory coast": "CI", "jamaica": "JM", "japan": "JP", "jordan": "JO",
    "kazakhstan": "KZ", "kenya": "KE", "kuwait": "KW", "kyrgyzstan": "KG", "laos": "LA",
    "latvia": "LV", "lebanon": "LB", "liberia": "LR", "libya": "LY", "liechtenstein": "LI",
    "lithuania": "LT", "luxembourg": "LU", "macau": "MO", "madagascar": "MG", "malawi": "MW",
    "malaysia": "MY", "maldives": "MV", "mali": "ML", "malta": "MT", "mauritius": "MU",
    "mexico": "MX", "moldova": "MD", "monaco": "MC", "mongolia": "MN", "montenegro": "ME",
    "morocco": "MA", "mozambique": "MZ", "myanmar": "MM", "namibia": "NA", "nepal": "NP",
    "netherlands": "NL", "new zealand": "NZ", "nicaragua": "NI", "niger": "NE",
    "nigeria": "NG", "north korea": "KP", "north macedonia": "MK", "norway": "NO",
    "oman": "OM", "pakistan": "PK", "palestine": "PS", "panama": "PA",
    "papua new guinea": "PG", "paraguay": "PY", "peru": "PE", "philippines": "PH",
    "poland": "PL", "portugal": "PT", "qatar": "QA", "romania": "RO", "russia": "RU",
    "rwanda": "RW", "saudi arabia": "SA", "senegal": "SN", "serbia": "RS",
    "sierra leone": "SL", "singapore": "SG", "slovakia": "SK", "slovenia": "SI",
    "somalia": "SO", "south africa": "ZA", "south korea": "KR", "south sudan": "SS",
    "spain": "ES", "sri lanka": "LK", "sudan": "SD", "suriname": "SR", "sweden": "SE",
    "switzerland": "CH", "syria": "SY", "taiwan": "TW", "tajikistan": "TJ", "tanzania": "TZ",
    "thailand": "TH", "togo": "TG", "trinidad and tobago": "TT", "tunisia": "TN",
    "turkey": "TR", "turkmenistan": "TM", "uganda": "UG", "ukraine": "UA",
    "united arab emirates": "AE", "uae": "AE",
    "united kingdom": "GB", "uk": "GB", "britain": "GB", "great britain": "GB", "england": "GB",
    "united states": "US", "usa": "US", "america": "US", "us": "US",
    "uruguay": "UY", "uzbekistan": "UZ", "venezuela": "VE", "vietnam": "VN",
    "yemen": "YE", "zambia": "ZM", "zimbabwe": "ZW",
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


def _city_match_pct(demographics: dict, city: str | None) -> float | None:
    """% of a creator's followers (by city) located in the given city. Instagram's `city`
    breakdown is free text like "Karur, Tamil Nadu", not a code, so this matches on
    substring rather than an exact lookup."""
    if not (city or "").strip():
        return None
    target = city.strip().lower()
    results = ((demographics or {}).get("city") or {}).get("results") or []
    if not results:
        return None
    total = sum(r.get("value", 0) for r in results) or 1
    matched = sum(
        r.get("value", 0)
        for r in results
        if any(target in str(d).strip().lower() for d in (r.get("dimension_values") or []))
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


@router.get("/countries")
def list_countries(brand: Brand = Depends(get_current_brand)) -> dict:
    """Country names for the frontend's autocomplete list, so typed input lines up with
    what the country-code matching actually understands."""
    names = sorted({name.title() for name in COUNTRY_NAME_TO_CODE if len(name) > 3})
    return {"countries": names}


@router.get("/cities")
def list_cities(db: Session = Depends(get_db), brand: Brand = Depends(get_current_brand)) -> dict:
    """Cities actually present in connected creators' synced audience data — not a static
    list, since any fixed list would either miss real cities or suggest ones nobody has."""
    accounts = db.execute(select(SocialAccount).where(SocialAccount.is_active.is_(True))).scalars().all()
    names: set[str] = set()
    for account in accounts:
        results = ((account.audience_demographics or {}).get("city") or {}).get("results") or []
        for r in results:
            for d in r.get("dimension_values") or []:
                if d:
                    names.add(str(d).strip())
    return {"cities": sorted(names)}


@router.get("/creators")
def discover_creators(
    db: Session = Depends(get_db),
    brand: Brand = Depends(get_current_brand),
    country: str | None = Query(default=None, description="e.g. India"),
    city: str | None = Query(default=None, description="e.g. Chennai"),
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
        # Instagram classifies connected accounts as "BUSINESS" or "MEDIA_CREATOR". Brands are
        # here to find individual creators to partner with, not other businesses, so exclude
        # accounts Instagram itself has classified as a business. account_type is null for
        # accounts connected before this field existed — treat those as creators until refreshed.
        if account.account_type == "BUSINESS":
            continue
        if min_followers is not None and (account.follower_count or 0) < min_followers:
            continue
        if max_followers is not None and (account.follower_count or 0) > max_followers:
            continue

        demographics = account.audience_demographics or {}
        location_pct = _location_match_pct(demographics, country)
        if country and not location_pct:
            continue
        city_pct = _city_match_pct(demographics, city)
        if city and not city_pct:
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

        match_components = [pct for pct in (location_pct, city_pct, age_gender_pct) if pct is not None]
        overall_match_pct = sum(match_components) / len(match_components) if match_components else None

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
            "city_match_pct": round(city_pct, 2) if city_pct is not None else None,
            "age_gender_match_pct": round(age_gender_pct, 2) if age_gender_pct is not None else None,
            "overall_match_pct": round(overall_match_pct, 2) if overall_match_pct is not None else None,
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

    results.sort(key=lambda r: (r["overall_match_pct"] if r["overall_match_pct"] is not None else -1, r["engagement_rate"]), reverse=True)
    return {"count": len(results), "creators": results}
