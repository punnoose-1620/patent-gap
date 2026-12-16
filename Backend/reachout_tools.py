"""Trusted local MCP tools and reusable entry points for the reachout worker."""

import functools
import inspect
import os
import re
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

from database import connect_to_database
from env_controller import getCaseDatabaseName, getUserDatabaseName, getEnvKey
from structures import reachout
from structures.audit import add_reachout_audit


def _audited(tool):
    signature = inspect.signature(tool)

    @functools.wraps(tool)
    def call(*args, **kwargs):
        bound = signature.bind(*args, **kwargs).arguments
        outcome, details = "failed", {}
        user_id, case_id = bound.get("client_account_id"), bound.get("patent_id")
        try:
            result = tool(*args, **kwargs)
            outcome = "failed" if bound.get("failed") else "completed"
            if isinstance(result, list):
                details["result_count"] = len(result)
            elif isinstance(result, dict):
                if tool.__name__ == "searchUSPTO":
                    details["result_count"] = len(result.get("patentFileWrapperDataBag") or [])
                    details["blacklisted_count"] = (result.get("reachout_filter") or {}).get("removed_count", 0)
                elif "client_account_id" in result:
                    user_id, case_id = result.get("client_account_id"), result.get("patent_id")
            return result
        except Exception as exc:
            details["error_type"] = type(exc).__name__
            raise
        finally:
            add_reachout_audit(tool.__name__, opportunity_id=bound.get("opportunity_id"),
                               run_id=bound.get("run_id"), user_id=user_id, case_id=case_id,
                               outcome=outcome, source="mcp", details=details)

    return call


@_audited
def searchUSPTO(query: str, opportunity_id: str | None = None, run_id: str | None = None,
                limit: int = 25, offset: int = 0, discovery_scope: str | None = None) -> dict:
    """Search USPTO and remove previously excluded patents in the configured scope."""
    from sources.USPTO import USPTOPatentAPI

    query = reachout.text(query, "query", 2000)
    if not 1 <= limit <= 100 or not 0 <= offset <= 10_000:
        raise ValueError("Invalid USPTO search pagination")
    if discovery_scope is None:
        from reachout_worker import Settings

        discovery_scope = Settings.load(Path(__file__).parent / "instance").domain
    discovery_scope = reachout.text(discovery_scope, "discovery_scope", 2000)
    client = USPTOPatentAPI(api_key=getEnvKey("uspto"))
    try:
        result = client.search_patents(query, limit=limit, offset=offset)
    finally:
        client.session.close()
    return _filter_discovery_results(result, discovery_scope)


def _filter_discovery_results(result, scope):
    rows = result.get("patentFileWrapperDataBag") or []
    prefix = f"candidate:{getCaseDatabaseName()}:"

    def row_key(row):
        app_number = row.get("applicationNumberText") if isinstance(row, dict) else None
        return prefix + reachout.normalize_patent_id(app_number) if app_number else None

    keys = list({key for row in rows if (key := row_key(row))})
    blocked = set()
    if keys:
        blocked = {item["_id"] for item in connect_to_database()["reachout_worker_state"].find(
            {"_id": {"$in": keys}, "rejected_domains": scope}, {"_id": 1}
        )}
    filtered = [row for row in rows if row_key(row) not in blocked]
    removed = len(rows) - len(filtered)
    return {**result, "patentFileWrapperDataBag": filtered, "reachout_filter": {
        "removed_count": removed, "remaining_count": len(filtered),
        "note": (f"Removed {removed} previously excluded patent(s) for this discovery scope. "
                 "Remaining candidates have not been excluded; evaluate their eligibility before import."),
    }}


@_audited
def reachedOutCompanies(opportunity_id: str | None = None, run_id: str | None = None) -> dict:
    """List organizations in actual prior outreach. Suppress future leads by owner only."""
    coll = reachout.collection()
    query = {"reached_out_at": {"$type": "date"}}
    return {
        "parent_companies": sorted(x for x in coll.distinct("parent_company", query) if x),
        "managing_firms": sorted(x for x in coll.distinct("managing_firm", query) if x),
    }


def case_patent_ids(case):
    values = [case.get(key) for key in ("patent_id", "patentId", "patent_number", "patentNumber",
                                       "publication_number", "application_number", "applicationNumber")]
    other_ids = case.get("other_ids")
    if isinstance(other_ids, dict):
        pairs = other_ids.items()
    elif isinstance(other_ids, list):
        pairs = [(row.get("title"), row.get("value")) for row in other_ids if isinstance(row, dict)]
    else:
        pairs = ()
    for label, numbers in pairs:
        if isinstance(label, str) and label.casefold().replace("_", " ") in {
            "patent number", "application number", "publication number",
            "official patent number", "official application number",
        }:
            values.extend(numbers if isinstance(numbers, list) else [numbers])
    # Legacy imported cases encode their source identifier at the end of _id.
    case_id = str(case.get("_id") or "")
    if case_id.startswith(("uspto_", "google_patents_", "googlepatents_", "fpo_", "freepatentsonline_")):
        values.append(case_id.rsplit("_", 1)[-1])
    return {key for value in values if (key := reachout.normalize_patent_id(value))}


@_audited
def addedPatents(patent_ids: list[str] | None = None, opportunity_id: str | None = None,
                 run_id: str | None = None) -> list[str]:
    """Return unique primary-case patent identifiers; optionally intersect with candidates."""
    if patent_ids == []:
        return []
    wanted = {reachout.normalize_patent_id(value) for value in patent_ids or ()}
    projection = {key: 1 for key in ("patent_id", "patentId", "patent_number", "patentNumber",
                                    "publication_number", "application_number", "applicationNumber", "other_ids")}
    hits = set()
    for case in connect_to_database()[getCaseDatabaseName()].find({}, projection):
        keys = case_patent_ids(case)
        hits.update(keys & wanted if wanted else keys)
        if wanted and hits == wanted:
            break
    return sorted(hits)


@_audited
def listAllUsers(names: list[str], opportunity_id: str | None = None,
                 run_id: str | None = None) -> list[dict]:
    """Find candidate accounts by organization/name variant; returns no credentials."""
    if not 1 <= len(names) <= 25:
        raise ValueError("Provide 1 to 25 organization name variants")
    variants = [re.escape(reachout.text(name, "organization", 120)) for name in names]
    query = {"$or": [{field: {"$regex": "|".join(variants), "$options": "i"}}
                     for field in ("full_name", "organization", "company", "user_name", "username")]}
    fields = {key: 1 for key in ("full_name", "organization", "company", "user_name",
                                "username", "reachout_org_key")}
    return [
        {"user_id": str(row["_id"]),
         "full_name": row.get("full_name") or row.get("user_name") or row.get("username"),
         "organization": row.get("organization") or row.get("company"),
         "reachout_org_key": row.get("reachout_org_key")}
        for row in connect_to_database()[getUserDatabaseName()].find(query, fields).limit(100)
    ]


@_audited
def addReachoutEntry(opportunity_id: str, patent_id: str, client_account_id: str,
                     parent_company: str, managing_firm: str, found_url: str,
                     email_addresses: list[str], public_patent_id: str, application_number: str,
                     qualified_products: list[dict], evidence: dict, run_id: str | None = None,
                     candidate_deadline_at: str | None = None) -> dict:
    """Create a verified, qualified opportunity, initially awaiting sales review."""
    deadline = datetime.fromisoformat(candidate_deadline_at) if candidate_deadline_at else None
    if deadline and not deadline.tzinfo:
        deadline = deadline.replace(tzinfo=timezone.utc)
    return reachout.public_entry(reachout.create_entry(
        opportunity_id, patent_id, client_account_id, parent_company, managing_firm,
        found_url, email_addresses, public_patent_id, application_number, qualified_products, evidence,
        deadline_at=deadline,
    ))


def preview_base_url():
    base = os.getenv("REACHOUT_PREVIEW_BASE_URL", "").strip().rstrip("/")
    if not base:
        base = f"http://localhost:{int(os.getenv('PORT', '5000'))}"
    parts = urlsplit(base)
    if (parts.scheme not in ("http", "https") or not parts.hostname or parts.username
        or parts.password or parts.query or parts.fragment):
        raise ValueError("REACHOUT_PREVIEW_BASE_URL must be an HTTP(S) base URL")
    return base


@_audited
def updateReachoutEntry(opportunity_id: str, run_id: str, failed: bool = False) -> dict:
    """Build and publish a validated proposal for the current sales-requested job."""
    entry_id = reachout.opportunity_uuid(opportunity_id)
    entry = reachout.collection().find_one({
        "_id": entry_id, "status": {"$ne": "ignored"}, "proposal_status": "processing",
        "proposal_job.id": run_id, "proposal_job.lease_until": {"$gt": reachout.now()},
    })
    if not entry:
        raise reachout.ReachoutConflict("No active proposal job matches that run")
    if failed:
        return reachout.public_entry(reachout.complete_proposal(entry_id, run_id, failed=True))
    from reachout_proposals import build_proposal, validate_proposal

    preview_secret, details_secret = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    if entry.get("preliminary_review_link"):
        previous = urlsplit(entry["preliminary_review_link"]).path.rsplit("/", 1)[-1]
        if reachout.token_digest(previous) == entry.get("preview_token_digest"):
            preview_secret = previous
    base = preview_base_url()
    preview_url = f"{base}/reachout/review/{entry_id}/{preview_secret}"
    details_url = f"{base}/reachout/details/{entry_id}/{details_secret}"
    case = reachout.get_case(entry)
    proposal = build_proposal(entry, case, entry["proposal_job"]["notes"], preview_url, details_url)
    validate_proposal(proposal["preview_html"], proposal["email_content"], preview_url,
                      details_url=details_url, entry=entry, case=case)
    return reachout.public_entry(reachout.complete_proposal(entry_id, run_id, changes={
        "preview_html": proposal["preview_html"], "email_content": proposal["email_content"],
        "preliminary_review_link": preview_url,
        "preview_token_digest": reachout.token_digest(preview_secret),
        "detail_token_digest": reachout.token_digest(details_secret),
        "detail_expires_at": reachout.now() + timedelta(days=7),
    }))


TOOLS = (searchUSPTO, reachedOutCompanies, addedPatents, listAllUsers, addReachoutEntry, updateReachoutEntry)
