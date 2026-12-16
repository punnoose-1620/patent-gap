"""Sales API, local review pages, and the persisted proposal queue consumer."""

import atexit
import hmac
import os
import re
import threading

from flask import Blueprint, Response, current_app, jsonify, render_template_string, request, session
from requests import RequestException

from database import connect_to_database
from env_controller import getUserDatabaseName
from structures import reachout
from structures.audit import add_reachout_audit

bp = Blueprint("reachout", __name__)
_proposal_lock = threading.Lock()
_proposal_thread = None
_stop = threading.Event()
_wake = threading.Event()
atexit.register(_stop.set)
atexit.register(_wake.set)


def _sales_user():
    user_id = session.get("user_id")
    # The legacy X-User-ID header is not authentication. The app's development
    # default secret also cannot authenticate a sales session.
    secret = current_app.secret_key
    if not isinstance(user_id, str) or not secret or secret == "your-secret-key-here":
        return None
    staff = connect_to_database()[getUserDatabaseName()].find_one({"_id": user_id}, {"role": 1})
    if not staff:
        return None
    explicitly_allowed = os.getenv("REACHOUT_SALES_USER_IDS", "").split(",")
    if str(staff.get("role", "")).casefold() in {"sales", "admin"} or user_id in (
        item.strip() for item in explicitly_allowed if item.strip()
    ):
        return user_id
    return None


def _worker_token():
    secret = os.getenv("REACHOUT_WORKER_TOKEN", "")
    scheme, _, supplied = request.headers.get("Authorization", "").partition(" ")
    return bool(scheme.lower() == "bearer" and secret and supplied
                and hmac.compare_digest(secret.encode(), supplied.encode()))


def _run_id():
    value = request.headers.get("X-Reachout-Run-ID", "")
    return value if re.fullmatch(r"[a-zA-Z0-9._:-]{1,120}", value) else None


def _errors(exc):
    if isinstance(exc, reachout.ReachoutConflict):
        return jsonify(error=str(exc)), 409
    if isinstance(exc, LookupError):
        return jsonify(error=str(exc)), 404
    if isinstance(exc, ValueError):
        return jsonify(error=str(exc)), 400
    if isinstance(exc, RequestException):
        return jsonify(error="Could not verify the remote source"), 502
    current_app.logger.error("Reachout request failed: %s", type(exc).__name__)
    return jsonify(error="Reachout service unavailable"), 503


def _body(allowed):
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or set(data).difference(allowed):
        raise ValueError(f"Expected a JSON object with fields: {', '.join(allowed)}")
    return data


def audit_worker_request(response):
    if _worker_token():
        # Record the operation instead of the full URL (review links contain
        # bearer secrets). Supplementary origin labels never authorize access.
        params = request.view_args or {}
        opportunity_id = None
        try:
            if params.get("entry_id"):
                opportunity_id = reachout.opportunity_uuid(params["entry_id"])
        except ValueError:
            pass
        add_reachout_audit(request.endpoint or "reachout_api", run_id=_run_id(),
                          opportunity_id=opportunity_id,
                          outcome="completed" if response.status_code < 400 else "failed",
                          source="api", details={"status_code": response.status_code, "method": request.method})
    return response


@bp.post("/reachout")
def list_reachout():
    try:
        if not _sales_user():
            return jsonify(error="Sales authentication required"), 403
        # Form encoding turns '+' into spaces. Also allow comma or repeated
        # status parameters while validating every provided value.
        filters = [item for value in request.args.getlist("status") for item in re.split(r"[\s+,]+", value.strip()) if item]
        page = int(request.args.get("page", 1))
        return jsonify(reachout.list_entries(filters, page))
    except Exception as exc:
        return _errors(exc)


@bp.patch("/reachout/<entry_id>/status")
def change_reachout_status(entry_id):
    actor = None
    try:
        actor = _sales_user()
        if not actor:
            return jsonify(error="Sales authentication required"), 403
        entry = reachout.set_sales_status(entry_id, _body(("status",)).get("status"))
        add_reachout_audit("reachout_sales_status", source="api", opportunity_id=entry["_id"],
                           user_id=actor, case_id=entry["patent_id"], details={"status": entry["status"]})
        return jsonify(reachout.public_entry(entry))
    except Exception as exc:
        if actor:
            add_reachout_audit("reachout_sales_status", source="api", user_id=actor,
                               outcome="failed", details={"error_type": type(exc).__name__})
        return _errors(exc)


def _enqueue(initial):
    actor = None
    try:
        actor = _sales_user()
        if not actor:
            return jsonify(error="Sales authentication required"), 403
        data = _body(("id", "notes"))
        entry = reachout.queue_proposal(data.get("id"), data.get("notes"), actor, initial=initial)
        run_id = entry["proposal_job"]["id"]
        add_reachout_audit("queue_proposal", source="api", opportunity_id=entry["_id"],
                           run_id=run_id, user_id=actor, case_id=entry["patent_id"])
        _wake.set()
        return jsonify(entry_id=entry["_id"], run_id=run_id, proposal_status=entry["proposal_status"]), 202
    except Exception as exc:
        if actor:
            add_reachout_audit("queue_proposal", source="api", user_id=actor,
                               outcome="failed", details={"error_type": type(exc).__name__})
        return _errors(exc)


@bp.post("/reachout/build-proposal")
def build_reachout_proposal():
    return _enqueue(initial=True)


@bp.post("/reachout/rebuild-proposal")
def rebuild_reachout_proposal():
    return _enqueue(initial=False)


@bp.get("/reachout/worker-status")
def read_worker_status():
    try:
        if not _worker_token() and not _sales_user():
            return jsonify(error="Sales authentication required"), 403
        from reachout_worker import worker_status

        snapshot = worker_status()
        return jsonify({**snapshot, "status": snapshot.get("phase")}), 200, {"Cache-Control": "no-store"}
    except Exception as exc:
        return _errors(exc)


def _review_response(html):
    return Response(html, mimetype="text/html", headers={
        "Cache-Control": "private, no-store",
        "Referrer-Policy": "no-referrer",
        "X-Content-Type-Options": "nosniff",
        "X-Robots-Tag": "noindex, nofollow",
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
    })


@bp.get("/reachout/review/<entry_id>/<token>")
def review_proposal(entry_id, token):
    try:
        entry = reachout.get_review(entry_id, token)
        return _review_response(entry["preview_html"])
    except (ValueError, LookupError):
        return _review_response("Review link is unavailable."), 404


_DETAILS = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{{ title }} · Patent Gap AI</title><style>
body{background:#fafaf7;color:#23372b;font:16px/1.6 system-ui,sans-serif;margin:0;padding:24px}
main{max-width:1000px;margin:auto} h1,h2,h3{font-family:Georgia,serif;line-height:1.25}
section,details{padding:1rem;margin:1rem 0;border:1px solid #dcd9cf;border-radius:10px;background:#f5f2ec}
summary{cursor:pointer} article{border-top:1px solid #dcd9cf;padding:.75rem 0}
.score{padding:.15em .5em;background:#dceadd;border-radius:8px} a{color:#246448} p{overflow-wrap:anywhere}
</style></head><body><main>
<p>Patent Gap AI · Read-only case review</p><h1>{{ title }}</h1>
<p>{{ entry.public_patent_id }} · {{ entry.parent_company }}</p>
<p>Similarity scores indicate potential overlap, not a finding of infringement.</p>
{% if overview %}<details><summary>Context &amp; Description</summary><p>{{ overview }}</p></details>{% endif %}
<section><h2>Patent claims</h2><ol>{% for claim in claims %}<li>{{ claim }}</li>{% endfor %}</ol></section>
<section><h2>Potential product matches and claim evidence</h2>
{% for product in products %}
<article><h3>{{ product.name }} <span class="score">{{ product.score }}%</span></h3>
{% if product.url %}<p><a href="{{ product.url }}" rel="noreferrer noopener" target="_blank">Product source</a></p>{% endif %}
{% if product.rows %}<ul>{% for row in product.rows %}<li>
{% if row.ref %}<p><strong>Patent claim:</strong> {{ row.ref }}</p>{% endif %}
{% if row.claim %}<p><strong>Product evidence:</strong> {{ row.claim }}</p>{% endif %}
{% if row.score is not none %}<p>Claim similarity: {{ row.score }}</p>{% endif %}
</li>{% endfor %}</ul>{% endif %}</article>{% endfor %}
</section></main></body></html>"""


def _details_page(entry, case):
    raw_claims = case.get("claims") or []
    values = raw_claims.values() if isinstance(raw_claims, dict) else raw_claims
    claims = [(value.get("documented_claim") or value.get("market_language_claim") or "")
              if isinstance(value, dict) else value for value in values]
    products = []
    for hit in case.get("infringements") or ():
        if not isinstance(hit, dict) or not hit.get("product_id"):
            continue
        try:
            url = reachout._url(hit.get("product_url"), "product URL")
        except ValueError:
            url = None
        rows = []
        for row in hit.get("similar_claims") or ():
            if not isinstance(row, dict):
                continue
            ref = row.get("ref_claim")
            index = row.get("ref_claim_index")
            if not ref:
                try:
                    value = raw_claims.get(str(index)) if isinstance(raw_claims, dict) else raw_claims[int(index)]
                    if isinstance(value, dict):
                        field = "market_language_claim" if row.get("ref_claim_flag") in ("market", "market_language") else "documented_claim"
                        ref = value.get(field)
                    else:
                        ref = value
                except (TypeError, ValueError, IndexError):
                    pass
            rows.append({"ref": ref, "claim": row.get("claim") or row.get("infringing_claim"),
                         "score": row.get("calculated_similarity_score", row.get("similarity_score"))})
        products.append({"name": hit.get("product_name") or hit["product_id"], "url": url,
                         "score": reachout.overlap_score(hit), "rows": rows})
    products.sort(key=lambda product: product["score"], reverse=True)
    return render_template_string(_DETAILS, entry=entry, title=case.get("title") or entry["public_patent_id"],
                                  overview=case.get("context") or case.get("description"),
                                  claims=claims, products=products)


@bp.get("/reachout/details/<entry_id>/<token>")
def open_case_review(entry_id, token):
    try:
        entry = reachout.get_review(entry_id, token, details=True)
        return _review_response(_details_page(entry, reachout.get_case(entry)))
    except (ValueError, LookupError):
        return _review_response("Case review link is unavailable or expired."), 404


def process_next_proposal():
    """Claim the next persisted job; safe with more than one queue consumer."""
    from reachout_tools import updateReachoutEntry

    entry = reachout.claim_proposal()
    if not entry:
        return False
    try:
        updateReachoutEntry(entry["_id"], entry["proposal_job"]["id"])
    except Exception as exc:
        try:
            updateReachoutEntry(entry["_id"], entry["proposal_job"]["id"], failed=True)
        except reachout.ReachoutConflict:
            # A late result must not overwrite an ignored or expired job.
            pass
        current_app.logger.warning("Reachout proposal failed: %s", type(exc).__name__)
    return True


def _consume_proposals(app):
    with app.app_context():
        while not _stop.is_set():
            try:
                if process_next_proposal():
                    continue
            except Exception as exc:
                app.logger.warning("Reachout queue unavailable: %s", type(exc).__name__)
            _wake.wait(3)
            _wake.clear()


def start_proposal_runner(app):
    global _proposal_thread
    with _proposal_lock:
        if _proposal_thread is None or not _proposal_thread.is_alive():
            _proposal_thread = threading.Thread(target=_consume_proposals, args=(app,),
                                                name="reachout-proposals", daemon=True)
            _proposal_thread.start()
