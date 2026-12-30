"""Persisted admin patent-report sessions for paged downloads."""

from __future__ import annotations

import json
import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

SESSION_TTL = timedelta(days=30)
_SESSION_ID = re.compile(
    r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
)


class AdminReportSessionError(LookupError):
    """The follow-up session is missing, expired, or unreadable."""


def session_directory() -> Path:
    configured = os.environ.get('ADMIN_REPORT_SESSION_DIR', '').strip()
    if configured:
        return Path(configured)
    return Path(__file__).resolve().parent.parent / 'admin_report_sessions'


def _session_path(session_id: str) -> Path:
    if not _SESSION_ID.fullmatch(session_id or ''):
        raise AdminReportSessionError('Report session not found')
    return session_directory() / f'{session_id}.json'


def create_admin_report_session(
    patent_groups: List[Dict[str, Any]],
    page_limit: int,
) -> Dict[str, Any]:
    """Save the ranked patent groups and return the new session record."""
    now = datetime.now(timezone.utc)
    session = {
        'session_id': str(uuid.uuid4()),
        'created_at': now.isoformat(),
        'expires_at': (now + SESSION_TTL).isoformat(),
        'page_limit': int(page_limit),
        'patent_groups': patent_groups,
    }
    directory = session_directory()
    directory.mkdir(parents=True, exist_ok=True)
    path = _session_path(session['session_id'])
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(session, indent=2), encoding='utf-8')
    temporary.replace(path)
    return session


def load_admin_report_session(session_id: str) -> Dict[str, Any]:
    path = _session_path(session_id)
    if not path.is_file():
        raise AdminReportSessionError('Report session not found')
    try:
        session = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError) as exc:
        raise AdminReportSessionError('Report session not found') from exc
    expires_at = session.get('expires_at')
    try:
        expiry = datetime.fromisoformat(str(expires_at))
    except ValueError as exc:
        raise AdminReportSessionError('Report session not found') from exc
    if expiry.tzinfo is None:
        expiry = expiry.replace(tzinfo=timezone.utc)
    if expiry <= datetime.now(timezone.utc):
        raise AdminReportSessionError('Report session expired')
    groups = session.get('patent_groups')
    if not isinstance(groups, list) or not groups:
        raise AdminReportSessionError('Report session not found')
    return session


def session_case_ids(session: Dict[str, Any]) -> List[str]:
    case_ids: List[str] = []
    for group in session.get('patent_groups') or []:
        for case_id in group.get('case_ids') or []:
            if case_id and case_id not in case_ids:
                case_ids.append(str(case_id))
    return case_ids


def slice_admin_report_session(
    session: Dict[str, Any],
    *,
    page_number: Optional[int] = None,
    start_point: Optional[int] = None,
    count: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Return the patent slice for one download.

    ``start_point`` is the 1-based index of the first patent in the saved order.
    A request may ask for every saved patent. It cannot add patents outside
    the session.
    """
    groups = list(session.get('patent_groups') or [])
    total = len(groups)
    page_limit = int(session.get('page_limit') or 0)
    if page_limit < 1:
        raise ValueError('Report session page limit is invalid')

    if start_point is None and count is None and page_number is None:
        page_number = 1
    if page_number is not None and page_number < 1:
        raise ValueError('page_number must be a positive integer')
    if start_point is not None and start_point < 1:
        raise ValueError('start_point must be a positive integer')
    if count is not None and count < 1:
        raise ValueError('count must be a positive integer')

    if start_point is None:
        page = page_number or 1
        start_point = (page - 1) * page_limit + 1
    if count is None:
        count = page_limit
    if start_point > total:
        raise AdminReportSessionError('No patents on this page')

    end_point = min(total, start_point + count - 1)
    selected = groups[start_point - 1:end_point]
    next_start = end_point + 1 if end_point < total else None
    next_count = None
    next_page = None
    if next_start is not None:
        next_count = min(page_limit, total - next_start + 1)
        next_page = ((next_start - 1) // page_limit) + 1
    return {
        'groups': selected,
        'start_point': start_point,
        'end_point': end_point,
        'count': len(selected),
        'total': total,
        'page_limit': page_limit,
        'next_start': next_start,
        'next_count': next_count,
        'next_page': next_page,
    }
