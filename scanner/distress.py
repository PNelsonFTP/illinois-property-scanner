"""Distress signal detection and scoring."""

from __future__ import annotations

import math
import re
from typing import Any

DISTRESS_KEYWORDS = [
    "foreclosure", "bank owned", "bank-owned", "reo", "pre-foreclosure",
    "short sale", "as-is", "as is", "fixer", "fixer-upper",
    "investor special", "estate sale", "probate", "motivated", "must sell",
    "cash only", "cash-only", "needs work", "handyman", "below market",
    "distress", "incomplete remodel", "good bones", "vacant", "abandoned",
    "wholesale", "assignment", "tax lien", "tax deed", "auction",
]

# Match whole terms once. "reo" inside "stereo" and "as is" in "as island"
# are not evidence. Accept MLS spelling variants such as AS/IS and short-sale.
_KEYWORD_PATTERN = re.compile(
    r"\b(?:"
    + "|".join(
        re.sub(r"[ -]", lambda _: r"[\s/\-–—]+", term)
        for term in sorted(set(DISTRESS_KEYWORDS), key=len, reverse=True)
    ) + r")\b"
)
_NEGATED = re.compile(
    r"\b(?:not|no|without|neither|isn't|isn’t)\s+"
    r"(?:(?:a|an|in|being|sold|offered)\s+)*"
    r"(?:(?:foreclosure|short sale|reo)\s+(?:or|nor|and)\s+(?:a\s+)?)?$"
)
# A completed rehab, a rehab loan or demolition of an outbuilding says little
# about the home's condition. Require a direct statement about the whole building.
_REQUIRED_WORK = re.compile(
    r"(?:^|[.!?;])\s*(?:(?:the|this)\s+)?(?:(?:existing|entire|main|current)\s+)?"
    r"(?:building|home|house|dwelling|structure|property)\s+(?:requires|needs)\s+"
    r"(?:a\s+)?(?:(?:complete|extensive|full|major|gut)\s+)?"
    r"(?:rehab(?:ilitation)?(?:\s+or\s+demolition)?|demolition)\s*(?=$|[.,;:!])"
)


def _keyword_tags(text: str) -> set[str]:
    tags: set[str] = set()
    text = text.lower()
    if _REQUIRED_WORK.search(text):
        tags.add("needs-work")
    for hit in _KEYWORD_PATTERN.finditer(text):
        tag = re.sub(r"[\s/\-–—]+", "-", hit[0])
        before = hit.string[max(0, hit.start() - 60):hit.start()]
        after = hit.string[hit.end():hit.end() + 50]
        if _NEGATED.search(before):
            continue
        if tag == "as-is" and re.search(r"\b(?:left|leave|kept|keep|remain)\s+$", before):
            continue
        if tag == "vacant" and (
            re.search(r"\b(?:if|adjacent|neighboring|neighbouring|adjoining|nearby)\s+$", before)
            or re.match(r"\s+(?:lot|land|parcel)\s+(?:next|on the other|on the opposite|across|adjacent)", after)
        ):
            continue
        tags.add(tag)
    return tags


STRONG_TAGS = {
    "foreclosure", "reo", "bank-owned", "bank owned", "pre-foreclosure",
    "short sale", "short-sale", "tax-lien", "tax lien", "tax-deed",
    "auction", "as-is", "as is", "fixer", "fixer-upper", "needs work",
    "needs-work", "cash-only", "incomplete-remodel",
    "handyman", "probate", "estate", "estate-sale", "vacant", "abandoned",
    "public-record", "tax-sale", "sheriff-sale", "sheriff sale", "tax sale",
}
_FLIP_OVERRIDES = STRONG_TAGS - {"vacant"}

AS_IS_TAGS = {
    "as-is", "as is", "fixer", "fixer-upper", "needs work", "handyman",
    "incomplete remodel", "good bones", "cash only", "cash-only",
    "incomplete-remodel", "needs-work", "good-bones",
}


def _safe_float(v: Any) -> float | None:
    if v is None:
        return None
    try:
        value = float(v) if isinstance(v, (int, float)) else float(str(v).replace("$", "").replace(",", "").strip())
        return value if math.isfinite(value) else None
    except ValueError:
        return None


def _safe_int(v: Any) -> int | None:
    f = _safe_float(v)
    return int(f) if f is not None else None


def extract_dom_from_details(details: list[dict] | None, *, cumulative: bool = False) -> int | None:
    """MLS blocks often put cumulative DOM before the current listing's DOM."""
    wanted = "cumulative days on market" if cumulative else "days on market"
    for block in details or []:
        for line in block.get("text") or []:
            label, _, value = line.partition(":")
            value = value.strip().replace(",", "")
            if " ".join(label.lower().split()) == wanted and value.isdecimal():
                return int(value)
    return None


def extract_original_price(details: list[dict] | None) -> float | None:
    if not details:
        return None
    for block in details:
        for line in block.get("text", []):
            if "original list price" in line.lower():
                m = re.search(r":\s*\$?\s*([\d,]+(?:\.\d+)?)", line)
                if m:
                    return _safe_float(m.group(1))
    return None


def extract_county(details: list[dict] | None) -> str | None:
    if not details:
        return None
    for block in details:
        for line in block.get("text", []):
            if line.lower().startswith("county:"):
                return line.split(":", 1)[1].strip()
    return None


def estimate_acres(record: dict[str, Any]) -> float | None:
    """Best-effort acres for land gating (distress path)."""
    if record.get("acres") is not None:
        try:
            return float(record["acres"])
        except (TypeError, ValueError):
            pass
    lot = str(record.get("lot_size") or "")
    m = re.search(r"([\d,.]+)\s*acres?\b", lot, re.I)
    if m:
        try:
            return float(m.group(1).replace(",", ""))
        except ValueError:
            pass
    m = re.search(r"([\d,]+(?:\.\d+)?)\s*sq\s*ft", lot, re.I)
    if m:
        try:
            return float(m.group(1).replace(",", "")) / 43560.0
        except ValueError:
            pass
    desc = record.get("description") or {}
    if isinstance(desc, dict) and desc.get("lot_sqft"):
        try:
            return float(desc["lot_sqft"]) / 43560.0
        except (TypeError, ValueError):
            pass
    return None


def build_text_blob(record: dict[str, Any]) -> str:
    desc = record.get("description")
    text = (desc.get("text") if isinstance(desc, dict) else desc) or ""
    notes = record.get("notes") or ""
    parts = [text]
    if notes and not text.startswith(notes):
        parts.append(notes)
    for block in record.get("details") or []:
        # Driving and parking instructions may say "if vacant". Agent and
        # owner data must not contribute to a property's distress score.
        if block.get("category") == "Agent Only Data":
            continue
        parts.extend(
            line for line in block.get("text") or []
            if not line.lower().startswith(("directions:", "owner name:"))
        )
    for kw in record.get("distress_keywords") or []:
        parts.append(str(kw))
    return " ".join(p for p in parts if p).lower()


def is_not_distressed_flip(text: str, config: dict | None = None) -> bool:
    phrases = [
        "not a distressed sale",
        "not distressed",
        "fully renovated and move-in ready",
        "fully renovated",
        "turnkey",
        "move-in ready",
        "newly renovated",
        "beautifully maintained",
        "immaculate",
        "like new",
        "completely updated",
    ]
    if config:
        phrases.extend(p.lower() for p in config.get("not_distressed_phrases", []))
    return any(p in text for p in phrases)


def is_land_type(ptype: str) -> bool:
    p = (ptype or "").lower()
    return p in {
        "land", "farm", "lot", "vacant land", "acreage", "lots/land", "vacant lot",
    } or "land" in p or p == "farm"


def has_as_is_signal(tags: set[str], text: str) -> bool:
    if tags & AS_IS_TAGS:
        return True
    return bool(_keyword_tags(text) & AS_IS_TAGS)


def _meaningful_price_cut(
    *,
    reduction_pct: float | None,
    price_reductions: int,
    min_publish_reduction_pct: float = 0.10,
) -> bool:
    """Publish bar for DOM+cut: ≥10% cut or ≥2 recorded reductions."""
    if reduction_pct is not None and reduction_pct >= min_publish_reduction_pct:
        return True
    if price_reductions >= 2:
        return True
    return False


def meets_publish_composite(
    tags: list[str] | set[str],
    *,
    score: int,
    text: str = "",
    config: dict | None = None,
    reduction_pct: float | None = None,
    price_reductions: int = 0,
) -> bool:
    """Require stronger evidence than DOM-only or price-cut-only."""
    cfg = (config or {}).get("distress", {})
    min_score = int(cfg.get("min_publish_score", 3))
    min_cut = float(
        cfg.get("min_meaningful_reduction_pct")
        or cfg.get("min_publish_reduction_pct", 0.10)
    )
    tagset = {t.lower() for t in tags}
    text = text or ""
    cuts = int(price_reductions or 0)

    tagset.update(_keyword_tags(text))
    if tagset & STRONG_TAGS:
        return True
    # Stale listing + any recorded cut is a real seller-motivation pair.
    if "high-dom" in tagset and "price-reduced" in tagset:
        return True
    if "high-dom" in tagset and bool(tagset & AS_IS_TAGS):
        return True
    # Meaningful cut alone (no high DOM) still counts — tiny trims do not.
    if "price-reduced" in tagset and _meaningful_price_cut(
        reduction_pct=reduction_pct,
        price_reductions=cuts,
        min_publish_reduction_pct=min_cut,
    ):
        return True
    return score >= max(min_score, 5) and bool(tagset & AS_IS_TAGS)


def detect_distress_signals(record: dict[str, Any], config: dict | None = None) -> dict[str, Any]:
    """Return distress metadata: tags, reasons, has_signal."""
    cfg = (config or {}).get("distress", {})
    high_dom = cfg.get("high_dom_days", 90)
    land_max = cfg.get("land_max_price_signal", 30000)
    mobile_max = cfg.get("mobile_max_price_signal", 50000)
    min_land_acres = float(cfg.get("min_land_acres_for_distress", 20))

    tags: set[str] = set()
    reasons: list[str] = []

    text = build_text_blob(record)
    ptype = (record.get("property_type") or "").lower()
    list_price = _safe_float(record.get("list_price"))
    dom = _safe_int(record.get("dom")) or extract_dom_from_details(record.get("details"))
    orig = _safe_float(record.get("original_list_price")) or extract_original_price(record.get("details"))
    acres = estimate_acres(record)

    # Explicit keywords from source
    for kw in record.get("distress_keywords") or []:
        if kw:
            tags.add(str(kw).lower().strip())
    for dt in record.get("distress_types") or []:
        if dt:
            tags.add(str(dt).lower().strip())

    # Text keyword scan (no bare "investor")
    for kw in sorted(_keyword_tags(text)):
        # "below market" on sub-threshold vacant lots is noise — Large land mode owns tracts.
        if kw == "below-market" and is_land_type(ptype):
            if acres is None or acres < min_land_acres:
                continue
        tags.add(kw)
        reasons.append(f"keyword: {kw}")

    # Foreclosure flag / source
    flags = record.get("flags") or {}
    if flags.get("is_foreclosure") or "foreclosure" in (record.get("source") or "").lower():
        tags.add("foreclosure")
        reasons.append("foreclosure listing")

    # DOM
    if dom and dom >= high_dom:
        tags.add("high-dom")
        reasons.append(f"high DOM ({dom} days)")

    # Price reduction (2% tags for discovery; publish composite uses 10%)
    cuts = _safe_int(record.get("price_cuts", record.get("price_reductions", 0))) or 0
    total_reduced = _safe_float(record.get("total_reduced"))
    reduction_pct: float | None = None
    if orig and list_price and orig > list_price:
        reduction_pct = (orig - list_price) / orig
        if (
            reduction_pct >= cfg.get("min_price_reduction_pct", 0.02)
            or "high-dom" in tags
            or cuts >= 2
        ):
            tags.add("price-reduced")
            reasons.append(f"price reduced {reduction_pct:.0%}")
            cuts = max(cuts, 1)
    elif cuts >= 1 or (total_reduced and total_reduced > 0):
        tags.add("price-reduced")
        reasons.append("price reduction recorded")

    # Auction
    if "auction" in (record.get("source") or record.get("listing_source") or "").lower():
        tags.add("auction")
        reasons.append("auction source")

    # Low price signals — land only when acreage meets large-tract threshold
    is_land = is_land_type(ptype)
    is_mobile = "mobile" in ptype or "manufactured" in ptype
    if is_land and list_price and list_price <= land_max:
        if acres is not None and acres >= min_land_acres:
            tags.add("below-market")
            reasons.append(f"large land under ${land_max:,} ({acres:g} ac)")
    elif is_mobile and list_price and list_price <= mobile_max and dom and dom >= 30:
        tags.add("below-market")
        reasons.append(f"mobile under ${mobile_max:,} with DOM")

    # An empty home can be ready for a quick close. Vacancy still counts on
    # its own, but cannot override the turnkey exclusion like foreclosure can.
    flip_text = text
    if "vacant" in tags:
        flip_text = re.sub(r"\bmove[\s–—-]+in[\s–—-]+ready\b", "move-in ready", text)
        flip_text = re.sub(
            r"\b(?:not|isn['’]t|never)\s+(?:a\s+)?"
            r"(?:move-in ready|turnkey|(?:fully|newly) renovated)\b",
            "", flip_text,
        )
    if not (tags & _FLIP_OVERRIDES) and is_not_distressed_flip(flip_text, config):
        return {
            "tags": [],
            "reasons": [],
            "has_signal": False,
            "dom": dom,
            "acres": acres,
            "excluded_as_flip": True,
            "meets_publish_composite": False,
            "reduction_pct": reduction_pct,
            "price_reductions": cuts,
        }

    score_preview = calculate_score(
        {**record, "dom": dom, "price_reductions": cuts},
        sorted(tags),
    )
    publish_ok = meets_publish_composite(
        tags,
        score=score_preview,
        config=config,
        reduction_pct=reduction_pct,
        price_reductions=cuts,
    )

    has_signal = bool(tags) or bool(reasons)
    return {
        "tags": sorted(tags),
        "reasons": reasons,
        "has_signal": has_signal,
        "dom": dom,
        "acres": acres,
        "original_list_price": orig,
        "excluded_as_flip": False,
        "meets_publish_composite": publish_ok,
        "score_preview": score_preview,
        "reduction_pct": reduction_pct,
        "price_reductions": cuts,
    }


def calculate_score(record: dict[str, Any], tags: list[str] | None = None) -> int:
    """Weighted distress score 1-10."""
    tagset = {t.lower() for t in (tags if tags is not None else record.get("distress_types") or [])}
    if tags is None:
        tagset.update(_keyword_tags(build_text_blob(record)))
    score = 0

    if any(t in tagset for t in ["foreclosure", "reo", "bank-owned", "bank owned", "auction"]):
        score += 3
    if "pre-foreclosure" in tagset:
        score += 2
    if "short sale" in tagset or "short-sale" in tagset:
        score += 2
    if any(t in tagset for t in ["tax-lien", "tax lien", "tax-deed"]):
        score += 3
    if any(t in tagset for t in ["estate", "estate-sale", "probate"]):
        score += 1

    dom = _safe_int(record.get("dom")) or extract_dom_from_details(record.get("details"))
    if dom:
        if dom >= 365:
            score += 3
        elif dom >= 180:
            score += 2
        elif dom >= 90:
            score += 1

    cuts = _safe_int(record.get("price_reductions", record.get("price_cuts", 0))) or 0
    if cuts >= 2:
        score += 2
    elif cuts >= 1:
        score += 1

    if any(t in tagset for t in ["below-market", "below market"]):
        score += 2

    if tagset & AS_IS_TAGS:
        score += 2

    if any(t in tagset for t in ["vacant", "abandoned"]):
        score += 2
    if "motivated" in tagset:
        score += 1

    return min(max(score, 1), 10)
