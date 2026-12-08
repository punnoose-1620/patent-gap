import time
import json
import sys
import threading
import requests
from urllib.parse import urlparse
from tqdm import tqdm
from bs4 import BeautifulSoup
from datetime import datetime
from file_controller import readFromXmlUrl, readFromPdfUrl
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity

from ai_workflow.orchestration import get_ai_client as _get_ai_client

def Gemini():
    """Factory compatible with legacy Gemini() call sites."""
    return _get_ai_client()
import models.infringements as infringement_model
import models.cases as case_model
from infringement_score_filters import (
    filter_infringement_entry,
    filter_similar_claims,
)
from models.live_search_results import (
    ProductRetailSearchParams,
    ProductTargetSources,
    blocked_product_url_reason,
    is_dummy_product_value,
    is_product_listing_url,
    is_valid_product_url,
)
from live_search.googleSearch import (
    is_google_custom_search_configured, 
    productGoogleSearch
    )
from live_search.apifySearch import (
    Apify,
    is_apify_configured,
    is_apify_enabled_for_case,
    search_limitations_excluding_apify_hosts,
)
from live_search.searchUrlBuilder import (
    SearchUrlBuilderByKeywords,
    chunk_keywords_for_search,
    KEYWORD_SEARCH_MAX_URLS,
)
from live_search.caseDataUrlFromSearchResults import CaseDataUrlFromSearchResults

from web_scraper.free_patents_online import FreePatentsOnline
from web_scraper.google_patents import GooglePatents
from web_search import check_html_for_runtime_errors

TITLE_SIMILARITY_THRESHOLD = 0.85
PRODUCT_TITLE_SIMILARITY_THRESHOLD = 0.10
PRODUCT_REFERENCE_KEYWORD_LIMIT = 10
PRODUCT_CLAIMS_FOR_RELEVANCE_LIMIT = 12
PRODUCT_CLAIM_CHARS_FOR_RELEVANCE = 250
DEFAULT_LLM_DELAY = 3       # Delay between processing 2 consecutive LLM calls (in seconds)
SEARCH_TIMEOUT = 10
MAX_SEARCH_ATTEMPTS = 5
# Gemini search calls per outer discovery round (1st batch + bulk replacements).
INNER_GEMINI_BULK_RETRIES = 5
DEFAULT_PRODUCT_SEARCH_MAX_RESULTS = 30
MIN_PRODUCT_SEARCH_MAX_RESULTS = 3
MAX_PRODUCT_SEARCH_MAX_RESULTS = 100
SESSION_HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36',
    'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8',
    'Accept-Language': 'en-US,en;q=0.9',
    'Accept-Encoding': 'gzip, deflate, br',
    'Connection': 'keep-alive',
    'Upgrade-Insecure-Requests': '1',
    'Sec-Fetch-Dest': 'document',
    'Sec-Fetch-Mode': 'navigate',
    'Sec-Fetch-Site': 'none',
    'Sec-Fetch-User': '?1'
}

def _tqdm(iterable, **kwargs):
    """Avoid tqdm OSError [Errno 22] in Flask background threads on Windows."""
    disable = kwargs.pop('disable', None)
    if disable is None:
        disable = not sys.stdout.isatty() or threading.current_thread() is not threading.main_thread()
    return tqdm(iterable, disable=disable, **kwargs)

SOURCES = [
    {
        'title': 'Free Patents Online',
        'search_url': 'https://www.freepatentsonline.com/result.html',
        'url_builder_selector': 'free-patents-online',
        'parameters': ['keywords'],
        'scope': ['United States'],
        'search_tags': {
            'case_data': 'a',
            'match_score': 'td-3',
            'patent_id': 'td-1',
            'title': 'td-2'
        },
        'search_ids' : {},
        'search_classes_to_drop': [],
        'details_tag': {},
        'details_ids': {},
        'details_class_to_isolate': ['fixed-width document-details-wrapper'],
        'details_id_to_isolate': [],
        'use_gemini_for_details': True
    },
    {
        'title': 'Google Patents',
        'search_url': 'https://patents.google.com',
        'url_builder_selector': 'google-patents',
        'parameters': ['keywords'],
        'scope': ['United States', 'Europe'],
        'search_tags' : {},
        'search_ids' : {
            'case_data': 'link'
        },
        'search_classes_to_drop': ['header', 'pageFooter'],
        'details_tag': {},
        'details_ids': {
            'claims': 'text'
        },
        'details_class_to_isolate': [],
        'details_id_to_isolate': ['wrapper'],
        'use_gemini_for_details': True
    }
]

def calculate_cosine_similarity(text1: str, text2: str) -> float:
    """Calculate cosine similarity between two text strings."""
    vectorizer = TfidfVectorizer()
    vectors = vectorizer.fit_transform([text1, text2])
    return cosine_similarity(vectors[0], vectors[1])[0][0]


def calculate_product_relevance_similarity(text1: str, text2: str) -> float:
    """Char n-gram cosine for short patent title/keyword vs product name matching."""
    vectorizer = TfidfVectorizer(analyzer="char_wb", ngram_range=(3, 5))
    vectors = vectorizer.fit_transform([text1, text2])
    return cosine_similarity(vectors[0], vectors[1])[0][0]


def build_patent_reference_text(
    patent_title: str,
    keywords: list[str],
    max_keywords: int = PRODUCT_REFERENCE_KEYWORD_LIMIT,
) -> str:
    parts = []
    if isinstance(patent_title, str) and patent_title.strip():
        parts.append(patent_title.strip())
    for keyword in (keywords or [])[:max_keywords]:
        if isinstance(keyword, str) and keyword.strip():
            parts.append(keyword.strip())
    return " ".join(parts)


def build_product_reference_text(
    product_name: str,
    product_claims: list[str] | None = None,
    max_claims: int = PRODUCT_CLAIMS_FOR_RELEVANCE_LIMIT,
    max_chars_per_claim: int = PRODUCT_CLAIM_CHARS_FOR_RELEVANCE,
) -> str:
    parts = []
    if isinstance(product_name, str) and product_name.strip():
        parts.append(product_name.strip())
    for claim in (product_claims or [])[:max_claims]:
        if isinstance(claim, str) and claim.strip():
            parts.append(claim.strip()[:max_chars_per_claim])
    return " ".join(parts)


def product_matches_patent_context(
    patent_title: str,
    keywords: list[str],
    product_name: str,
    product_claims: list[str] | None = None,
    threshold: float = PRODUCT_TITLE_SIMILARITY_THRESHOLD,
) -> tuple[bool, float]:
    reference_text = build_patent_reference_text(patent_title, keywords)
    if not reference_text:
        return False, 0.0
    name_text = (product_name or "").strip()
    full_text = build_product_reference_text(product_name, product_claims)
    scores = []
    try:
        if name_text:
            scores.append(
                float(calculate_product_relevance_similarity(reference_text, name_text))
            )
        if full_text and (not name_text or full_text != name_text):
            scores.append(
                float(calculate_product_relevance_similarity(reference_text, full_text))
            )
    except ValueError:
        return False, 0.0
    if not scores:
        return False, 0.0
    score = max(scores)
    return score >= threshold, score


def normalize_product_url(url: str) -> str:
    """Normalize URL for cross-bucket deduplication (host + path, no query/fragment)."""
    if not isinstance(url, str) or not url.strip():
        return ""
    parsed = urlparse(url.strip().lower())
    host = parsed.netloc
    if host.startswith("www."):
        host = host[4:]
    path = (parsed.path or "").rstrip("/")
    return f"{host}{path}"


def product_url_already_saved(
    url: str,
    product_details_list: list,
    saved_product_urls: set | None = None,
) -> bool:
    norm = normalize_product_url(url)
    if not norm:
        return False
    if saved_product_urls is not None and norm in saved_product_urls:
        return True
    for product in product_details_list:
        other_url = (
            product.get("product_url")
            if isinstance(product, dict)
            else getattr(product, "product_url", None)
        )
        if normalize_product_url(other_url) == norm:
            return True
    return False


def checkSimilarTitleExists(title1:str, references: list[str]):
    for reference in references:
        similarity = calculate_cosine_similarity(title1, reference)
        if similarity > TITLE_SIMILARITY_THRESHOLD:
            return True
    return False

def _live_result_to_dict(obj, case_id: str = ''):
    """Convert LiveSearchResults (or similar) to a JSON-serializable dict for API and alreadyExists()."""
    if obj is None:
        return None
    if hasattr(obj, 'model_dump'):
        d = obj.model_dump()
    elif hasattr(obj, 'dict'):
        d = obj.dict()
    else:
        d = dict(obj) if isinstance(obj, dict) else obj
    if not isinstance(d, dict):
        return d
    if isinstance(d.get('claims'), dict) and 'claims' in d['claims']:
        d['claims'] = d['claims']['claims']
    # Pydantic v2 omits leading-underscore fields from model_dump; use patent id from URL.
    patent_id = case_id or d.get('case_id') or d.get('_id') or ''
    if patent_id:
        d['case_id'] = patent_id
        d['_id'] = patent_id
    return d

def claims_to_strings(claims) -> list[str]:
    """Normalize case claims (list[str], list[dict], or dict of SingleClaim) to plain strings for Gemini."""
    if not claims:
        return []
    if isinstance(claims, list):
        strings = []
        for c in claims:
            if isinstance(c, str) and c.strip():
                strings.append(c.strip())
            elif isinstance(c, dict):
                text = (
                    c.get("text")
                    or c.get("documented_claim")
                    or c.get("market_language_claim")
                    or ""
                )
                if isinstance(text, str) and text.strip():
                    strings.append(text.strip())
        return strings
    if isinstance(claims, dict):
        strings = []
        for claim_data in claims.values():
            if isinstance(claim_data, dict):
                documented = (claim_data.get('documented_claim') or '').strip()
                if documented:
                    strings.append(documented)
            elif isinstance(claim_data, str) and claim_data.strip():
                strings.append(claim_data.strip())
        return strings
    return []


def normalize_reference_claim_entries(claims) -> tuple[list[str], list[int]]:
    """Split reference claim entries into texts + case claim indices.

    Accepts list[str] or list[{"ref_claim_index"|"index", "text"|...}].
    """
    texts: list[str] = []
    indices: list[int] = []
    if not claims:
        return texts, indices
    for i, entry in enumerate(claims):
        if isinstance(entry, str):
            text = entry.strip()
            if not text:
                continue
            texts.append(text)
            indices.append(i)
            continue
        if isinstance(entry, dict):
            text = (
                entry.get("text")
                or entry.get("documented_claim")
                or entry.get("market_language_claim")
                or ""
            )
            text = text.strip() if isinstance(text, str) else ""
            if not text:
                continue
            raw_idx = entry.get("ref_claim_index", entry.get("index", i))
            try:
                idx = int(raw_idx)
            except (TypeError, ValueError):
                idx = i
            texts.append(text)
            indices.append(idx)
    return texts, indices


# Cap how many feature bullets we feed into Gemini product discovery.
_MAX_PRODUCT_SEARCH_FEATURES = 12


def extract_product_search_features(
    claims,
    max_features: int = _MAX_PRODUCT_SEARCH_FEATURES,
) -> list[str]:
    """
    Prefer claim features for product discovery queries.

    Falls back to claim text only when no features are present on the bucket.
    Deduplicates case-insensitively and caps length for grounded search prompts.
    """
    features: list[str] = []
    seen: set[str] = set()

    def _add(text: str) -> None:
        cleaned = (text or "").strip()
        if not cleaned:
            return
        # Keep feature bullets short for search quality.
        if len(cleaned) > 220:
            cleaned = cleaned[:217].rstrip() + "..."
        key = cleaned.lower()
        if key in seen:
            return
        seen.add(key)
        features.append(cleaned)

    # Accept list[claim] or dict[index -> claim] (Mongo case.claims shape).
    if isinstance(claims, dict):
        claim_iter = list(claims.values())
    else:
        claim_iter = list(claims or [])

    for entry in claim_iter:
        raw_feats = None
        if isinstance(entry, dict):
            raw_feats = entry.get("features")
        else:
            raw_feats = getattr(entry, "features", None)
        if isinstance(raw_feats, list):
            for feat in raw_feats:
                if isinstance(feat, str):
                    _add(feat)
                elif isinstance(feat, dict):
                    _add(
                        str(
                            feat.get("feature")
                            or feat.get("text")
                            or feat.get("value")
                            or ""
                        )
                    )
        if len(features) >= max_features:
            return features[:max_features]

    if features:
        return features[:max_features]

    # No features available — fall back to claim texts so discovery still runs.
    texts, _ = normalize_reference_claim_entries(claims)
    for text in texts:
        _add(text)
        if len(features) >= max_features:
            break
    return features[:max_features]

def _normalize_isolated_claims_for_import(isolated_claims):
    """Backfill missing claim fields so portfolio import validation can pass."""
    allowed = frozenset({
        "asserted_claim", "independent_claim", "core_claim", "pivotal_claim",
    })
    for i, claim in enumerate(isolated_claims.claims):
        if not str(claim.market_language_claim or "").strip():
            claim.market_language_claim = claim.documented_claim
        if str(claim.claim_type or "").strip().lower() not in allowed:
            claim.claim_type = "independent_claim" if i == 0 else "pivotal_claim"
        # Keep features list typed; empty lists are filled later via extract.
        if not isinstance(getattr(claim, "features", None), list):
            claim.features = []

def passToGeminiForMetadata(
    text: str,
    claims_content: str | None = None,
    max_attempts: int = 3,
    base_delay: float = 2.0,
    attempt: int = 0,
    claims_mode: str = "parent",
    default_source: str = None,
    ):
    """
    Call Gemini to extract metadata and claims with simple retry/backoff.

    ``claims_mode``:
      - ``parent``: full SingleClaim dict (documented + market + claim_type) for portfolio import.
      - ``infringement_candidate``: plain list[str] of documented claims for live-search hits.
    """
    last_error: Exception | None = None
    metadata_content = str(text)
    claim_source = claims_content.strip() if claims_content and claims_content.strip() else metadata_content
    while attempt < max_attempts:
        try:
            case_data = Gemini().extract_patent_metadata(
                patent_content=metadata_content, 
                default_source=default_source
                )
            title = case_data.title
            filing_date = case_data.filingDate
            if (title.strip() == "") or (filing_date.strip() == ""):
                print(f"Error: Failed to extract patent metadata after {max_attempts} attempts. {last_error}")
                raise Exception("Error: Failed to extract patent metadata after 3 attempts")

            if claims_mode == "infringement_candidate":
                documented = Gemini().extract_documented_claims(patent_content=claim_source)
                case_data.claims = documented.claims
            else:
                isolated_claims = Gemini().extract_claims(patent_content=claim_source)
                _normalize_isolated_claims_for_import(isolated_claims)
                validated, error_message = isolated_claims.verify_isolated_claims()
                if not validated:
                    print(f"Error: Failed to extract claims after {max_attempts} attempts. {error_message}")
                    raise Exception(f"Error: Failed to extract claims after {max_attempts} attempts. {error_message}")
                final_claims = {}
                for i in range(len(isolated_claims.claims)):
                    claim = isolated_claims.claims[i]
                    final_claims[str(i)] = claim.model_dump()
                from feature_matrix import fill_missing_features_on_claims
                fill_missing_features_on_claims(final_claims)
                case_data.claims = final_claims
            return case_data
        except Exception as e:
            last_error = e
            attempt += 1
            if hasattr(e, 'message'):
                message = e.message
            else:
                message = str(e)
            print(f"\nLOG: Attempt {attempt} failed: {message} : {last_error}")
            if attempt >= max_attempts:
                print(f"\nMAX_ATTEMPTS_ERROR: Failed to extract patent metadata after {max_attempts} attempts")
                return None
            time.sleep(base_delay * attempt)
            return passToGeminiForMetadata(
                text=metadata_content,
                claims_content=claims_content,
                max_attempts=max_attempts,
                base_delay=base_delay,
                attempt=attempt,
                claims_mode=claims_mode,
                default_source=default_source
            )

def htmlToText(html:str, selector:str):
    soup = BeautifulSoup(html, "html.parser")
    text_content = soup.get_text(separator='\n', strip=True)
    return text_content

def performSearch(url:str, session:requests.Session = None):
    if session is None:
        session = requests.Session()
        session.headers.update(SESSION_HEADERS)
    response = session.get(url, timeout=SEARCH_TIMEOUT)
    response.raise_for_status()
    html_content = response.text
    return html_content

def fetchCaseData(url:str, session:requests.Session = None, selector:str = ''):
    if session is None:
        session = requests.Session()
        session.headers.update(SESSION_HEADERS)
    response = session.get(url, timeout=SEARCH_TIMEOUT)
    response.raise_for_status()
    html_content = response.text
    text_content = htmlToText(html_content, selector)
    return text_content

def get_case_datas(
    urlIsolatorInstance: CaseDataUrlFromSearchResults, 
    case_data_url:str, 
    session:requests.Session = None, 
    selector:str = '',
    count:int = 0):
    try:
        if 'patents.google.com' in case_data_url:
            html_content = performSearch(case_data_url, session)
            gp = GooglePatents()
            sections = gp.isolate_patent_sections(html_content)
            metadata_content = gp.content_for_metadata_extraction(sections)
            claims_content = gp.content_for_claims_extraction(sections)
            caseData = passToGeminiForMetadata(
                metadata_content,
                claims_content=claims_content,
                default_source="Google Patents",
                claims_mode="infringement_candidate",
            )
        else:
            caseDataHtml = fetchCaseData(case_data_url, session, selector)
            caseData = passToGeminiForMetadata(
                str(caseDataHtml),
                default_source="Free Patents Online",
                claims_mode="infringement_candidate",
            )
        if caseData is None:
            return None
        return caseData
    except (ConnectionResetError, requests.exceptions.ConnectionError) as e:
        print(f"\nERROR: Connection reset error ({count + 1} of 3): {str(e)}")
        if count >= 2:  # after 3 attempts (count 0,1,2) give up
            raise e
        time.sleep(2)
        session.close()
        session = requests.Session()
        session.headers.update(SESSION_HEADERS)
        return get_case_datas(urlIsolatorInstance, case_data_url, session, selector, count + 1)
    except Exception as e:
        print(f"\nERROR: Error getting case data: {str(e)}")
        raise e

def _is_fpo_result_list_url(url: str) -> bool:
    """Skip FPO pagination / result-index links; keep patent detail pages."""
    if not url:
        return True
    return "result.html" in url.split("?", 1)[0]


def _collect_case_data_urls_for_keyword_groups(
    keywords: list[str],
    source: dict,
    count: int = 0,
) -> tuple[list[str], CaseDataUrlFromSearchResults | None]:
    """
    Run one search per keyword chunk, merge unique result URLs.

    Returns (urls, last_isolator). Isolator may be None if every chunk failed
    before producing HTML; callers should still handle empty urls.
    """
    selector = source.get("url_builder_selector", "")
    keyword_groups = chunk_keywords_for_search(keywords)
    if not keyword_groups:
        print("LOG: No usable keywords for patent search")
        return [], None

    url_builder = SearchUrlBuilderByKeywords(url=source.get("search_url", ""))
    seen_urls: set[str] = set()
    case_data_urls: list[str] = []
    last_isolator = None
    connection_errors = 0

    for group_idx, group in enumerate(keyword_groups, start=1):
        try:
            search_url = url_builder.build_url(
                keywords=group,
                country="",
                selector=selector,
            )
        except Exception as e:
            print(f"\nERROR: Error building {source.get('title')} URL (group {group_idx}): {e}")
            raise

        session = requests.Session()
        session.headers.update(SESSION_HEADERS)
        try:
            search_results_html = performSearch(search_url, session)
            isolator = CaseDataUrlFromSearchResults(
                html_content=search_results_html,
                ids=source.get("search_ids", {}),
                classes=source.get("search_classes", []),
                tags=source.get("search_tags", {}),
                drop_list=source.get("search_classes_to_drop", []),
            )
            last_isolator = isolator
            group_urls = isolator.isolate_case_data_urls(
                selector=selector,
                base_url=source.get("search_url", ""),
            )
            added = 0
            for url in group_urls:
                if not url or url in seen_urls:
                    continue
                if selector == "free-patents-online" and _is_fpo_result_list_url(url):
                    continue
                if len(case_data_urls) >= KEYWORD_SEARCH_MAX_URLS:
                    break
                seen_urls.add(url)
                case_data_urls.append(url)
                added += 1
            print(
                f"LOG: {source.get('title')} group {group_idx}/{len(keyword_groups)} "
                f"-> {len(group_urls)} raw URLs, {added} new "
                f"(total unique {len(case_data_urls)})"
            )
            if len(case_data_urls) >= KEYWORD_SEARCH_MAX_URLS:
                print(
                    f"LOG: Reached KEYWORD_SEARCH_MAX_URLS={KEYWORD_SEARCH_MAX_URLS}; "
                    f"stopping further keyword groups for {source.get('title')}"
                )
                break
        except (ConnectionResetError, requests.exceptions.ConnectionError) as e:
            connection_errors += 1
            print(f"\nERROR: Connection reset on {source.get('title')} group {group_idx}: {e}")
            if count >= 2:
                raise
        except Exception as e:
            print(f"\nERROR: Error searching {source.get('title')} group {group_idx}: {e}")
            raise
        finally:
            session.close()

        time.sleep(1)

    if not case_data_urls and connection_errors and count < 2:
        time.sleep(2)
        return _collect_case_data_urls_for_keyword_groups(keywords, source, count + 1)

    print(f"LOG: Case Data URLs List ({source.get('title')}):")
    for index, case_data_url in enumerate(case_data_urls, start=1):
        print(f"LOG: {index}: {case_data_url}")
    print(f"Case Data URLs Length: {len(case_data_urls)}")
    return case_data_urls, last_isolator


def searchFreePatentsOnline(keywords: list[str], count: int = 0):
    resultCasesList = []
    selector = SOURCES[0].get("url_builder_selector", "")
    source = SOURCES[0]

    try:
        caseDataUrlsList, caseDataUrlIsolator = _collect_case_data_urls_for_keyword_groups(
            keywords=keywords,
            source=source,
            count=count,
        )
    except (ConnectionResetError, requests.exceptions.ConnectionError) as e:
        print(f"\nERROR: Connection reset error: {str(e)}")
        if count >= 2:
            raise e
        time.sleep(2)
        return searchFreePatentsOnline(keywords, count + 1)
    except Exception as e:
        print(f"\nERROR: Error performing search for free patents online: {str(e)}")
        raise e

    if not caseDataUrlsList:
        print("LOG: Result Cases List: 0")
        return resultCasesList
    if caseDataUrlIsolator is None:
        caseDataUrlIsolator = CaseDataUrlFromSearchResults(
            html_content="",
            ids=source.get("search_ids", {}),
            classes=source.get("search_classes", []),
            tags=source.get("search_tags", {}),
            drop_list=source.get("search_classes_to_drop", []),
        )

    session = requests.Session()
    session.headers.update(SESSION_HEADERS)
    for caseDataUrl in _tqdm(caseDataUrlsList, desc="Fetching Case Data for free patents Urls"):
        try:
            caseData = get_case_datas(caseDataUrlIsolator, caseDataUrl, session, selector)
            if caseData is None:
                print(f"\nWARN: No case data for URL: {caseDataUrl}")
                continue
            patent_id = str(caseDataUrl.split("/")[-1]).split(".")[0]
            caseDataDict = _live_result_to_dict(caseData, case_id=patent_id)
            caseDataDict["url"] = caseDataUrl
            caseDataDict["source"] = "free_patents_online"
            resultCasesList.append(caseDataDict)
            time.sleep(DEFAULT_LLM_DELAY)
        except (ConnectionResetError, requests.exceptions.ConnectionError) as e:
            print(f"\nERROR: Skipping URL after retries: {caseDataUrl} — {str(e)}")
        except Exception as e:
            print(f"\nERROR: Skipping URL: {caseDataUrl} — {str(e)}")
    session.close()
    print(f"LOG: Result Cases List: {len(resultCasesList)}")
    return resultCasesList


def searchGooglePatents(keywords: list[str], count: int = 0):
    resultCasesList = []
    selector = SOURCES[1].get("url_builder_selector", "")
    source = SOURCES[1]

    try:
        caseDataUrlsList, caseDataUrlIsolator = _collect_case_data_urls_for_keyword_groups(
            keywords=keywords,
            source=source,
            count=count,
        )
    except (ConnectionResetError, requests.exceptions.ConnectionError) as e:
        print(f"\nERROR: Connection reset error: {str(e)}")
        if count >= 2:
            raise e
        time.sleep(2)
        return searchGooglePatents(keywords, count + 1)
    except Exception as e:
        print(f"\nERROR: Error performing search for Google Patents: {str(e)}")
        raise e

    if not caseDataUrlsList:
        print("LOG: Result Cases List: []")
        return resultCasesList
    if caseDataUrlIsolator is None:
        caseDataUrlIsolator = CaseDataUrlFromSearchResults(
            html_content="",
            ids=source.get("search_ids", {}),
            classes=source.get("search_classes", []),
            tags=source.get("search_tags", {}),
            drop_list=source.get("search_classes_to_drop", []),
        )

    session = requests.Session()
    session.headers.update(SESSION_HEADERS)
    for caseDataUrl in _tqdm(caseDataUrlsList, desc="Fetching Case Data for google patents Urls"):
        try:
            caseData = get_case_datas(caseDataUrlIsolator, caseDataUrl, session, selector)
            if caseData is None:
                print(f"\nWARN: No case data for URL: {caseDataUrl}")
                continue
            if "/en" in caseDataUrl:
                patent_id = str(caseDataUrl.split("/")[-2])
            else:
                patent_id = str(caseDataUrl.split("/")[-1])
            caseDataDict = _live_result_to_dict(caseData, case_id=patent_id)
            caseDataDict["url"] = caseDataUrl
            caseDataDict["source"] = "google_patents"
            resultCasesList.append(caseDataDict)
            time.sleep(DEFAULT_LLM_DELAY)
        except (ConnectionResetError, requests.exceptions.ConnectionError) as e:
            print(f"\nERROR: Skipping URL after retries: {caseDataUrl} — {str(e)}")
        except Exception as e:
            print(f"\nERROR: Skipping URL: {caseDataUrl} — {str(e)}")
    session.close()
    print(f"LOG: Result Cases List: {len(resultCasesList)}")
    return resultCasesList

def alreadyExists(patent:dict, merged_results:list[dict]):
    patent_id = patent.get('_id') or patent.get('case_id')
    patent_title = patent.get('title')
    for result in merged_results:
        result_id = result.get('_id') or result.get('case_id')
        if patent_id and result_id and result_id == patent_id:
            return True
        if patent_title and result.get('title') == patent_title:
            return True
        if patent.get('case_id') and result.get('case_id') == patent.get('case_id'):
            return True
        if patent.get('patent_id') and result.get('patent_id') == patent.get('patent_id'):
            return True
    return False

def performLiveSearch(
    keywords:list[str], 
    country:str, 
    ref_case_title: str = '', 
    ref_case_id: str = '',
    titles: list[str] = [],
    ids: list[str] = [],
    ):
    """
    Run live patent discovery on Free Patents Online and Google Patents, then merge
    and deduplicate results.

    Searches both sources with the given keywords. Each source's hits are filtered
    before merge so the reference case and prior hits are not returned again.

    Checks performed on each candidate result (per source):
        - Exact title match against ``titles`` (includes ``ref_case_title`` and titles
          accepted from earlier hits in this run).
        - Exact case id match against ``ids`` (includes ``ref_case_id`` and ids from
          earlier hits; case id is normalized via the last ``_`` segment).
        - Near-duplicate title via ``checkSimilarTitleExists`` (cosine similarity >
          ``TITLE_SIMILARITY_THRESHOLD``, 0.85).

    After both searches, Free Patents Online results are kept as the base list. Google
    Patents results are appended only when ``alreadyExists`` finds no duplicate by
    ``_id``, ``title``, ``case_id``, or ``patent_id`` in the merged list.

    Connection and other errors from either source are logged; the other source's
    results are still returned when possible.

    Args:
        keywords: Search terms passed to both scrapers.
        country: Reserved for scope filtering (not applied in this function yet).
        ref_case_title: Reference case title excluded from results.
        ref_case_id: Reference case id excluded from results.
        titles: Seed list of titles to skip (mutated in place as new titles are accepted).
        ids: Seed list of case ids to skip (mutated in place as new ids are accepted).

    Returns:
        list[dict]: Merged, deduplicated patent case dicts ready for infringement analysis.
    """
    free_patents_results = []
    titles.append(ref_case_title)
    ids.append(ref_case_id)
    try:
        free_patents_results = searchFreePatentsOnline(keywords)
        for result in free_patents_results:
            title = result['title'].strip()
            case_id = result.get('case_id', '').strip().split('_')[-1]
            if (title in titles) or (case_id in ids) or checkSimilarTitleExists(title, titles):
                free_patents_results.remove(result)
                continue
            titles.append(title)
            ids.append(case_id)
    except (ConnectionResetError, requests.exceptions.ConnectionError) as e:
        print(f"\nERROR: Free Patents Online search failed after retries: {str(e)}")
    except Exception as e:
        print(f"\nERROR: Free Patents Online search failed: {str(e)}")

    google_patents_results = []
    try:
        google_patents_results = searchGooglePatents(keywords)
        for result in google_patents_results:
            title = result['title'].strip()
            case_id = result.get('case_id', '').strip().split('_')[-1]
            if (title in titles) or (case_id in ids) or checkSimilarTitleExists(title, titles):
                google_patents_results.remove(result)
                continue
            titles.append(title)
            ids.append(case_id)
    except (ConnectionResetError, requests.exceptions.ConnectionError) as e:
        print(f"\nERROR: Google Patents search failed after retries: {str(e)}")
    except Exception as e:
        print(f"\nERROR: Google Patents search failed: {str(e)}")
    # TODO: Change to all results when new version is ready
    merged_results = list(free_patents_results)
    for patent in google_patents_results:
        if not alreadyExists(patent, merged_results):
            merged_results.append(patent)
    return merged_results

def performInfringementAnalysis(reference_claims:list[str], infringing_claims:list[str], context:str):
    infringement_analysis = Gemini().analyze_infringements(reference_claims, infringing_claims, context)
    return infringement_analysis

def alreadyExistsInProductDetailsList(product_detail, product_details_list: list):
    pid = getattr(product_detail, "product_id", None) or (
        product_detail.get("product_id") if isinstance(product_detail, dict) else None
    )
    purl = getattr(product_detail, "product_url", None) or (
        product_detail.get("product_url") if isinstance(product_detail, dict) else None
    )
    norm_url = normalize_product_url(purl) if purl else ""
    for product in product_details_list:
        other_pid = getattr(product, "product_id", None) or (
            product.get("product_id") if isinstance(product, dict) else None
        )
        other_url = getattr(product, "product_url", None) or (
            product.get("product_url") if isinstance(product, dict) else None
        )
        if pid and other_pid and pid == other_pid:
            return True
        if norm_url and normalize_product_url(other_url) == norm_url:
            return True
    return False


def _focus_urls_from_search_limitations(search_limitations: dict) -> list[str]:
    urls = []
    for entry in search_limitations.get("priority_target_sources") or []:
        if isinstance(entry, dict) and entry.get("url"):
            urls.append(entry["url"])
        elif isinstance(entry, str) and entry.strip():
            urls.append(entry.strip())
    for entry in search_limitations.get("urls") or []:
        if isinstance(entry, str) and entry.strip():
            urls.append(entry.strip())
    return list(dict.fromkeys(urls))


def _normalize_search_result_url(result) -> str:
    raw = getattr(result, "url", None)
    if raw is None and isinstance(result, dict):
        raw = result.get("url")
    return str(raw or "").strip().lower()


def _process_product_search_results(
    results,
    *,
    max_product_results: int,
    error_results: dict,
    extracted: list,
    accepted_urls: set,
    session: requests.Session,
    desc: str = "Fetching Product Details",
) -> int:
    """
    Process a full search-result batch (no early stop at 3).

    Skips URLs already in error_results / accepted_urls. Records fetch,
    guardrail, and get_product_details failures into error_results.
    Returns how many new URLs were attempted this call.
    """
    attempted = 0
    results_to_process = list(results or [])[: max(1, int(max_product_results))]
    for result in _tqdm(results_to_process, desc=desc):
        url = _normalize_search_result_url(result)
        if not url:
            continue
        if url in error_results or url in accepted_urls:
            continue
        attempted += 1
        if is_product_listing_url(url):
            print(f"LOG: Skipping listing/category URL: {url}")
            error_results[url] = "Category or listing page URL"
            continue
        blocked = blocked_product_url_reason(url)
        if blocked:
            print(f"LOG: Skipping blocked product URL: {url} — {blocked}")
            error_results[url] = blocked
            continue
        try:
            html_content = performSearch(url, session)
        except (
            ConnectionResetError,
            requests.exceptions.ConnectionError,
            requests.exceptions.HTTPError,
        ) as e:
            print(f"\nERROR: Error getting HTML content for URL: {url} — {str(e)}")
            error_results[url] = str(e)
            continue
        except Exception as e:
            print(f"\nERROR: Error getting HTML content for URL: {url} — {str(e)}")
            error_results[url] = str(e)
            continue
        is_error_page, error_keyword = check_html_for_runtime_errors(html_content, url=url)
        if is_error_page:
            print(f"\nERROR: Blocked page content for URL: {url} — {error_keyword}")
            error_results[url] = "Bot check blocked page content"
            continue
        try:
            product_details = Gemini().get_product_details(html_content)
        except Exception as e:
            print(f"\nERROR: Product details extraction failed for {url}: {str(e)}")
            error_results[url] = f"Product details extraction failed: {e}"
            continue
        if alreadyExistsInProductDetailsList(product_details, extracted):
            accepted_urls.add(url)
            product_url = str(getattr(product_details, "product_url", "") or "").strip().lower()
            if product_url:
                accepted_urls.add(product_url)
            continue
        extracted.append(product_details)
        accepted_urls.add(url)
        product_url = str(getattr(product_details, "product_url", "") or "").strip().lower()
        if product_url:
            accepted_urls.add(product_url)
    return attempted


def _success_urls_from_extracted(extracted: list) -> list[str]:
    """Collect product URLs already extracted successfully (for strategy regen)."""
    urls: list[str] = []
    seen: set[str] = set()
    for product in extracted or []:
        for attr in ("product_url", "url"):
            raw = str(getattr(product, attr, "") or "").strip()
            if not raw:
                continue
            key = raw.lower()
            if key in seen:
                continue
            seen.add(key)
            urls.append(raw)
    return urls


def _apply_regenerated_search_strategy(
    param,
    search_limitations: dict,
) -> tuple[str, dict]:
    """Apply one ProductRetailSearchParam onto product_name + search_limitations."""
    title = str(getattr(param, "retail_title", "") or "").strip()
    keywords = [
        keyword.strip()
        for keyword in (getattr(param, "retail_keywords", None) or [])
        if isinstance(keyword, str) and keyword.strip()
    ]
    # Fold a few keywords into the search framing so claims-search sees the new angle.
    if title and keywords:
        product_name = f"{title}: {'; '.join(keywords[:5])}"
    else:
        product_name = title
    wrapper = ProductRetailSearchParams(params=[param])
    updated_limitations = wrapper.apply_to_search_limitations(
        param, search_limitations
    )
    return product_name, updated_limitations


def _discover_products_via_gemini(
    product_name: str,
    reference_claims: list[str],
    owners: list[str],
    search_limitations: dict,
    max_product_results: int,
):
    """
    Gemini product discovery with error carryover and outer strategy refresh.

    Per outer round (≤ MAX_SEARCH_ATTEMPTS): up to INNER_GEMINI_BULK_RETRIES
    Gemini searches, each processing the full result list. Pass previous_errors
    so replacements avoid known-bad URLs. On outer ≥ 2, regenerate product_name /
    site focus from accumulated failures before searching. Outer loop only
    re-runs when extracted < MIN_PRODUCT_SEARCH_MAX_RESULTS.
    Infringement analysis / persist happens after discovery returns.
    """
    print(
        "LOG: Gemini product search (full bucket claims; no query-generation LLM)"
    )
    error_results: dict = {}
    extracted: list = []
    accepted_urls: set = set()
    outer = 0
    # Mutable strategy for this discovery call (regen updates these in place).
    active_product_name = product_name
    active_limitations = dict(search_limitations or {})
    gemini = Gemini()
    session = requests.Session()
    session.headers.update(SESSION_HEADERS)

    while (
        outer < MAX_SEARCH_ATTEMPTS
        and len(extracted) < MIN_PRODUCT_SEARCH_MAX_RESULTS
    ):
        outer += 1
        print(
            f"LOG: Gemini discovery outer round {outer}/{MAX_SEARCH_ATTEMPTS} "
            f"(extracted={len(extracted)}, errors={len(error_results)})"
        )
        # Retry outers: rebuild search framing from failures before searching again.
        if outer >= 2:
            try:
                print(
                    "LOG: Regenerating product search strategy for outer "
                    f"{outer} (errors={len(error_results)})"
                )
                strategy = gemini.regenerate_product_search_strategy(
                    product_name=active_product_name,
                    reference_claims=reference_claims,
                    search_limitations=active_limitations,
                    previous_errors=error_results,
                    success_urls=_success_urls_from_extracted(extracted),
                )
                active_product_name, active_limitations = (
                    _apply_regenerated_search_strategy(
                        strategy, active_limitations
                    )
                )
                print(
                    "LOG: Regenerated search strategy: "
                    f"title={active_product_name!r} "
                    f"sites={active_limitations.get('urls')}"
                )
            except Exception as e:
                print(
                    "LOG: Strategy regen failed; keeping prior search params "
                    f"({type(e).__name__}: {e})"
                )

        for inner in range(1, INNER_GEMINI_BULK_RETRIES + 1):
            try:
                google_search_results = gemini.perform_google_search_from_claims(
                    product_name=active_product_name,
                    reference_claims=reference_claims,
                    owners=owners,
                    search_limitations=active_limitations,
                    max_results=max_product_results,
                    previous_errors=error_results,
                )
            except Exception as e:
                print(
                    f"LOG: Gemini search failed outer={outer} inner={inner}: "
                    f"{type(e).__name__}: {e}"
                )
                break
            print(
                f"LOG: Gemini returned {len(google_search_results)} search result(s) "
                f"(outer={outer} inner={inner}/{INNER_GEMINI_BULK_RETRIES})"
            )
            attempted = _process_product_search_results(
                google_search_results,
                max_product_results=max_product_results,
                error_results=error_results,
                extracted=extracted,
                accepted_urls=accepted_urls,
                session=session,
                desc=(
                    f"Fetching products (outer {outer}, "
                    f"inner {inner}/{INNER_GEMINI_BULK_RETRIES})"
                ),
            )
            print(
                f"LOG: Processed {attempted} new URL(s); "
                f"extracted={len(extracted)} errors={len(error_results)}"
            )
            # Full batch done and we already meet the outer gate — no more replacements.
            if len(extracted) >= MIN_PRODUCT_SEARCH_MAX_RESULTS:
                break
            # No new URLs to try → further Gemini calls would only reshuffle denylist.
            if attempted == 0:
                break
            # Replacements only help if Gemini has failures to repair.
            if not error_results:
                break

        print(
            f"LOG: Outer round {outer} complete; "
            f"extracted={len(extracted)} (min={MIN_PRODUCT_SEARCH_MAX_RESULTS})"
        )

    print(
        f"LOG: Gemini discovery extracted {len(extracted)} product(s) "
        f"after {outer} outer round(s); carried_errors={len(error_results)}"
    )
    return extracted, error_results


def _persist_extracted_products(
    extracted_products,
    reference_claims: list,
    parent_case_id: str,
    product_details_list: list,
    created_ids: list,
    sites_searched: dict,
    patent_title: str = "",
    keywords: list[str] | None = None,
    saved_product_urls: set | None = None,
    ref_claim_flag: str = "market",
):
    ref_texts, ref_indices = normalize_reference_claim_entries(reference_claims)
    flag = str(ref_claim_flag or "market").strip().lower()
    if flag not in ("market", "original"):
        flag = "market"
    for product_details in extracted_products:
        website_searched = product_details.source or "unknown"
        sites_searched[website_searched] = sites_searched.get(website_searched, 0) + 1
        try:
            product_id = product_details.product_id
            product_url = product_details.product_url
            if alreadyExistsInProductDetailsList(product_details, product_details_list):
                continue
            if (
                is_dummy_product_value(product_id)
                or is_dummy_product_value(product_url)
                or is_dummy_product_value(product_details.product_name)
                or is_dummy_product_value(product_details.source)
            ):
                continue
            if not is_valid_product_url(product_url):
                continue
            if is_product_listing_url(product_url):
                print(f"LOG: Skipping listing/category product URL: {product_url}")
                continue
            blocked = blocked_product_url_reason(product_url)
            if blocked:
                print(f"LOG: Skipping blocked product URL: {product_url} — {blocked}")
                continue
            if product_url_already_saved(
                product_url, product_details_list, saved_product_urls
            ):
                print(f"LOG: Skipping duplicate product URL: {product_url}")
                continue
            is_relevant, relevance_score = product_matches_patent_context(
                patent_title,
                keywords or [],
                product_details.product_name,
                product_claims=product_details.claims,
            )
            if not is_relevant:
                print(
                    "LOG: Skipping product with low relevance "
                    f"({relevance_score:.3f} < {PRODUCT_TITLE_SIMILARITY_THRESHOLD}): "
                    f"{product_details.product_name!r}"
                )
                continue
            print(f"LOG: Product ID: {product_id}")
            print(f"LOG: Product URL: {product_url}")
            # Enrich with verified instruction/repair manuals before comparison.
            if parent_case_id:
                try:
                    from live_search.product_manuals import enrich_product_with_manuals
                    from structures.cases import get_case_by_id as _get_case_for_manuals

                    _case = _get_case_for_manuals(parent_case_id) or {}
                    _actor = (
                        _case.get("created_by")
                        or _case.get("owner")
                        or _case.get("assigned_to")
                        or ""
                    )
                    if _actor:
                        product_details = enrich_product_with_manuals(
                            product_details,
                            user_id=_actor,
                            case_id=parent_case_id,
                        )
                except Exception as manual_err:
                    print(
                        "LOG: product manual enrichment skipped "
                        f"({type(manual_err).__name__}: {manual_err})"
                    )
            infringement_analysis = Gemini().analyze_product_infringements(
                ref_texts,
                product_details.claims,
                ref_claim_indices=ref_indices,
                ref_claim_flag=flag,
            )
            product_details.similar_claims = [
                item.model_dump() if hasattr(item, "model_dump") else item
                for item in infringement_analysis
            ]
            product_details.similar_claims = filter_similar_claims(product_details.similar_claims)
            payload = product_details.model_dump()
            payload = filter_infringement_entry(payload)
            payload["_id"] = (
                "product_"
                + str(product_id)
                + "_"
                + str(datetime.now().strftime("%Y%m%d%H%M%S"))
            )
            creation_result = infringement_model.create_infringement(
                payload,
                parent_case_id=parent_case_id or None,
            )
            if creation_result["success"]:
                created_ids.append(creation_result["infringement_id"])
                if saved_product_urls is not None:
                    saved_product_urls.add(normalize_product_url(product_url))
            product_details_list.append(payload)
        except Exception as e:
            print(f"\nERROR: Error analyzing product infringements: {str(e)}")
            continue

# Final Search Functions

def searchPatentSources(
    keywords:list[str], 
    country:str, 
    reference_claims:list, 
    ref_case_title: str = '', 
    ref_case_id: str = '',
    titles_to_avoid: list[str] = [],
    ids_to_avoid: list[str] = [],
    search_type: str = 'generic',
    case_id: str = '',
    ref_claim_flag: str = 'original',
    ):
    searchResults = []
    infringement_analysis_results = []
    created_ids = []
    status_key = f"{search_type}_claims_patent_analysis"
    ref_texts, ref_indices = normalize_reference_claim_entries(reference_claims)
    flag = str(ref_claim_flag or 'original').strip().lower()
    if flag not in ('market', 'original'):
        flag = 'original'
    if not ref_texts:
        print(f'\nLOG: Skipping patent search ({search_type}) — no reference claims')
        return [], []
    if case_id:
        from database import getDataById, connect_to_database
        from env_controller import getCaseDatabaseName
        existing_case = getDataById(connect_to_database(), getCaseDatabaseName(), case_id)
        for inf in (existing_case or {}).get('infringements') or []:
            if inf.get('product_id'):
                continue
            cid = str(inf.get('case_id') or '').strip()
            if not cid and str(inf.get('_id', '')).startswith('patent_'):
                cid = str(inf['_id']).split('_')[1]
            if cid:
                ids_to_avoid.append(cid)
                ids_to_avoid.append(cid.split('_')[-1])
            title = str(inf.get('title') or '').strip()
            if title:
                titles_to_avoid.append(title)
    # Perform Live Patent Search
    try:
        found_ids = []
        results = performLiveSearch(
            keywords=keywords, 
            country=country, 
            ref_case_title=ref_case_title, 
            ref_case_id=ref_case_id,
            titles=titles_to_avoid,
            ids=ids_to_avoid
            )
        for result in results:
            foundId = result.get('_id') or result.get('case_id')
            if not foundId:
                continue
            foundTitle = result.get('title', '')
            if foundId in ids_to_avoid:
                continue
            if foundTitle in titles_to_avoid:
                continue
            found_ids.append(foundId)
            searchResults.append(result)
        patent_sources = Gemini().get_patent_sources(found_ids)
        for patent in patent_sources.patents:
            for result in searchResults:
                result_id = result.get('_id') or result.get('case_id')
                if patent.id == result_id:
                    result['source'] = patent.source
                    result['country'] = patent.country
                    break
    except Exception as e:
        print(f'\nERROR: LiveSearch: Error performing live search: {str(e)}')
        case_model.update_infringement_analysis_flags(
            case_id=case_id,
            update_type='error',
            error_message='Live SearchError: ' + str(e)
        )
        raise e
    # Perform Infringement Analysis (same shape as products: similar_claims + justification)
    try:
        sources = []
        for result in searchResults:
            try:
                infringing_claims = claims_to_strings(result.get('claims', []))
                if not infringing_claims:
                    print(f"\nLOG: Skipping patent {result.get('_id')} — no extractable claims")
                    continue
                infringement_analysis = Gemini().analyze_product_infringements(
                    ref_texts,
                    infringing_claims,
                    ref_claim_indices=ref_indices,
                    ref_claim_flag=flag,
                )
                result['similar_claims'] = [
                    item.model_dump() if hasattr(item, 'model_dump') else item
                    for item in infringement_analysis
                ]
                result['similar_claims'] = filter_similar_claims(result['similar_claims'])
                result.pop('gemini_infringement', None)
                result['infringements'] = []
                result['claims'] = infringing_claims

                result['_id'] = 'patent_' + str(result.get('_id', '')) + '_' + str(datetime.now().strftime('%Y%m%d%H%M%S'))
                result = filter_infringement_entry(result)
                creation_result = infringement_model.create_infringement(
                    result,
                    parent_case_id=case_id or None,
                )
                if creation_result['success']:
                    created_ids.append(creation_result['infringement_id'])
                    sources.append(result.get('source', ''))
                infringement_analysis_results.append(result)
                if case_id:
                    case_model.update_case(case_id, {'infringement_sources': sources})
            except Exception as e:
                print(f'\nERROR: Error analyzing patent infringements: {str(e)}')
                continue
        return infringement_analysis_results, created_ids
    except Exception as e:
        print(f'\nERROR: LiveSearch: Error performing infringement analysis: {str(e)}')
        case_model.update_infringement_analysis_flags(
            case_id=case_id,
            update_type='error',
            error_message='Live SearchError: ' + str(e)
        )
        raise e
    return [], []

def resolve_product_search_max_results(search_limitations: dict | None) -> int:
    """Max product URLs to fetch/analyze; override via search_limitations.max_product_results."""
    if not search_limitations:
        return DEFAULT_PRODUCT_SEARCH_MAX_RESULTS
    raw = search_limitations.get('max_product_results', DEFAULT_PRODUCT_SEARCH_MAX_RESULTS)
    try:
        n = int(raw)
    except (TypeError, ValueError):
        n = DEFAULT_PRODUCT_SEARCH_MAX_RESULTS
    return max(1, min(n, MAX_PRODUCT_SEARCH_MAX_RESULTS))


def normalize_search_limitations(search_limitations) -> dict:
    if isinstance(search_limitations, dict):
        return dict(search_limitations)
    if isinstance(search_limitations, list):
        if search_limitations and isinstance(search_limitations[0], dict):
            return dict(search_limitations[0])
        return {}
    return {}


def resolve_product_target_sources_for_analysis(
    reference_claims: list[str],
    search_limitations: dict | None = None,
) -> dict:
    """Merge reachable default retailer URLs into search_limitations (no LLM)."""
    del reference_claims
    search_limitations = normalize_search_limitations(search_limitations)
    fallback = ProductTargetSources.default_catalog().filter_reachable()
    print(
        "LOG: Product target sources (catalog, no LLM):",
        [source.url for source in fallback.target_sources],
    )
    return fallback.merge_urls_into_search_limitations(search_limitations)


def searchProductSources(
    product_name: str,
    keywords:list[str],
    owners:list[str],
    reference_claims:list,
    search_limitations:dict,
    parent_case_id: str = '',
    saved_product_urls: set | None = None,
    seen_apify_runs: set | None = None,
    apify_limit_flag: set | None = None,
    ref_claim_flag: str = "market",
):
    search_limitations = normalize_search_limitations(search_limitations)
    max_product_results = resolve_product_search_max_results(search_limitations)
    ref_texts, _ref_indices = normalize_reference_claim_entries(reference_claims)
    # Gemini product discovery searches by claim features (not raw claim legalese).
    search_features = extract_product_search_features(reference_claims)
    print(f"LOG: Product search max results: {max_product_results}")
    print(
        f"LOG: Reference claims in bucket: {len(ref_texts)} flag={ref_claim_flag}; "
        f"search_features={len(search_features)}"
    )
    sites_searched = {}
    product_details_list = []
    created_ids = []

    # Gemini/CSE: drop Apify marketplace hosts when Apify will cover them.
    # Apify keeps the full search_limitations (including Amazon/eBay/etc.).
    gemini_limitations = search_limitations
    if is_apify_configured() and is_apify_enabled_for_case(search_limitations):
        gemini_limitations = search_limitations_excluding_apify_hosts(search_limitations)
        print(
            "LOG: Stripped Apify catalog hosts from Gemini/CSE limitations; "
            f"urls={gemini_limitations.get('urls')}"
        )

    focus_urls = _focus_urls_from_search_limitations(gemini_limitations)

    extracted_products, discovery_errors = _discover_products_via_gemini(
        product_name,
        search_features or ref_texts,
        owners,
        gemini_limitations,
        max_product_results,
    )
    _persist_extracted_products(
        extracted_products,
        reference_claims,
        parent_case_id,
        product_details_list,
        created_ids,
        sites_searched,
        patent_title=product_name,
        keywords=keywords,
        saved_product_urls=saved_product_urls,
        ref_claim_flag=ref_claim_flag,
    )

    if is_apify_configured() and is_apify_enabled_for_case(search_limitations):
        print("LOG: Running Apify retail product search")
        apify_products = Apify().search(
            reference_claims=ref_texts,
            search_limitations=search_limitations,
            keywords=keywords,
            product_name=product_name,
            max_results=max_product_results,
            seen_runs=seen_apify_runs,
            limit_flag=apify_limit_flag,
        )
        _persist_extracted_products(
            apify_products,
            reference_claims,
            parent_case_id,
            product_details_list,
            created_ids,
            sites_searched,
            patent_title=product_name,
            keywords=keywords,
            saved_product_urls=saved_product_urls,
            ref_claim_flag=ref_claim_flag,
        )

    if not product_details_list and is_google_custom_search_configured():
        print(
            "LOG: Gemini found no products; falling back to Google Custom Search "
            "(feature-derived terms)"
        )
        extracted_products = productGoogleSearch(
            search_features or ref_texts,
            focus_urls,
            owners=owners,
            max_results=max_product_results,
            skip_urls=set(discovery_errors or {}),
        )
        _persist_extracted_products(
            extracted_products,
            reference_claims,
            parent_case_id,
            product_details_list,
            created_ids,
            sites_searched,
            patent_title=product_name,
            keywords=keywords,
            saved_product_urls=saved_product_urls,
            ref_claim_flag=ref_claim_flag,
        )
    elif not product_details_list:
        print("LOG: No products found via Gemini; CSE not configured")

    print(f"LOG: Product Search Sources: {json.dumps(sites_searched, indent=4)}")
    print(f"LOG: Products Found: {len(product_details_list)}")
    return product_details_list, created_ids

# New Search Functions

def searchPatentSourcesNew(
    keywords:list[str], 
    country:str, 
    reference_claims:list[str], 
    context:str):
    
    all_patent_details = []
    # TODO: Perform Live Patent Search
    try:
        # Patent Search
        google_patents = GooglePatents()
        google_patents_urls = google_patents.initial_search_results(keywords)
        print(f"LOG: Google Patents URLs({len(google_patents_urls)})")
        search_urls = []
        for data in _tqdm(google_patents_urls, desc="Fetching Google Patents Details"):
            search_urls.append(data['case_data'])
            case_details = google_patents.get_single_patent_details(data['case_data'])
            if case_details is not None:
                data['url'] = data['case_data']
                data['case_data'] = case_details
                all_patent_details.append(data)
            else:
                continue
        if len(all_patent_details) > 0:
            print(f"LOG: Google Patents Details({len(all_patent_details)})")
        else:
            print(f"LOG: Google Patents Details({len(all_patent_details)})")
        free_patents = FreePatentsOnline()
        free_patents_urls = free_patents.initial_search_results(keywords)
        print(f"LOG: Free Patents Online URLs({len(free_patents_urls)})")
        search_urls = []
        for data in _tqdm(free_patents_urls, desc="Fetching Free Patents Online Details"):
            search_urls.append(data['case_data'])
            case_details = free_patents.get_single_patent_details(data['case_data'])
            if case_details is not None:
                data['url'] = data['case_data']
                data['case_data'] = case_details
                all_patent_details.append(data)
            else:
                continue
        if len(all_patent_details) > 0:
            print(f"LOG: Free Patents Online Details({len(all_patent_details)})")
        else:
            print(f"LOG: Free Patents Online Details({len(all_patent_details)})")
        # Get Details using Gemini
        patent_details_final = []
        for data in _tqdm(all_patent_details, desc="Isolating MetaData"):
            case_details = passToGeminiForMetadata(str(data['case_data']))
            if case_details is not None:
                data.pop('case_data')
                for key, value in case_details.model_dump().items():
                    data[key] = value
                patent_details_final.append(data)
            else:
                continue
        if len(patent_details_final) > 0:
            print(f"LOG: Processed Patents with MetaData({len(patent_details_final)}) : {json.dumps(patent_details_final[0], indent=4)}")
        else:
            print(f"LOG: Processed Patents with MetaData({len(patent_details_final)})")
        return patent_details_final
        #TODO: Infringement Analysis
    except Exception as e:
        print(f'\nERROR: LiveSearch: Error performing live search: {str(e)}')
        raise e