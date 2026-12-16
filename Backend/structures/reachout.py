"""Validated persistence for reachout opportunities and their proposal jobs."""

import hashlib
import math
import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import urljoin, urlsplit

import requests
from pymongo import ReturnDocument, timeout
from pymongo.errors import DuplicateKeyError

from database import connect_to_database
from env_controller import getCaseDatabaseName, getUserDatabaseName, getEnvKey

STATUSES = ("found", "processing", "reached-out", "failed", "crashed", "ignored")
PAGE_SIZE = 25
_PROTECTED_STATUSES = ("reached-out", "ignored")
_PUBLIC_FIELDS = {"_id", "patent_id", "client_account_id", "parent_company", "managing_firm",
                  "found_url", "email_addresses", "preliminary_review_link", "email_content",
                  "created_at", "last_updated", "reached_out_at", "status", "proposal_status",
                  "public_patent_id", "qualified_products", "evidence"}


class ReachoutConflict(ValueError):
    """The operation conflicts with the opportunity's current state."""


def now():
    return datetime.now(timezone.utc)


def collection():
    environment = os.getenv("ENVIRONMENT", "dev").lower()
    suffix = "PROD" if environment == "prod" else "TEST" if environment == "test" else "DEV"
    fallback = "reachout" if suffix == "PROD" else "reachout_" + suffix.lower()
    return connect_to_database()[os.getenv("REACHOUT_DATABASE_NAME_" + suffix) or fallback]


def text(value, field, limit=500, optional=False):
    if optional and value in (None, ""):
        return ""
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError(f"{field} must be a non-empty string of at most {limit} characters")
    return value.strip()


def opportunity_uuid(value):
    try:
        return str(uuid.UUID(text(value, "opportunity_id", 36)))
    except ValueError as exc:
        raise ValueError("opportunity_id must be a UUID") from exc


def normalize_patent_id(value):
    value = re.sub(r"[^A-Z0-9]", "", str(value or "").upper())
    # Treat a USPTO grant number with or without US/kind code as the same grant.
    # Retain foreign prefixes and design/reissue/plant identifiers.
    match = re.fullmatch(r"(?:US)?((?:D|RE|PP)?\d+)(?:[A-Z]\d?)?", value)
    if match:
        return match.group(1).lstrip("0") or "0"
    return value


def organization_key(value):
    words = re.sub(r"[\W_]+", " ", str(value or "").casefold()).split()
    while words and words[-1] in {
        "inc", "incorporated", "llc", "ltd", "limited", "corp", "corporation", "co", "company",
        "plc", "llp", "gmbh", "ag", "sa",
    }:
        words.pop()
    return " ".join(words)


def overlap_score(hit):
    """Match the Case Details product score (average stored scores; positive JS rounding)."""
    scores = []
    for row in hit.get("similar_claims") or ():
        if not isinstance(row, dict):
            continue
        score = row.get("calculated_similarity_score")
        if score is None:
            score = row.get("similarity_score")
        try:
            score = float(score)
        except (ValueError, TypeError):
            continue
        if math.isfinite(score) and 0 <= score <= 1:
            scores.append(score)
    return math.floor(sum(scores) * 100 / len(scores) + 0.5) if scores else 0


def _url(value, name):
    value = text(value, name, 2048)
    parts = urlsplit(value)
    if parts.scheme not in ("https", "http") or not parts.hostname or parts.username or parts.password:
        raise ValueError(f"{name} must be a public HTTP(S) URL")
    return value


def _uspto_url(value):
    value = _url(value, "found_url")
    parts = urlsplit(value)
    if (parts.scheme != "https" or not
        (parts.hostname == "uspto.gov" or parts.hostname.endswith(".uspto.gov"))
        or parts.port not in (443, None)):
        raise ValueError("found_url must be an HTTPS USPTO URL")
    return value


def verify_uspto_url(value, public_patent_id, application_number):
    """Resolve only USPTO destinations, then verify the grant/application against ODP."""
    from sources.USPTO import USPTOPatentAPI

    url = _uspto_url(value)
    if not re.fullmatch(r"\d{8}", application_number):
        raise ValueError("application_number must be an eight-digit USPTO application number")
    patent = normalize_patent_id(public_patent_id)
    allowed_identifiers = {patent, normalize_patent_id(application_number)}
    for _ in range(5):
        with requests.get(url, allow_redirects=False, stream=True, timeout=(5, 12)) as response:
            if response.is_redirect:
                url = _uspto_url(urljoin(url, response.headers["Location"]))
                continue
            response.raise_for_status()
            if not 200 <= response.status_code < 300:
                raise ValueError("found_url did not return a successful response")
            break
    else:
        raise ValueError("found_url redirected too many times")
    url_parts = re.findall(r"[a-zA-Z]*\d+[a-zA-Z]*\d*", urlsplit(url).path + "?" + urlsplit(url).query)
    if not allowed_identifiers.intersection(map(normalize_patent_id, url_parts)):
        raise ValueError("found_url does not identify this patent or application")
    client = USPTOPatentAPI(api_key=getEnvKey("uspto"))
    try:
        info = client.get_application_metadata(application_number)
    finally:
        client.session.close()
    if not any(
        str(row.get("applicationNumberText")) == application_number
        and normalize_patent_id((row.get("applicationMetaData") or {}).get("patentNumber")) == patent
        for row in (info or {}).get("patentFileWrapperDataBag", []) if isinstance(row, dict)
    ):
        raise ValueError("USPTO did not verify this patent/application pair")
    return value


def get_case(entry):
    """Return only the case identified by this entry, after verifying the account."""
    db = connect_to_database()
    case = db[getCaseDatabaseName()].find_one({"_id": entry["patent_id"]})
    account_id = entry["client_account_id"]
    if not case or account_id not in (case.get("created_by"), case.get("owner"), case.get("assigned_to")):
        raise LookupError("Reachout case is unavailable for that account")
    if not db[getUserDatabaseName()].find_one({"_id": account_id}, {"_id": 1}):
        raise LookupError("Reachout account does not exist")
    return case


def qualified_matches(case, products, parent_company):
    if not isinstance(products, list) or not 3 <= len(products) <= 100:
        raise ValueError("At least three qualified products are required")
    eligible = {}
    for hit in case.get("infringements") or ():
        if isinstance(hit, dict) and hit.get("product_id"):
            product_id = str(hit["product_id"])
            eligible[product_id] = max(eligible.get(product_id, 0), overlap_score(hit))
    result, seen_products, seen_manufacturers = [], set(), set()
    owner = organization_key(parent_company)
    for product in products:
        if not isinstance(product, dict):
            raise ValueError("Each qualifying product must be an object")
        product_id = text(product.get("product_id"), "product_id")
        manufacturer = text(product.get("manufacturer"), "manufacturer")
        key = organization_key(manufacturer)
        source = _url(product.get("manufacturer_source"), "manufacturer_source")
        score = eligible.get(product_id, 0)
        if not key or key == owner or score < 75:
            raise ValueError("Qualifying products must be non-owner products with at least 75% overlap")
        if product_id in seen_products or key in seen_manufacturers:
            continue
        seen_products.add(product_id)
        seen_manufacturers.add(key)
        result.append(dict(product_id=product_id, manufacturer=manufacturer,
                           manufacturer_source=source, score=score))
    if len(result) < 3:
        raise ValueError("Three distinct products from three distinct manufacturers are required")
    return result


def _contact_evidence(evidence, emails, firm):
    if not isinstance(evidence, dict) or not isinstance(evidence.get("contact_sources"), dict):
        raise ValueError("Owner and contact evidence are required")
    sources = {str(key).strip().lower(): value for key, value in evidence["contact_sources"].items()}
    provider = evidence.get("owner_provider", "uspto")
    if provider not in ("uspto", "google-patents", "free-patents-online"):
        raise ValueError("Unknown patent evidence provider")
    return {
        "owner_provider": provider,
        "owner_source": (_uspto_url(evidence.get("owner_source")) if provider == "uspto"
                         else _url(evidence.get("owner_source"), "owner_source")),
        "firm_source": _url(evidence.get("firm_source"), "firm_source") if firm else "",
        "contact_sources": {email: _url(sources.get(email), "contact source") for email in emails},
    }


def _validate_found_url(url, public_id, application, owner, evidence):
    provider = evidence["owner_provider"]
    if provider == "uspto":
        return verify_uspto_url(url, public_id, application)
    from reachout_discovery import mirror_details
    from reachout_worker import Rejected, _page

    url = _url(url, "found_url")
    if url != evidence["owner_source"]:
        raise ValueError("found_url must be the patent page used as ownership evidence")
    grant_digits = normalize_patent_id(public_id)
    if not re.fullmatch(r"\d{6,8}", grant_digits) or not re.fullmatch(r"\d{8}", application):
        raise ValueError("Fallback ownership requires matching US grant and application numbers")
    try:
        details = mirror_details(provider, url, grant_digits, application, _page)
    except Rejected as exc:
        raise ValueError("Could not verify the patent source page") from exc
    if organization_key(details["owner"]) != organization_key(owner):
        raise ValueError("parent_company does not match the current assignee on the patent page")
    return details["url"]


def _create_indexes(coll):
    coll.create_index("public_patent_key", unique=True)
    coll.create_index([("status", 1), ("created_at", -1)])
    coll.create_index([("proposal_status", 1), ("proposal_job.queued_at", 1)])


def create_entry(opportunity_id, patent_id, client_account_id, parent_company, managing_firm,
                 found_url, email_addresses, public_patent_id, application_number,
                 qualified_products, evidence, *, deadline_at=None):
    entry_id = opportunity_uuid(opportunity_id)
    patent_id = text(patent_id, "patent_id")
    account_id = text(client_account_id, "client_account_id")
    company = text(parent_company, "parent_company")
    if not organization_key(company):
        raise ValueError("parent_company must identify an organization")
    firm = text(managing_firm, "managing_firm", optional=True)
    public_id = text(public_patent_id, "public_patent_id", 40)
    application_number = text(application_number, "application_number", 20)
    canonical = normalize_patent_id(public_id)
    if not canonical:
        raise ValueError("public_patent_id is invalid")
    coll = collection()
    existing = coll.find_one({"_id": entry_id})
    if existing:
        if (existing["patent_id"], existing["client_account_id"], existing["public_patent_key"]) == (
            patent_id, account_id, canonical
        ):
            return existing
        raise ReachoutConflict("This discovery UUID already belongs to a different case")
    if not isinstance(email_addresses, list) or not 1 <= len(email_addresses) <= 30:
        raise ValueError("At least one outreach email is required")
    emails = list(dict.fromkeys(text(email, "email address", 254).lower() for email in email_addresses))
    if any(not re.fullmatch(r"[^@\s<>]+@[^@\s<>]+\.[^@\s<>]+", email) for email in emails):
        raise ValueError("Invalid outreach email address")
    entry = {
        "_id": entry_id, "patent_id": patent_id, "client_account_id": account_id,
        "public_patent_id": public_id, "public_patent_key": canonical,
        "application_number": application_number, "parent_company": company, "managing_firm": firm,
        "email_addresses": emails, "evidence": _contact_evidence(evidence, emails, firm),
        "preliminary_review_link": None, "email_content": None, "status": "found",
        "proposal_status": None, "reached_out_at": None,
    }
    entry["qualified_products"] = qualified_matches(get_case(entry), qualified_products, company)
    entry["found_url"] = _validate_found_url(found_url, public_id, application_number, company, entry["evidence"])
    _create_indexes(coll)
    stamp = now()
    remaining = (deadline_at - stamp).total_seconds() if deadline_at is not None else 10
    if remaining <= 0:
        raise ReachoutConflict("The patent discovery deadline has expired")
    entry["created_at"] = entry["last_updated"] = stamp
    try:
        with timeout(min(10, remaining)):
            coll.insert_one(entry)
    except DuplicateKeyError as exc:
        old = coll.find_one({"_id": entry_id, "patent_id": patent_id,
                             "client_account_id": account_id, "public_patent_key": canonical})
        if old:
            return old
        raise ReachoutConflict("An opportunity already exists for this patent or discovery cycle") from exc
    return entry


def public_entry(entry):
    return {key: value for key, value in entry.items() if key in _PUBLIC_FIELDS}


def list_entries(statuses, page):
    if any(status not in STATUSES for status in statuses):
        raise ValueError("Unknown reachout status")
    if not isinstance(page, int) or not 1 <= page <= 100_000:
        raise ValueError("page must be a positive integer")
    coll = collection()
    query = {"status": {"$in": statuses}} if statuses else {}
    total = coll.count_documents(query)
    items = coll.find(query, {key: 1 for key in _PUBLIC_FIELDS}).sort(
        [("created_at", -1), ("_id", -1)]
    ).skip((page - 1) * PAGE_SIZE).limit(PAGE_SIZE)
    return {"items": list(items), "page": page, "page_size": PAGE_SIZE,
            "total": total, "has_next": page * PAGE_SIZE < total}


def set_sales_status(entry_id, status):
    entry_id = opportunity_uuid(entry_id)
    if status not in _PROTECTED_STATUSES:
        raise ValueError("Sales status must be reached-out or ignored")
    coll = collection()
    stamp = now()
    changes = {"status": status, "last_updated": stamp}
    if status == "reached-out":
        changes["reached_out_at"] = stamp
    result = coll.find_one_and_update(
        {"_id": entry_id, "status": {"$nin": _PROTECTED_STATUSES}, "reached_out_at": None},
        {"$set": changes}, return_document=ReturnDocument.AFTER,
    )
    if result:
        return result
    entry = coll.find_one({"_id": entry_id})
    if not entry:
        raise LookupError("Reachout entry not found")
    if entry["status"] == status:
        return entry
    raise ReachoutConflict("This opportunity has already been resolved")


def queue_proposal(entry_id, notes, actor_id, *, initial=False):
    entry_id = opportunity_uuid(entry_id)
    notes = text(notes, "notes", 4000, optional=initial)
    coll = collection()
    job = {"id": str(uuid.uuid4()), "notes": notes, "actor_id": actor_id, "queued_at": now()}
    # Preserve the sales status after outreach; the independent proposal status
    # still signals to the UI that a rebuild is in flight.
    query = {"_id": entry_id, "status": {"$ne": "ignored"}, "proposal_status": {"$ne": "processing"}}
    entry = coll.find_one_and_update(
        query,
        [{"$set": {"proposal_job": {"$literal": job}, "proposal_status": "processing",
                   "status": {"$cond": [{"$eq": ["$status", "reached-out"]}, "$status", "processing"]},
                   "last_updated": job["queued_at"]}}],
        return_document=ReturnDocument.AFTER,
    )
    if not entry:
        if not coll.find_one({"_id": entry_id}, {"_id": 1}):
            raise LookupError("Reachout entry not found")
        raise ReachoutConflict("This entry is ignored or already has a proposal building")
    return entry


def claim_proposal(lease_seconds=300):
    coll = collection()
    stamp = now()
    # Abandoned processes leave a lease. An old builder cannot publish after it
    # expires, and crash recovery never removes the last valid proposal.
    stale = {"proposal_status": "processing", "proposal_job.lease_until": {"$lte": stamp}}
    coll.update_many(
        stale, [{"$set": {"proposal_status": "crashed", "last_updated": stamp,
                          "status": {"$cond": [{"$eq": ["$status", "processing"]}, "crashed", "$status"]}}}]
    )
    return coll.find_one_and_update(
        {"proposal_status": "processing", "proposal_job.started_at": {"$exists": False}},
        {"$set": {"proposal_job.started_at": stamp,
                  "proposal_job.lease_until": stamp + timedelta(seconds=lease_seconds),
                  "last_updated": stamp}},
        sort=[("proposal_job.queued_at", 1), ("_id", 1)], return_document=ReturnDocument.AFTER,
    )


def complete_proposal(entry_id, run_id, *, changes=None, failed=False):
    """Internal, compare-and-set write; only publish a validated pair for the current job."""
    stamp = now()
    if not failed and (not changes or set(changes) != {
        "preview_html", "email_content", "preliminary_review_link", "preview_token_digest",
        "detail_token_digest", "detail_expires_at",
    }):
        raise ValueError("A complete validated proposal pair is required")
    status = "failed" if failed else "ready"
    entry = collection().find_one_and_update(
        {"_id": opportunity_uuid(entry_id), "proposal_status": "processing", "status": {"$ne": "ignored"},
         "proposal_job.id": run_id, "proposal_job.lease_until": {"$gt": stamp}},
        [{"$set": {
            **{key: {"$literal": value} for key, value in (changes or {}).items() if not failed},
            "proposal_status": status, "last_updated": stamp,
            "status": {"$cond": [{"$eq": ["$status", "processing"]}, "failed" if failed else "found", "$status"]},
        }}],
        return_document=ReturnDocument.AFTER,
    )
    if not entry:
        raise ReachoutConflict("This proposal job is no longer active")
    return entry


def token_digest(token):
    if not isinstance(token, str) or not re.fullmatch(r"[\w-]{32,100}", token, re.ASCII):
        raise LookupError("Review link is unavailable")
    return hashlib.sha256(token.encode()).hexdigest()


def get_review(entry_id, token, *, details=False):
    key = "detail_token_digest" if details else "preview_token_digest"
    query = {"_id": opportunity_uuid(entry_id), key: token_digest(token), "status": {"$ne": "ignored"}}
    if details:
        query["detail_expires_at"] = {"$gt": now()}
    entry = collection().find_one(query)
    if not entry:
        raise LookupError("Review link is unavailable")
    return entry
