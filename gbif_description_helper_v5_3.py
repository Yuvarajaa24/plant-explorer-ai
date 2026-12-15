
import re
import html
from urllib.parse import quote


# GBIF description type is free text, not a fixed enumeration.
# Accept descriptive categories but reject clearly unsuitable topics.
_BLOCKED_TYPES = {
    "medicinal", "medicine", "food", "edibility",
    "toxicity", "conservation", "legislation",
}

_ALLOWED_LANGUAGES = {"en", "eng", "english"}


def _clean_description(value):
    if not isinstance(value, str):
        return ""

    value = html.unescape(value)
    value = re.sub(r"<[^>]*>", " ", value)
    value = re.sub(r"\s+", " ", value).strip()
    return value


def _fallback(reason):
    return {
        "status": "english_fallback",
        "description_en": "",
        "translation_input": "",
        "source": "",
        "description_type": "",
        "language": "",
        "gbif_url": "",
        "reason": reason,
    }


def select_gbif_description(payload, taxon_key, max_characters=600):
    """Select one short, sourced English botanical description."""

    if not isinstance(payload, dict):
        return _fallback("Invalid GBIF response.")

    results = payload.get("results", [])
    if not isinstance(results, list):
        return _fallback("GBIF descriptions were unavailable.")

    candidates = []

    for item in results:
        if not isinstance(item, dict):
            continue

        language = str(item.get("language") or "").strip().lower()
        if language not in _ALLOWED_LANGUAGES:
            continue

        description_type = str(item.get("type") or "").strip().lower()

        if any(term in description_type for term in _BLOCKED_TYPES):
            continue

        source = str(item.get("source") or "").strip()
        if not source:
            continue

        description = _clean_description(item.get("description"))

        if len(description) < 40 or len(description) > max_characters:
            continue

        # Reject records that appear to discuss medicinal, food,
        # toxicity, conservation or human-use claims.
        unsafe_terms = (
            "medicinal", "medicine", "edible", "eaten",
            "food use", "toxic", "poisonous", "cure",
            "treatment", "therapeutic", "conservation status",
        )
        lower_text = description.casefold()
        if any(term in lower_text for term in unsafe_terms):
            continue

        candidates.append({
            "description_en": description,
            "translation_input": description,
            "source": source,
            "description_type": description_type,
            "language": language,
            "gbif_url": (
                "https://www.gbif.org/species/" + quote(str(taxon_key))
            ),
        })

    if not candidates:
        return _fallback("No suitable sourced English description found.")

    # Prefer general descriptions, then habitat and morphology.
    priority = {
        "general": 0,
        "description": 1,
        "morphology": 2,
        "habitat": 3,
        "biology": 4,
    }
    candidates.sort(
        key=lambda item: (
            priority.get(item["description_type"], 99),
            len(item["description_en"]),
        )
    )

    selected = candidates[0]
    selected["status"] = "description_found"
    selected["reason"] = ""
    return selected


def fetch_gbif_description(
    taxon_key,
    timeout=12,
    max_characters=600,
    requester=None,
):
    """Fetch descriptions for an already-verified GBIF taxon key.

    Pass requester only for offline tests. Normal app use makes one
    request to the GBIF Species descriptions endpoint.
    """

    key = str(taxon_key or "").strip()
    if not key.isdigit():
        return _fallback("A valid GBIF taxon key was not supplied.")

    if requester is None:
        import requests
        requester = requests.get

    url = f"https://api.gbif.org/v1/species/{key}/descriptions"

    try:
        response = requester(
            url,
            params={"limit": 50, "offset": 0},
            timeout=timeout,
        )
        response.raise_for_status()
        payload = response.json()

        return select_gbif_description(
            payload,
            key,
            max_characters=max_characters,
        )

    except Exception:
        return _fallback("GBIF description lookup is temporarily unavailable.")
