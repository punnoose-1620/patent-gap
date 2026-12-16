"""Secondary sources for candidate discovery, not proof of patent ownership."""

from datetime import date
import re
from urllib.parse import urlencode, urlsplit

import requests
from bs4 import BeautifulSoup

from web_scraper.free_patents_online import FreePatentsOnline
from web_scraper.google_patents import GooglePatents


_TIMEOUT = (5, 12)
_GRANT = re.compile(r"US(\d{6,8})(B[12])", re.I)
_APPLICATION = re.compile(r"(?:US[:\s]*)?(\d{2})[ /,-]?(\d{3})[ ,/-]?(\d{3})", re.I)
FPO_HOSTS = {"freepatentsonline.com", "www.freepatentsonline.com"}


def _row(document, application, title, source, url):
    match = _APPLICATION.fullmatch(application.strip())
    if not match or not title:
        return None
    return {
        "applicationNumberText": "".join(match.groups()),
        "applicationMetaData": {"patentNumber": document, "inventionTitle": title},
        "discoveryProvider": source,
        "discoveryUrl": url,
    }


def google_candidates(term, first_year, end_year, guard):
    source = GooglePatents()
    try:
        query = urlencode({
            "q": term, "country": "US", "status": "GRANT", "num": 25,
            "after": f"filing:{first_year}0101", "before": f"filing:{end_year}0101",
        }, safe=":")
        response = source.session.get(f"{source.base_url}/xhr/query", params={"url": query}, timeout=_TIMEOUT)
        response.raise_for_status()
        groups = response.json()["results"]["cluster"]
        rows, seen = [], set()
        for group in groups:
            for hit in group.get("result") or []:
                guard()
                patent = hit.get("patent") or {}
                document = str(patent.get("publication_number") or "").upper()
                if not _GRANT.fullmatch(document) or document in seen:
                    continue
                seen.add(document)
                canonical = f"{source.base_url}/patent/{document}/en"
                try:
                    detail = source.session.get(canonical, timeout=_TIMEOUT)
                    detail.raise_for_status()
                except requests.RequestException:
                    continue
                if urlsplit(detail.url).hostname != "patents.google.com" or document not in urlsplit(detail.url).path.split("/"):
                    continue
                soup = BeautifulSoup(detail.text, "html.parser")
                serial = soup.select_one('meta[name="citation_patent_application_number"]')
                title = soup.select_one('meta[name="DC.title"]')
                row = _row(document, serial.get("content", "") if serial else "",
                           title.get("content", "").strip() if title else "", "google-patents", canonical)
                if row:
                    rows.append(row)
                if len(rows) == 8:
                    return rows
        return rows
    finally:
        source.session.close()


def fpo_candidates(term, first_year, end_year, guard):
    source = FreePatentsOnline()

    def bounded_get(url):
        guard()
        response = source.session.get(url, timeout=_TIMEOUT)
        response.raise_for_status()
        return response.text

    source.scraper.get = bounded_get
    try:
        rows, seen = [], set()
        for result in source.initial_search_results([term])[:25]:
            document = str(result.get("patent_id") or "").strip().upper()
            if re.fullmatch(r"\d{6,8}", document):
                document = f"US{document}"
            if not re.fullmatch(r"US\d{6,8}(?:B[12])?", document) or document in seen:
                continue
            seen.add(document)
            url = result.get("case_data") or ""
            parts = urlsplit(url)
            if parts.scheme != "https" or parts.hostname not in FPO_HOSTS:
                continue
            try:
                soup = BeautifulSoup(bounded_get(url), "html.parser")
            except requests.RequestException:
                continue
            detail = soup.select_one(".document-details-wrapper")
            if not detail:
                continue
            text = detail.get_text(" ", strip=True)
            filing = re.search(r"\bFiling Date:\s*\d{1,2}/\d{1,2}/(\d{4})\b", text, re.I)
            serial = re.search(r"\bApplication Number:\s*((?:US[:\s]*)?\d{2}[ /,-]?\d{3}[ ,/-]?\d{3})\b", text, re.I)
            if not (filing and serial and first_year <= int(filing[1]) < end_year):
                continue
            if row := _row(document, serial[1], result.get("title"), "free-patents-online", url):
                rows.append(row)
            if len(rows) == 8:
                break
        return rows
    finally:
        source.session.close()


def mirror_details(provider, url, grant_digits, application, load_page):
    """Verify that a known public patent page actually identifies this grant and owner."""
    hosts = {"patents.google.com"} if provider == "google-patents" else FPO_HOSTS
    final_url, soup = load_page(url, allow=lambda host: host in hosts)
    if provider == "google-patents":
        if not re.fullmatch(rf"/patent/US{re.escape(grant_digits)}B[12](?:/en)?/?", urlsplit(final_url).path):
            raise ValueError("Google Patents page is for a different grant")
        serial_tag = soup.select_one('meta[name="citation_patent_application_number"]')
        serial = serial_tag.get("content", "") if serial_tag else ""
        status = soup.select_one('[itemprop="legalStatus"]')
        filing = soup.select_one('meta[name="DC.date"][scheme="dateSubmitted"]')
        filing = filing.get("content", "") if filing else ""
        owners = [n.get_text(" ", strip=True) for n in soup.select('dd[itemprop="assigneeCurrent"]')]
        claims = [n.get_text(" ", strip=True)[:2400] for n in soup.select("div.claim")[:16]]
        status = status.get_text(" ", strip=True) if status else ""
    elif provider == "free-patents-online":
        if not re.fullmatch(rf"/(?:US)?{re.escape(grant_digits)}(?:B[12])?\.html", urlsplit(final_url).path, re.I):
            raise ValueError("FreePatentsOnline page is for a different grant")
        detail = soup.select_one(".document-details-wrapper")
        if not detail:
            raise ValueError("FreePatentsOnline detail section unavailable")
        lines = detail.get_text("\n", strip=True)
        serial_match = re.search(r"\bApplication Number:\s*((?:US[:\s]*)?\d{2}[ /,-]?\d{3}[ ,/-]?\d{3})\b", lines, re.I)
        serial = serial_match[1] if serial_match else ""
        owner_match = re.search(r"(?im)^(?:Current (?:Assignee|Owner)):\s*([^\n]+)", lines)
        owners = [owner_match[1].strip()] if owner_match else []
        status_match = re.search(r"(?im)^(?:Legal|Patent) Status:\s*([^\n]+)", lines)
        status = status_match[1].strip() if status_match else ""
        filing_match = re.search(r"\bFiling Date:\s*(\d{1,2})/(\d{1,2})/(\d{4})\b", lines, re.I)
        filing = (f"{filing_match[3]}-{int(filing_match[1]):02d}-{int(filing_match[2]):02d}"
                  if filing_match else "")
        claims_area = detail.select_one('[itemprop="claims"], .claims')
        claims = [claims_area.get_text(" ", strip=True)[:2400]] if claims_area else []
    else:
        raise ValueError("Unknown patent evidence provider")
    key = _APPLICATION.fullmatch(serial.strip())
    if not key or "".join(key.groups()) != application:
        raise ValueError("Patent page application number does not match the candidate")
    if status.casefold() not in {"active", "in force"} or not filing:
        raise ValueError("Patent page does not show an active grant")
    age = (date.today() - date.fromisoformat(filing)).days
    if not 0 <= age < 20 * 365:
        raise ValueError("Patent filing date is outside the eligibility window")
    names = {name for name in owners if name}
    if len(names) != 1:
        raise ValueError("Patent page does not identify a single current assignee")
    return {"owner": names.pop(), "url": final_url, "claims": claims, "provider": provider}
