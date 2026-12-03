import copy
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from google import genai
from google.genai import types
from env_controller import getEnvKey

from llm_brain.static_prompts import *
from models.live_search_results import *

# Keys the legacy SDK doesn't accept as *schema annotations*.
# IMPORTANT: Do NOT include field names like "title" or "description" here,
# or they will be stripped from the properties we want Gemini to fill.
_SCHEMA_STRIP_KEYS = {"examples", "default", "$defs"}
MAX_ATTEMPTS = 5
DEFAULT_LLM_DELAY = 3       # Delay between processing 2 consecutive LLM calls (in seconds)
# Hang guard: successful Gemini generate_content calls are expected well under this.
GEMINI_CALL_TIMEOUT_S = 15 * 60
GEMINI_HANG_MAX_RETRIES = 3


class GeminiCallTimeoutError(TimeoutError):
    """Raised when generate_content exceeds GEMINI_CALL_TIMEOUT_S after hang retries."""


def _generate_content_with_hang_guard(client, **kwargs):
    """
    Run client.models.generate_content with a wall-clock timeout.

    On timeout, retry up to GEMINI_HANG_MAX_RETRIES, then raise
    GeminiCallTimeoutError. Uses shutdown(wait=False) so a hung worker
    thread is abandoned instead of blocking the caller forever.
    """
    last_err: Exception | None = None
    for attempt in range(1, GEMINI_HANG_MAX_RETRIES + 1):
        executor = ThreadPoolExecutor(max_workers=1)
        try:
            future = executor.submit(client.models.generate_content, **kwargs)
            try:
                return future.result(timeout=GEMINI_CALL_TIMEOUT_S)
            except FuturesTimeoutError as e:
                last_err = e
                print(
                    f"LOG: Gemini call timed out after "
                    f"{GEMINI_CALL_TIMEOUT_S // 60}m; "
                    f"retry {attempt}/{GEMINI_HANG_MAX_RETRIES}",
                    flush=True,
                )
                if attempt >= GEMINI_HANG_MAX_RETRIES:
                    break
                time.sleep(DEFAULT_LLM_DELAY)
        finally:
            executor.shutdown(wait=False, cancel_futures=True)
    raise GeminiCallTimeoutError(
        f"Gemini generate_content hung after {GEMINI_HANG_MAX_RETRIES} "
        f"attempt(s) of {GEMINI_CALL_TIMEOUT_S}s"
    ) from last_err

def _strip_unsupported_schema_keys(obj):
    if isinstance(obj, dict):
        cleaned = {
            k: _strip_unsupported_schema_keys(v)
            for k, v in obj.items()
            if k not in _SCHEMA_STRIP_KEYS
        }
        return cleaned
    if isinstance(obj, list):
        return [_strip_unsupported_schema_keys(v) for v in obj]
    return obj

def _schema_without_defs(schema: dict) -> dict:
    """Remove $defs and inline $ref so legacy Gemini SDK accepts the schema."""
    schema = copy.deepcopy(schema)
    defs = schema.pop("$defs", {})

    def inline_refs(obj):
        if isinstance(obj, dict):
            if "$ref" in obj and len(obj) == 1:
                ref = obj["$ref"]
                if ref.startswith("#/$defs/"):
                    name = ref.split("/")[-1]
                    if name in defs:
                        return inline_refs(defs[name])
            return {k: inline_refs(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [inline_refs(v) for v in obj]
        return obj

    return inline_refs(schema)

# Rename schema keys the API rejects; map back when parsing response
_SCHEMA_RENAME_FOR_API = {"_id": "id", "status": "case_status"}

def _rename_schema_keys_for_api(schema: dict) -> dict:
    """Rename _id -> id, status -> case_status and drop required so legacy API accepts schema."""
    schema = copy.deepcopy(schema)
    props = schema.get("properties", {})
    for old_name, new_name in _SCHEMA_RENAME_FOR_API.items():
        if old_name in props:
            props[new_name] = props.pop(old_name)
    # Remove required array so API does not validate required[0], required[2], etc.
    schema.pop("required", None)
    return schema


_GOOGLE_REDIRECT_HOST_MARKERS = (
    "vertexaisearch.cloud.google.com",
    "grounding-api-redirect",
)
_URL_IN_TEXT_RE = re.compile(r"https?://[^\s\"'<>\]\)]+", re.IGNORECASE)


def _google_search_tool() -> types.Tool:
    return types.Tool(google_search=types.GoogleSearch())


def _normalize_url_for_grounding(url: str) -> str:
    text = (url or "").strip()
    if not text:
        return ""
    parsed = urlparse(text)
    scheme = (parsed.scheme or "https").lower()
    netloc = (parsed.netloc or "").lower()
    path = (parsed.path or "").rstrip("/")
    return f"{scheme}://{netloc}{path}"


def _host_from_url(url: str) -> str:
    host = (urlparse(url or "").netloc or "").lower()
    if host.startswith("www."):
        host = host[4:]
    return host


def _is_google_grounding_redirect(url: str) -> bool:
    lowered = (url or "").lower()
    return any(marker in lowered for marker in _GOOGLE_REDIRECT_HOST_MARKERS)


def _host_from_grounding_title(title: str) -> str:
    """Grounding chunk titles are often bare hostnames like 'permobil.com'."""
    text = (title or "").strip().lower()
    if not text:
        return ""
    if "://" in text:
        return _host_from_url(text)
    # Strip path if present (e.g. permobil.com/products).
    text = text.split("/")[0].strip()
    if text.startswith("www."):
        text = text[4:]
    if "." in text and " " not in text:
        return text
    return ""


def _resolve_grounding_redirect(url: str, timeout_s: float = 8.0) -> str:
    """Follow Google grounding redirect URIs to the cited page when possible."""
    if not url or not _is_google_grounding_redirect(url):
        return url
    try:
        req = Request(
            url,
            method="GET",
            headers={"User-Agent": "Mozilla/5.0 PatentGapGrounding/1.0"},
        )
        with urlopen(req, timeout=timeout_s) as resp:
            final = getattr(resp, "geturl", lambda: url)()
            return (final or url).strip() or url
    except Exception as e:
        print(
            f"LOG: Could not resolve grounding redirect {url!r}: {e}",
            flush=True,
        )
        return url


def _extract_grounding_web_hits(response) -> list[dict]:
    """
    Pull unique web hits from grounding_metadata.

    Returns dicts: url, title, website_name, description, host.
    Google redirect URIs are resolved to final URLs when possible.
    """
    hits: list[dict] = []
    seen: set[str] = set()
    try:
        candidates = getattr(response, "candidates", None) or []
        if not candidates:
            return hits
        meta = getattr(candidates[0], "grounding_metadata", None)
        if not meta:
            return hits
        queries = getattr(meta, "web_search_queries", None) or []
        if queries:
            print(
                f"LOG: Gemini grounded web_search_queries={list(queries)}",
                flush=True,
            )
        chunks = getattr(meta, "grounding_chunks", None) or []
        for chunk in chunks:
            web = getattr(chunk, "web", None)
            if not web:
                continue
            raw_uri = (getattr(web, "uri", None) or "").strip()
            title = (getattr(web, "title", None) or "").strip()
            if not raw_uri and not title:
                continue
            resolved = _resolve_grounding_redirect(raw_uri) if raw_uri else ""
            url = resolved or raw_uri
            host = _host_from_url(url)
            if not host or _is_google_grounding_redirect(url):
                host = _host_from_grounding_title(title) or host
            if not url and host:
                url = f"https://{host}"
            if not url:
                continue
            key = _normalize_url_for_grounding(url)
            if key in seen:
                continue
            seen.add(key)
            hits.append(
                {
                    "url": url,
                    "title": title or host or url,
                    "website_name": host or _host_from_url(url) or title or url,
                    "description": title or url,
                    "host": host or _host_from_url(url),
                }
            )
    except Exception as e:
        print(f"LOG: Failed to extract grounding metadata: {e}", flush=True)
    return hits


def _strip_markdown_json_fence(text: str) -> str:
    cleaned = (text or "").strip()
    if not cleaned.startswith("```"):
        return cleaned
    lines = cleaned.splitlines()
    if lines:
        lines = lines[1:]
    if lines and lines[-1].strip().startswith("```"):
        lines = lines[:-1]
    return "\n".join(lines).strip()


def _parse_search_results_json(text: str) -> GoogleSearchResultsList | None:
    cleaned = _strip_markdown_json_fence(text)
    if not cleaned:
        return None
    try:
        return GoogleSearchResultsList.model_validate_json(cleaned)
    except Exception:
        pass
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        return GoogleSearchResultsList.model_validate_json(cleaned[start : end + 1])
    except Exception:
        return None


def _grounded_host_set(grounded_hits: list[dict]) -> set[str]:
    hosts: set[str] = set()
    for hit in grounded_hits:
        host = (hit.get("host") or _host_from_url(hit.get("url", ""))).lower()
        if host and not any(m in host for m in _GOOGLE_REDIRECT_HOST_MARKERS):
            hosts.add(host)
        title_host = _host_from_grounding_title(hit.get("title", ""))
        if title_host:
            hosts.add(title_host)
    return hosts


def _url_is_grounded(url: str, grounded_hits: list[dict], allowed_hosts: set[str]) -> bool:
    norm = _normalize_url_for_grounding(url)
    if not norm:
        return False
    for hit in grounded_hits:
        if _normalize_url_for_grounding(hit.get("url", "")) == norm:
            return True
    host = _host_from_url(url)
    return bool(host and host in allowed_hosts)


def _filter_results_to_grounded(
    results: list[GoogleSearchResults],
    grounded_hits: list[dict],
) -> list[GoogleSearchResults]:
    allowed_hosts = _grounded_host_set(grounded_hits)
    kept: list[GoogleSearchResults] = []
    skipped = 0
    for result in results or []:
        if _url_is_grounded(result.url, grounded_hits, allowed_hosts):
            kept.append(result)
        else:
            skipped += 1
    if skipped:
        print(
            f"LOG: Dropped {skipped} ungrounded Gemini URL(s); kept={len(kept)}",
            flush=True,
        )
    return kept


def _results_from_grounding_hits(
    grounded_hits: list[dict],
    max_results: int,
) -> list[GoogleSearchResults]:
    out: list[GoogleSearchResults] = []
    for hit in grounded_hits:
        url = (hit.get("url") or "").strip()
        if not url or _is_google_grounding_redirect(url):
            continue
        out.append(
            GoogleSearchResults(
                title=(hit.get("title") or url)[:500],
                url=url,
                website_name=(hit.get("website_name") or _host_from_url(url) or url)[:200],
                description=(hit.get("description") or hit.get("title") or url)[:1000],
            )
        )
        if len(out) >= max_results:
            break
    return out


def _urls_from_response_text(text: str) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    for match in _URL_IN_TEXT_RE.findall(text or ""):
        url = match.rstrip(".,;)")
        key = _normalize_url_for_grounding(url)
        if not key or key in seen or _is_google_grounding_redirect(url):
            continue
        seen.add(key)
        found.append(url)
    return found


class Gemini:
    instance: 'Gemini' = None
    apiKey:str

    def __init__(self):
        self.apiKey = getEnvKey('gemini')
        self._client = genai.Client(api_key=self.apiKey)

    def _generate_content(self, **kwargs):
        """All generate_content calls go through the hang-timeout guard."""
        return _generate_content_with_hang_guard(self._client, **kwargs)

    def _grounded_google_search_results(
        self,
        final_prompt: str,
        model_name: str,
        max_results: int,
    ) -> list[GoogleSearchResults]:
        """
        Run Google Search grounding (tool), then return only grounded URLs.

        Structured JSON schema is intentionally NOT combined with the search tool
        on gemini-2.5 (API rejects controlled generation + google_search). We:
          1) call with tools=[google_search]
          2) require grounding_metadata hits
          3) prefer prompt-JSON results filtered to grounded hosts/URLs
          4) else build results from resolved grounding chunks
        """
        response = self._generate_content(
            model=model_name,
            contents=final_prompt,
            config=types.GenerateContentConfig(
                tools=[_google_search_tool()],
            ),
        )
        grounded_hits = _extract_grounding_web_hits(response)
        print(
            f"LOG: Gemini grounding returned {len(grounded_hits)} unique URL(s)",
            flush=True,
        )
        if not grounded_hits:
            raise ValueError(
                "Google Search tool returned no grounding_metadata URLs; "
                "refusing ungrounded guessed results"
            )

        response_text = getattr(response, "text", None) or ""
        parsed = _parse_search_results_json(response_text)
        if parsed and parsed.results:
            filtered = _filter_results_to_grounded(parsed.results, grounded_hits)
            if filtered:
                return filtered[:max_results]

        from_chunks = _results_from_grounding_hits(grounded_hits, max_results)
        if from_chunks:
            return from_chunks

        # Last resort: URLs appearing in model text that match grounded hosts.
        allowed_hosts = _grounded_host_set(grounded_hits)
        text_results: list[GoogleSearchResults] = []
        for url in _urls_from_response_text(response_text):
            if not _url_is_grounded(url, grounded_hits, allowed_hosts):
                continue
            host = _host_from_url(url)
            text_results.append(
                GoogleSearchResults(
                    title=host or url,
                    url=url,
                    website_name=host or url,
                    description=url,
                )
            )
            if len(text_results) >= max_results:
                break
        if text_results:
            return text_results

        raise ValueError(
            "Grounding metadata present but no usable product URLs after filtering"
        )

    def extract_patent_metadata(
        self, 
        patent_content:str, 
        model_name:str = 'gemini-2.5-flash', 
        default_source:str = None
        ):
        count = 0
        count_429 = 0
        error_message = ""

        schema = _rename_schema_keys_for_api(
            _strip_unsupported_schema_keys(_schema_without_defs(LiveSearchResults.model_json_schema()))
        )

        finalData = empty_live_search_results(source=default_source)

        while count < MAX_ATTEMPTS:
            final_prompt = PATENT_METADATA_EXTRACTOR + "\nHere's the content : \n" + str(patent_content)
            if error_message != "":
                final_prompt += "\n\nYour previous response failed validation with the error message: " + error_message + "\n"
                final_prompt += "Do not repeat the same mistake and try again."

            response = self._generate_content(
                model=model_name,
                contents=final_prompt,
                config={
                    "response_mime_type": "application/json",
                    "response_json_schema": schema,
                },
            )
            if "429 RESOURCE_EXHAUSTED" in response.text:
                if count_429 < MAX_ATTEMPTS:
                    count_429 += 1
                    time.sleep(DEFAULT_LLM_DELAY * (count_429 + 1))
                    error_message = response.text+"...A fixed delay has been applied before the next attempt."
                    continue
                else:
                    break
            
            data = json.loads(response.text)
            data["_id"] = data.pop("id", data.get("_id", ""))
            data["status"] = data.pop("case_status", data.get("status", ""))
            # Fill missing required fields so validation does not fail when LLM omits them
            _defaults = {
                "title": "",
                "description": "",
                "currentStatusCode": 0,
                "currentStatusDate": "",
                "filingDate": "",
                "documents": [],
                "document_urls": [],
                "keywords": [],
                "claims": [],
                "attorneys": [],
                "inventors": [],
                "applicant": "",
                "current_assignee": [],
                "other_ids": [],
                "source": default_source,
            }
            for key, default in _defaults.items():
                if key not in data or data[key] is None:
                    data[key] = default
            class_data = LiveSearchResults.model_validate(data)
            merged, merge_error_message = finalData.merge_with_existing(class_data)
            print(f"LOG: Extracting patent metadata try {count}... Merged with existing data: {merged}\n\tMessage:{merge_error_message}")
            validated, e_message = finalData.validate_metadata()

            if not validated:
                count += 1
                error_message = e_message
                if count >= MAX_ATTEMPTS:
                    break
                time.sleep(DEFAULT_LLM_DELAY)
                continue
            else:
                break
        validated, e_message = finalData.validate_metadata()
        if not validated:
            error_message = e_message
            raise Exception(f"Patent_Metadata_Error: Failed to extract patent metadata after {MAX_ATTEMPTS} attempts.\n\t{e_message}")
        return finalData

    def extract_claims(
        self, 
        patent_content:str, 
        model_name:str = 'gemini-2.5-flash',
        count:int = 0,
        error_message:str = ""
        ):
        if count >= MAX_ATTEMPTS:
            raise Exception(f"Claims_Isolation_Error: Failed to extract claims after {MAX_ATTEMPTS} attempts.\n\t{error_message}")
        final_prompt = CLAIM_ISOLATOR.replace("<ISOLATED_CLAIMS_RETURN_FORMAT>", IsolatedClaims.get_isolated_claims_description())
        final_prompt = final_prompt + "\nHere's the content : \n" + str(patent_content)
        if error_message != "":
            final_prompt += "\n\nYour previous response failed validation with the error message: " + error_message + "\n"
            final_prompt += "Do not repeat the same mistake and try again."

        schema = _strip_unsupported_schema_keys(_schema_without_defs(IsolatedClaims.model_json_schema()))
        response = self._generate_content(
            model=model_name,
            contents=final_prompt,
            config={
                "response_mime_type": "application/json",
                "response_json_schema": schema,
            },
        )
        wrapper = IsolatedClaims.model_validate_json(response.text)
        validated, error_message = wrapper.verify_isolated_claims()
        if not validated:
            if count >= MAX_ATTEMPTS:
                raise Exception(f"Claims_Isolation_Error: Failed to extract claims after {MAX_ATTEMPTS} attempts.\n\t{error_message}")
            time.sleep(DEFAULT_LLM_DELAY)
            return self.extract_claims(
                patent_content=patent_content,
                model_name=model_name,
                count=count + 1,
                error_message=error_message
            )
        return wrapper

    def extract_documented_claims(
        self,
        patent_content: str,
        model_name: str = 'gemini-2.5-flash',
        count:int = 0,
        error_message:str = ""
    ):
        """Extract numbered documented claims only (for live-search infringement candidates)."""
        if count >= MAX_ATTEMPTS:
            raise Exception(f"Documented_Claims_Isolation_Error: Failed to extract documented claims after {MAX_ATTEMPTS} attempts.\n\t{error_message}")
        final_prompt = (
            DOCUMENTED_CLAIMS_ISOLATOR
            + "\nHere's the content:\n"
            + str(patent_content)
        )
        if error_message != "":
            final_prompt += "\n\nYour previous response failed validation with the error message: " + error_message + "\n"
            final_prompt += "Do not repeat the same mistake and try again."
        schema = _strip_unsupported_schema_keys(
            _schema_without_defs(DocumentedClaims.model_json_schema())
        )
        response = self._generate_content(
            model=model_name,
            contents=final_prompt,
            config={
                "response_mime_type": "application/json",
                "response_json_schema": schema,
            },
        )
        wrapper = DocumentedClaims.model_validate_json(response.text)
        validated, error_message = wrapper.verify_documented_claims()
        if not validated:
            if count >= MAX_ATTEMPTS:
                raise Exception(f"Documented_Claims_Isolation_Error: Failed to extract documented claims after {MAX_ATTEMPTS} attempts.\n\t{error_message}")
            time.sleep(DEFAULT_LLM_DELAY)
            return self.extract_documented_claims(
                patent_content=patent_content,
                model_name=model_name,
                count=count + 1,
                error_message=error_message
            )
        return wrapper

    def analyze_infringements(
        self, 
        reference_claims:list[str], 
        infringing_claims:list[str], 
        context:str,
        model_name:str = 'gemini-2.5-flash',
        count:int = 0,
        error_message:str = ""
        ):
        if count >= MAX_ATTEMPTS:
            raise Exception(f"Infringement_Analysis_Error: Failed to analyze infringements after {MAX_ATTEMPTS} attempts.\n\t{error_message}")
        final_prompt = INFRINGEMENT_ANALYZER.replace("<reference_claims_replacement>", "\n".join(reference_claims))
        final_prompt = final_prompt.replace("<infringing_claims_replacement>", "\n".join(infringing_claims))
        final_prompt = final_prompt.replace("<context_of_reference_claims_replacement>", context)
        if error_message != "":
            final_prompt += "\n\nYour previous response failed validation with the error message: " + error_message + "\n"
            final_prompt += "Do not repeat the same mistake and try again."

        schema = _strip_unsupported_schema_keys(_schema_without_defs(InfringementAnalysis.model_json_schema()))
        response = self._generate_content(
            model=model_name,
            contents=final_prompt,
            config={
                "response_mime_type": "application/json",
                "response_json_schema": schema,
            },
        )

        wrapper = InfringementAnalysis.model_validate_json(response.text)
        validated, error_message = wrapper.validate_infringement_analysis()
        if not validated:
            if count >= MAX_ATTEMPTS:
                raise Exception(f"Infringement_Analysis_Error: Failed to analyze infringements after {MAX_ATTEMPTS} attempts.\n\t{error_message}")
            time.sleep(DEFAULT_LLM_DELAY)
            return self.analyze_infringements(
                reference_claims=reference_claims, 
                infringing_claims=infringing_claims, 
                context=context,
                model_name=model_name,
                count=count + 1,
                error_message=error_message
            )
        return wrapper

    def get_search_string(
        self, 
        keywords: list[str], 
        owners: list[str], 
        search_limitations: dict,
        model_name:str = 'gemini-2.5-flash',
        ):
        
        companies = search_limitations.get('companies', [])
        websites = search_limitations.get('urls', [])
        priority_sources = search_limitations.get('priority_target_sources', [])
        priority_lines = []
        for entry in priority_sources:
            if isinstance(entry, dict):
                title = entry.get('title', '')
                url = entry.get('url', '')
                if title or url:
                    priority_lines.append(f"- {title}: {url}".strip())
            elif isinstance(entry, str) and entry.strip():
                priority_lines.append(f"- {entry.strip()}")
        if not priority_lines and websites:
            priority_lines = [f"- {url}" for url in websites if isinstance(url, str) and url.strip()]
        final_prompt = SEARCH_STRING_GENERATOR.replace("<keywords_replacement>", "\n".join(keywords))
        final_prompt = final_prompt.replace("<owners_replacement>", "\n".join(owners))
        final_prompt = final_prompt.replace("<search_limitations_companies>", "\n".join(companies))
        final_prompt = final_prompt.replace("<search_limitations_websites>", "\n".join(websites))
        final_prompt = final_prompt.replace(
            "<priority_target_sources_replacement>",
            "\n".join(priority_lines) if priority_lines else "(none specified)",
        )
        response = self._generate_content(
            model=model_name,
            contents=final_prompt,
        )
        return response.text
    
    def perform_google_search(
        self, 
        search_string: str,
        max_results: int = 30,
        priority_target_sources: list | None = None,
        model_name:str = 'gemini-2.5-flash',
        count:int = 0,
        error_message:str = "",
        previous_errors=None,
        ):
        if count >= MAX_ATTEMPTS:
            raise Exception(f"Google_Search_Error: Failed to perform Google search after {MAX_ATTEMPTS} attempts.\n\t{error_message}")
        priority_lines = []
        for entry in priority_target_sources or []:
            if isinstance(entry, dict):
                title = entry.get('title', '')
                url = entry.get('url', '')
                if title or url:
                    priority_lines.append(f"- {title}: {url}".strip())
            elif isinstance(entry, str) and entry.strip():
                priority_lines.append(f"- {entry.strip()}")
        final_prompt = build_perform_google_search_prompt(previous_errors)
        final_prompt = final_prompt.replace("<search_string_replacement>", search_string)
        final_prompt = final_prompt.replace("<max_results_replacement>", str(max_results))
        final_prompt = final_prompt.replace(
            "<priority_target_sources_replacement>",
            "\n".join(priority_lines) if priority_lines else "(none specified)",
        )
        if error_message != "":
            final_prompt += "\n\nYour previous response failed validation with the error message: " + error_message + "\n"
            final_prompt += "Do not repeat the same mistake and try again."

        try:
            results = self._grounded_google_search_results(
                final_prompt=final_prompt,
                model_name=model_name,
                max_results=max_results,
            )
            wrapper = GoogleSearchResultsList(results=results)
            validated, error_message = wrapper.validate_google_search_results_list()
            if not validated:
                raise ValueError(error_message)
            return wrapper.results
        except Exception as e:
            error_message = str(e)
            if count >= MAX_ATTEMPTS:
                raise Exception(
                    f"Google_Search_Error: Failed to perform Google search after "
                    f"{MAX_ATTEMPTS} attempts.\n\t{error_message}"
                )
            time.sleep(DEFAULT_LLM_DELAY)
            return self.perform_google_search(
                search_string=search_string,
                max_results=max_results,
                priority_target_sources=priority_target_sources,
                model_name=model_name,
                count=count + 1,
                error_message=error_message,
                previous_errors=previous_errors,
            )

    def perform_google_search_from_claims(
        self,
        product_name: str,
        reference_claims: list[str],
        owners: list[str] | None = None,
        search_limitations: dict | None = None,
        max_results: int = 30,
        model_name: str = 'gemini-2.5-flash',
        count: int = 0,
        error_message: str = "",
        previous_errors=None,
    ):
        """
        Grounded product URL search.

        ``reference_claims`` should be claim *feature* bullets when available
        (callers extract features via extract_product_search_features).
        """
        if count >= MAX_ATTEMPTS:
            raise Exception(
                f"Google_Search_Error: Failed to perform Google search after {MAX_ATTEMPTS} attempts.\n\t{error_message}"
            )
        limitations = search_limitations or {}
        # Prefer bulleted feature lines for grounded product search.
        feature_lines = []
        for claim in reference_claims or []:
            if not isinstance(claim, str):
                continue
            text = claim.strip()
            if not text:
                continue
            if not text.startswith("-"):
                text = f"- {text}"
            feature_lines.append(text)
        claims_text = "\n".join(feature_lines)
        if not claims_text:
            return []

        companies = limitations.get("companies", [])
        websites = limitations.get("urls", [])
        priority_sources = limitations.get("priority_target_sources", [])
        priority_lines = []
        for entry in priority_sources:
            if isinstance(entry, dict):
                title = entry.get("title", "")
                url = entry.get("url", "")
                if title or url:
                    priority_lines.append(f"- {title}: {url}".strip())
            elif isinstance(entry, str) and entry.strip():
                priority_lines.append(f"- {entry.strip()}")
        if not priority_lines and websites:
            priority_lines = [
                f"- {url}" for url in websites if isinstance(url, str) and url.strip()
            ]

        final_prompt = build_perform_google_search_from_claims_prompt(previous_errors)
        final_prompt = final_prompt.replace(
            "<reference_claims_replacement>", claims_text
        )
        final_prompt = final_prompt.replace(
            "<product_name_replacement>", product_name
            )
        final_prompt = final_prompt.replace(
            "<owners_replacement>",
            "\n".join(owners or []) or "(none specified)",
        )
        final_prompt = final_prompt.replace(
            "<search_limitations_companies>",
            "\n".join(companies) if companies else "(none specified)",
        )
        final_prompt = final_prompt.replace(
            "<search_limitations_websites>",
            "\n".join(websites) if websites else "(none specified)",
        )
        final_prompt = final_prompt.replace(
            "<priority_target_sources_replacement>",
            "\n".join(priority_lines) if priority_lines else "(none specified)",
        )
        final_prompt = final_prompt.replace("<max_results_replacement>", str(max_results))
        if error_message != "":
            final_prompt += (
                "\n\nYour previous response failed validation with the error message: "
                + error_message
                + "\n"
            )
            final_prompt += "Do not repeat the same mistake and try again."

        try:
            results = self._grounded_google_search_results(
                final_prompt=final_prompt,
                model_name=model_name,
                max_results=max_results,
            )
            wrapper = GoogleSearchResultsList(results=results)
            validated, error_message = wrapper.validate_google_search_results_list()
            if not validated:
                raise ValueError(error_message)
            return wrapper.results
        except Exception as e:
            error_message = str(e)
            if count >= MAX_ATTEMPTS:
                raise Exception(
                    f"Google_Search_Error: Failed to perform Google search after "
                    f"{MAX_ATTEMPTS} attempts.\n\t{error_message}"
                )
            time.sleep(DEFAULT_LLM_DELAY)
            return self.perform_google_search_from_claims(
                product_name=product_name,
                reference_claims=reference_claims,
                owners=owners,
                search_limitations=search_limitations,
                max_results=max_results,
                model_name=model_name,
                count=count + 1,
                error_message=error_message,
                previous_errors=previous_errors,
            )

    def isolate_product_target_sources(
        self,
        reference_claims: list[str],
        catalog: ProductTargetSources | None = None,
        model_name: str = 'gemini-2.5-flash',
        count: int = 0,
        error_message: str = "",
    ) -> ProductTargetSources:
        if count >= MAX_ATTEMPTS:
            raise Exception(
                f"Isolate_Product_Target_Sources_Error: Failed after {MAX_ATTEMPTS} attempts.\n\t{error_message}"
            )
        catalog = catalog or ProductTargetSources.default_catalog()
        claims_text = "\n".join(
            claim.strip() for claim in (reference_claims or []) if isinstance(claim, str) and claim.strip()
        )
        if not claims_text:
            return catalog.filter_reachable()

        available_lines = [
            f"- {source.title} | {source.url} | scope={', '.join(source.scope or [])}"
            for source in catalog.target_sources
        ]
        final_prompt = ISOLATE_TARGET_SOURCES.replace("<reference_claims_replacement>", claims_text)
        final_prompt = final_prompt.replace(
            "<target_source_structure_replacement>",
            "\n".join(available_lines),
        )
        final_prompt = final_prompt.replace(
            "<response_structure_replacement>",
            ProductTargetSources.get_description(),
        )
        if error_message:
            final_prompt += (
                "\n\nYour previous response failed validation with the error message: "
                + error_message
                + "\nDo not repeat the same mistake and try again."
            )

        response = self._generate_content(
            model=model_name,
            contents=final_prompt,
            config={
                "response_mime_type": "application/json",
                "response_json_schema": ProductTargetSources.model_json_schema(),
            },
        )
        isolated = ProductTargetSources.model_validate_json(response.text)
        schema_ok, schema_err = isolated.validate_against_catalog(catalog)
        if not schema_ok:
            time.sleep(DEFAULT_LLM_DELAY)
            return self.isolate_product_target_sources(
                reference_claims=reference_claims,
                catalog=catalog,
                model_name=model_name,
                count=count + 1,
                error_message=schema_err,
            )

        reachable = isolated.filter_reachable()
        if not reachable.target_sources:
            time.sleep(DEFAULT_LLM_DELAY)
            return self.isolate_product_target_sources(
                reference_claims=reference_claims,
                catalog=catalog,
                model_name=model_name,
                count=count + 1,
                error_message="No selected target sources passed URL validation",
            )
        return reachable

    def generate_product_retail_search_params(
        self,
        product_name: str,
        keywords: list[str],
        reference_claims: list[str],
        search_limitations: dict | None = None,
        model_name: str = 'gemini-2.5-flash',
        count: int = 0,
        error_message: str = "",
    ) -> ProductRetailSearchParams:
        if count >= MAX_ATTEMPTS:
            raise Exception(
                f"Generate_Retail_Search_Params_Error: Failed after {MAX_ATTEMPTS} attempts.\n\t{error_message}"
            )

        search_limitations = search_limitations or {}
        claims_text = "\n".join(
            claim.strip()
            for claim in (reference_claims or [])
            if isinstance(claim, str) and claim.strip()
        )
        keywords_text = "\n".join(
            keyword.strip()
            for keyword in (keywords or [])
            if isinstance(keyword, str) and keyword.strip()
        ) or "(none)"
        companies = search_limitations.get("companies") or []
        if not isinstance(companies, list):
            companies = [companies] if companies else []
        companies_text = "\n".join(
            str(company).strip() for company in companies if str(company).strip()
        ) or "(none)"

        candidate_urls: list[str] = []
        for url in (search_limitations.get("urls") or []):
            if isinstance(url, str) and url.strip():
                candidate_urls.append(url.strip())
        for source in ProductTargetSources.default_catalog().target_sources:
            if source.url and source.url.strip():
                candidate_urls.append(source.url.strip())
        # Preserve order while deduping
        candidate_urls = list(dict.fromkeys(candidate_urls))
        candidate_sites_text = "\n".join(f"- {url}" for url in candidate_urls) or "(none)"

        final_prompt = GENERATE_RETAIL_SEARCH_PARAMS.replace(
            "<product_name_replacement>",
            (product_name or "").strip() or "(untitled)",
        )
        final_prompt = final_prompt.replace("<keywords_replacement>", keywords_text)
        final_prompt = final_prompt.replace(
            "<reference_claims_replacement>",
            claims_text or "(none)",
        )
        final_prompt = final_prompt.replace("<companies_replacement>", companies_text)
        final_prompt = final_prompt.replace("<candidate_sites_replacement>", candidate_sites_text)
        final_prompt = final_prompt.replace(
            "<response_structure_replacement>",
            ProductRetailSearchParams.get_description(),
        )
        if error_message:
            final_prompt += (
                "\n\nYour previous response failed validation with the error message: "
                + error_message
                + "\nDo not repeat the same mistake and try again."
            )

        response = self._generate_content(
            model=model_name,
            contents=final_prompt,
            config={
                "response_mime_type": "application/json",
                "response_json_schema": ProductRetailSearchParams.model_json_schema(),
            },
        )
        wrapper = ProductRetailSearchParams.model_validate_json(response.text)
        validated, validation_error = wrapper.validate_product_retail_search_params()
        if not validated:
            time.sleep(DEFAULT_LLM_DELAY)
            return self.generate_product_retail_search_params(
                product_name=product_name,
                keywords=keywords,
                reference_claims=reference_claims,
                search_limitations=search_limitations,
                model_name=model_name,
                count=count + 1,
                error_message=validation_error,
            )
        return wrapper

    def regenerate_product_search_strategy(
        self,
        product_name: str,
        reference_claims: list[str],
        search_limitations: dict | None = None,
        previous_errors=None,
        success_urls: list[str] | None = None,
        model_name: str = 'gemini-2.5-flash',
        count: int = 0,
        error_message: str = "",
    ) -> ProductRetailSearchParam:
        """
        Rebuild one retail search strategy for the next discovery outer round.

        Uses failed URL/reason feedback (and any successes) so the next outer
        round searches with a different title/keywords/sites angle.
        """
        if count >= MAX_ATTEMPTS:
            raise Exception(
                f"Regenerate_Product_Search_Strategy_Error: Failed after "
                f"{MAX_ATTEMPTS} attempts.\n\t{error_message}"
            )

        search_limitations = search_limitations or {}
        claims_text = "\n".join(
            claim.strip()
            for claim in (reference_claims or [])
            if isinstance(claim, str) and claim.strip()
        ) or "(none)"
        companies = search_limitations.get("companies") or []
        if not isinstance(companies, list):
            companies = [companies] if companies else []
        companies_text = "\n".join(
            str(company).strip() for company in companies if str(company).strip()
        ) or "(none)"
        websites = search_limitations.get("urls") or []
        if not isinstance(websites, list):
            websites = [websites] if websites else []
        websites_text = "\n".join(
            str(url).strip() for url in websites if str(url).strip()
        ) or "(none)"
        success_lines = "\n".join(
            f"- {url.strip()}"
            for url in (success_urls or [])
            if isinstance(url, str) and url.strip()
        ) or "(none)"

        final_prompt = REGENERATE_PRODUCT_SEARCH_STRATEGY.replace(
            "<product_name_replacement>",
            (product_name or "").strip() or "(untitled)",
        )
        final_prompt = final_prompt.replace(
            "<reference_claims_replacement>", claims_text
        )
        final_prompt = final_prompt.replace(
            "<companies_replacement>", companies_text
        )
        final_prompt = final_prompt.replace(
            "<websites_replacement>", websites_text
        )
        final_prompt = final_prompt.replace(
            "<success_urls_replacement>", success_lines
        )
        final_prompt = final_prompt.replace(
            "<failed_urls_replacement>",
            format_previous_error_urls_for_prompt(previous_errors),
        )
        final_prompt = final_prompt.replace(
            "<response_structure_replacement>",
            ProductRetailSearchParam.get_description(),
        )
        if error_message:
            final_prompt += (
                "\n\nYour previous response failed validation with the error message: "
                + error_message
                + "\nDo not repeat the same mistake and try again."
            )

        response = self._generate_content(
            model=model_name,
            contents=final_prompt,
            config={
                "response_mime_type": "application/json",
                "response_json_schema": ProductRetailSearchParam.model_json_schema(),
            },
        )
        param = ProductRetailSearchParam.model_validate_json(response.text)
        validated, validation_error = param.validate_product_retail_search_param()
        if not validated:
            time.sleep(DEFAULT_LLM_DELAY)
            return self.regenerate_product_search_strategy(
                product_name=product_name,
                reference_claims=reference_claims,
                search_limitations=search_limitations,
                previous_errors=previous_errors,
                success_urls=success_urls,
                model_name=model_name,
                count=count + 1,
                error_message=validation_error,
            )
        return param

    def get_product_details(
        self, 
        product_content: str, 
        model_name:str = 'gemini-2.5-flash',
        count:int = 0,
        error_message:str = ""
        ):
        if count >= MAX_ATTEMPTS:
            raise Exception(f"Product_Details_Extraction_Error: Failed to extract product details after {MAX_ATTEMPTS} attempts.\n\t{error_message}")
        final_prompt = PRODUCT_DETAILS_EXTRACTOR + "\nHere's the content : \n" + product_content
        if error_message != "":
            final_prompt += "\n\nYour previous response failed validation with the error message: " + error_message + "\n"
            final_prompt += "Do not repeat the same mistake and try again."

        response = self._generate_content(
            model=model_name,
            contents=final_prompt,
            config={
                "response_mime_type": "application/json",
                "response_json_schema": InfringingProductDetail.model_json_schema(),
            },
        )
        wrapper = InfringingProductDetail.model_validate_json(response.text)
        validated, error_message = wrapper.validate_infringing_product_detail()
        if not validated:
            if count >= MAX_ATTEMPTS:
                raise Exception(f"Product_Details_Extraction_Error: Failed to extract product details after {MAX_ATTEMPTS} attempts.\n\t{error_message}")
            time.sleep(DEFAULT_LLM_DELAY)
            return self.get_product_details(
                product_content=product_content,
                model_name=model_name,
                count=count + 1,
                error_message=error_message
            )
        return wrapper

    def get_patent_sources(
        self, 
        patent_ids: list[str], 
        model_name:str = 'gemini-2.5-flash',
        count:int = 0,
        error_message:str = ""
        ):
        if count >= MAX_ATTEMPTS:
            raise Exception(f"Patent_Sources_Error: Failed to extract patent sources after {MAX_ATTEMPTS} attempts.\n\t{error_message}")
        final_prompt = SOURCE_LISTER.replace('<ids_replacement>', '\n'.join(patent_ids))
        if error_message != "":
            final_prompt += "\n\nYour previous response failed validation with the error message: " + error_message + "\n"
            final_prompt += "Do not repeat the same mistake and try again."

        response = self._generate_content(
            model=model_name,
            contents=final_prompt,
            config={
                "response_mime_type": "application/json",
                "response_json_schema": PatentSourceList.model_json_schema(),
            },
        )
        wrapper = PatentSourceList.model_validate_json(response.text)
        validated, error_message = wrapper.validate_patent_source_list()
        if not validated:
            if count >= MAX_ATTEMPTS:
                raise Exception(f"Patent_Sources_Error: Failed to extract patent sources after {MAX_ATTEMPTS} attempts.\n\t{error_message}")
            time.sleep(DEFAULT_LLM_DELAY)
            return self.get_patent_sources(
                patent_ids=patent_ids,
                model_name=model_name,
                count=count + 1,
                error_message=error_message
            )
        return wrapper

    def analyze_product_infringements(
            self,
            reference_claims: list[str],
            infringing_claims: list[str],
            ref_claim_indices: list[int] | None = None,
            ref_claim_flag: str = "market",
            model_name: str = 'gemini-2.5-flash',
            count: int = 0,
            error_message: str = ""
        ):
        if count >= MAX_ATTEMPTS:
            raise Exception(f"Product_InfringementAnalysis_Error: Failed to analyze product infringements after {MAX_ATTEMPTS} attempts.\n\t{error_message}")
        flag = str(ref_claim_flag or "market").strip().lower()
        if flag not in ("market", "original"):
            flag = "market"
        indices = list(ref_claim_indices) if ref_claim_indices is not None else list(range(len(reference_claims or [])))
        if len(indices) != len(reference_claims or []):
            indices = list(range(len(reference_claims or [])))
        tagged_refs = [
            f"[index={indices[i]}] {text}"
            for i, text in enumerate(reference_claims or [])
        ]
        final_prompt = PRODUCT_INFRINGEMENT_ANALYZER.replace(
            "<reference_claims_replacement>", "\n".join(tagged_refs)
        )
        final_prompt = final_prompt.replace(
            "<infringing_claims_replacement>", "\n".join(infringing_claims or [])
        )
        final_prompt = final_prompt.replace("<ref_claim_flag_replacement>", flag)
        if error_message != "":
            final_prompt += "\n\nYour previous response failed validation with the error message: " + error_message + "\n"
            final_prompt += "Do not repeat the same mistake and try again."

        response = self._generate_content(
            model=model_name,
            contents=final_prompt,
            config={
                "response_mime_type": "application/json",
                "response_json_schema": ProductSimilarityClaimList.model_json_schema(),
            },
        )
        wrapper = ProductSimilarityClaimList.model_validate_json(response.text)
        allowed = {int(i) for i in indices}
        for item in wrapper.items:
            item.ref_claim_flag = flag
            try:
                item.ref_claim_index = int(item.ref_claim_index)
            except (TypeError, ValueError):
                pass
        validated, error_message = wrapper.validate_product_similarity_claim_list()
        if validated:
            for index, item in enumerate(wrapper.items):
                if int(item.ref_claim_index) not in allowed:
                    validated = False
                    error_message = (
                        f"For claim item {index + 1}: ref_claim_index "
                        f"{item.ref_claim_index} is not in the provided reference indices {sorted(allowed)}"
                    )
                    break
        if not validated:
            if count >= MAX_ATTEMPTS:
                raise Exception(f"Product_InfringementAnalysis_Error: Failed to analyze product infringements after {MAX_ATTEMPTS} attempts.\n\t{error_message}")
            time.sleep(DEFAULT_LLM_DELAY)
            return self.analyze_product_infringements(
                reference_claims=reference_claims,
                infringing_claims=infringing_claims,
                ref_claim_indices=indices,
                ref_claim_flag=flag,
                model_name=model_name,
                count=count + 1,
                error_message=error_message
            )
        return wrapper.items

    def extract_claim_features(
        self,
        claim_text: str,
        model_name: str = "gemini-2.5-flash",
        count: int = 0,
        error_message: str = "",
    ) -> list[str]:
        """Split one patent claim into constituent features (AI-only)."""
        if count >= MAX_ATTEMPTS:
            raise Exception(
                "Claim_FeatureExtraction_Error: Failed to extract claim features "
                f"after {MAX_ATTEMPTS} attempts.\n\t{error_message}"
            )
        text = (claim_text or "").strip()
        if not text:
            raise Exception("Claim_FeatureExtraction_Error: claim text is empty")

        final_prompt = CLAIM_FEATURE_EXTRACTOR.replace("<claim_replacement>", text)
        if error_message:
            final_prompt += (
                "\n\nYour previous response failed validation with the error message: "
                + error_message
                + "\nDo not repeat the same mistake and try again."
            )

        response = self._generate_content(
            model=model_name,
            contents=final_prompt,
            config={
                "response_mime_type": "application/json",
                "response_json_schema": ClaimFeatureList.model_json_schema(),
            },
        )
        wrapper = ClaimFeatureList.model_validate_json(response.text)
        validated, error_message = wrapper.validate_claim_feature_list()
        if not validated:
            time.sleep(DEFAULT_LLM_DELAY)
            return self.extract_claim_features(
                claim_text=text,
                model_name=model_name,
                count=count + 1,
                error_message=error_message,
            )
        return list(wrapper.features)

    def analyze_claim_features_vs_infringing_claim(
        self,
        *,
        ref_claim_index: int,
        features: list[str],
        infringing_claim: str,
        product_id: str,
        model_name: str = "gemini-2.5-flash",
        count: int = 0,
        error_message: str = "",
        features_subset: list[str] | None = None,
    ) -> list:
        """
        Evaluate features from patent claim i against one infringing claim j.

        When ``features_subset`` is set (batch retry), only those features are
        sent to the model; otherwise all ``features`` are evaluated.
        """
        if count >= MAX_ATTEMPTS:
            raise Exception(
                "Claim_FeatureInfringement_Error: Failed to analyze features "
                f"after {MAX_ATTEMPTS} attempts.\n\t{error_message}"
            )
        feature_list = [
            f.strip()
            for f in (features_subset if features_subset is not None else features or [])
            if isinstance(f, str) and f.strip()
        ]
        inf_text = (infringing_claim or "").strip()
        pid = str(product_id or "").strip()
        if not feature_list:
            raise Exception("Claim_FeatureInfringement_Error: features list is empty")
        if not inf_text:
            raise Exception("Claim_FeatureInfringement_Error: infringing claim is empty")
        if not pid:
            raise Exception("Claim_FeatureInfringement_Error: product_id is empty")

        try:
            idx = int(ref_claim_index)
        except (TypeError, ValueError):
            raise Exception(
                "Claim_FeatureInfringement_Error: ref_claim_index must be an integer"
            )

        features_block = "\n".join(f"- {f}" for f in feature_list)
        final_prompt = CLAIM_FEATURE_INFRINGEMENT_ANALYZER.replace(
            "<ref_claim_index_replacement>", str(idx)
        )
        final_prompt = final_prompt.replace("<features_replacement>", features_block)
        final_prompt = final_prompt.replace("<infringing_claim_replacement>", inf_text)
        final_prompt = final_prompt.replace("<product_id_replacement>", pid)
        if error_message:
            final_prompt += (
                "\n\nYour previous response failed validation with the error message: "
                + error_message
                + "\nDo not repeat the same mistake and try again."
            )

        response = self._generate_content(
            model=model_name,
            contents=final_prompt,
            config={
                "response_mime_type": "application/json",
                "response_json_schema": FeatureInfringementRowList.model_json_schema(),
            },
        )
        wrapper = FeatureInfringementRowList.model_validate_json(response.text)
        validated, error_message = wrapper.validate_feature_infringement_row_list()
        if not validated:
            time.sleep(DEFAULT_LLM_DELAY)
            return self.analyze_claim_features_vs_infringing_claim(
                ref_claim_index=idx,
                features=features,
                infringing_claim=inf_text,
                product_id=pid,
                model_name=model_name,
                count=count + 1,
                error_message=error_message,
                features_subset=feature_list,
            )
        return list(wrapper.items)