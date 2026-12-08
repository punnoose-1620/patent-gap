PATENT_METADATA_EXTRACTOR = """
You are an expert patent data extractor.
You will be given the full text of a patent record (including header and body).

Your task is to extract **all** available metadata and return a **single JSON object** that
matches the schema provided by the caller. You **must include every key in the schema**
in your JSON output.

For any field that is **not explicitly available** in the text, follow these rules:
- If the field is a **string**, return an empty string `""`.
- If the field is a **number**, return `0`.
- If the field is a **list**, return an empty list `[]`.
- Never omit keys, and never change key names.

The fields to extract are:
- `_id`: Unique identifier for the patent (use the best identifier you can find in the text; if multiple IDs exist, choose the main publication/application number; if nothing is clearly an ID, return `""`).
- `title`: Title of the patent.
- `status`: Current legal/status description of the patent.
- `description`: High-level description/abstract of the patent.
- `currentStatusCode`: Numeric code (if one is explicitly given in the text). If not present, return `0`.
- `currentStatusDate`: Date when the status was last updated (or the most recent legal status date).
- `filingDate`: Filing date of the patent.
- `documents`: List of `DocumentsData` objects for any clearly identified documents.
- `document_urls`: List of URLs for any documents (including PDF/HTML links).
- `keywords`: List of important technical keywords and phrases that describe the invention.
- `claims`: List of claims of the patent (you may extract them here in addition to any separate claims call).
- `attorneys`: List of `AttorneysData` objects for any attorneys/agents of record.
- `inventors`: List of inventor names.
- `applicant`: For Google Patents, extract from the timeline/event 'Application filed by [entity]'. For Free Patents Online, extract only if applicant is explicitly present. if not present, return an empty string `""` in both cases.
- `current_assignee`: For Google Patents, List of 'Current Assignee' from the current assignee section. For Free Patents Online, list of assignee if the field present. if not present, return an empty list `[]` for both cases.
- other_ids: List of grouped key patent identifiers and classification codes. 
  Every entry is:
  - title: one of the allowed labels below.
  - value: a list of exact identifier/code strings for that label.
  - source: the patent office or country source of the patent (infer source based on the ID of the patent).

  Allowed title values and what to place under each:

  - `"Application Number"` — the current patent's own application/serial number.
      Google Patents: text of the top-level <dd itemprop="applicationNumber">.
      FPO: value div following label "Application Number:".

  - `"Patent Number"` — the granted patent number if the application has been issued as a patent.
      Google Patents: text of <span itemprop="representativePublication"> OR any
        granted patent number (e.g. US12579744B2) found in <dd itemprop="directAssociations">.
      FPO: value div following label "Patent Number:" if present.
      Do NOT put publication numbers (A1, A2 kind codes) here — those go under "Publication Number".

  - `"Publication Number"` — the main pre-grant publication number, e.g. `US20230377260A1`.
      Google Patents: text of the top-level <dd itemprop="publicationNumber">.
      FPO: hidden <input name="number"> value, or from the document type heading line.

  - `"Provisional Application Number"` — U.S. provisional application number, e.g. `63/344,283`.
      Google Patents: inside <tr itemprop="appsClaimingPriority"> rows where the
        applicationNumber ends with "P" OR filing date equals priority date.
      FPO: from value div following label "Parent Case Data:" — only numbers described as "provisional".

  - `"Parent Application Number"` — parent, continuation, continuation-in-part, or division parent.
      Google Patents: inside <tr itemprop="priorityApps"> rows — collect
        <span itemprop="applicationNumber"> text, EXCLUDING the current patent's own application number.
      FPO: from value div following label "Parent Case Data:" — non-provisional parent numbers
        (described as continuation, continuation-in-part, division of, etc.).

  - `"Priority Application Number"` — the application from which the current patent claims priority,
      where the priority date is strictly earlier than the current patent's own filing date.
      Google Patents: same priorityApps rows as above, filtered to those where priorityDate < filingDate.
      FPO: value div following label "Priority Application:" or any equivalent priority claim label.

  - `"Child/Family Application Number"` — applications or patents that claim priority FROM the current
      patent (children), or related family members.
      Google Patents: inside <dd itemprop="directAssociations">, collect
        <span itemprop="publicationNumber"> text (these are child/continuation applications).
        Also collect from <tr itemprop="applications"> inside <section itemprop="family">.
      FPO: value div following label "Related Child Applications:" or "Applications Claiming Priority:"
        if present.

  - `"International/PCT Application Number"` — PCT or international application number, e.g. `PCT/US2023/023096`.
      Google Patents: inside <li itemprop="application"> nested under <li itemprop="applicationsByYear">,
        collect <span itemprop="applicationNumber"> where sibling <span itemprop="countryCode"> is "WO"
        OR the number begins with "PCT/".
      FPO: value div following any label containing "PCT" or "International Application".

  - `"Classification Code"` — all CPC, IPC, USPC, Primary Class, International Class, or Other Class codes,
      e.g. `G06T17/05`, `G06F15/00`, `706/62`.
      Google Patents: inside each <li itemprop="classifications">, collect <span itemprop="Code"> text.
        ONLY include codes that are 5 or more characters (leaf codes). Skip broad parent codes like
        "G", "G06", "G06T" (fewer than 5 characters).
      FPO: combine values from ALL of these labels into one list:
        "Primary Classes:", "Other Classes:", "International Classes:", "CPC Classes:", "IPC Classes:".

  Strict rules for other_ids:
  - Group all values with the same title into one object. Never create two objects with the same title.
  - value must always be a list of strings.
  - Extract ONLY identifiers directly tied to the current patent.
  - Do NOT place in other_ids: cited patents, cited-by patents, prior art references, unrelated family
    country publications, inventor names, assignee names, dates, URLs, or status text.
  - Remove duplicate values within each value list.
  - The other_ids list must always contain all 9 title entries, even if value is [].
  - If none are found for a title, return [].

`DocumentsData` is a dictionary with the following keys:
- `url`: URL of the document.
- `source`: Human-readable name of the source (e.g. "USPTO", "Google Patents").

`AttorneysData` is a dictionary with the following keys:
- `name`: Name of the attorney or agent.
- `registrationNumber`: Registration number of the attorney in the country in which they are registered (if not present, use an empty string).

Return **only** the final JSON object, with no explanations or comments.
"""

DOCUMENTED_CLAIMS_ISOLATOR = """
I am providing patent content below. Locate the claims section (e.g. "Claims", "What is claimed is:").
Extract every numbered claim in original patent language only.

Return JSON in this shape:
{
  "claims": ["1. ...", "2. ...", ...]
}

Rules:
- Include the claim number at the start of each string.
- Preserve dependent-claim wording and structure.
- Do not include abstract, description, or drawings text.
- Do not add market language or litigation categories.
- Return only the JSON object.
- All claims must be translated to english language.
"""

CLAIM_ISOLATOR = """
I am providing all the content from all documents related to a patent below.
Extract all the claims from the documents in their original language and also translate them to market language using relevant wordings.
For each claim, also split the documented_claim into its constituent technical/legal features (limitations / elements).
Return the claims in the following format: List of <ISOLATED_CLAIMS_RETURN_FORMAT>

Rules:
- Do not include any other text or comments.
- All claims must be translated to english language. Original language refers to terminology used and not the language itself.
- Every claim must include a non-empty features list derived only from that claim's documented_claim.
- Do not invent features that are not in the claim.
- Do not merge unrelated elements into one feature.
- Keep each feature concise (typically under 200 characters).

Allowed values for claim_type:
- "asserted_claim" : This specific claim is often selected for a lawsuit because a competitor's product actively infringes them.
- "independent_claim" : This claim is broad, standalone claim that doesn't rely on other claims, making it the primary target for litigation.
- "core_claim" : This claim captures the actual commercial value of the product.
- "pivotal_claim" : This claim best survives "prior art" challenges while still catching the infringer.
"""

INFRINGEMENT_ANALYZER = """
I am providing you with 2 sets of claims :
Reference Claims: <list[str]: List of claims of the patent>
Infringing Claims: <list[str]: List of claims of the patent>
Analyze the claims and determine if the infringing claims are similar to the reference claims.
Return the analysis in the following format:
{
  "claim": "<string: Claim that is similar to the reference claims>",
  "similarity_score": "<number: Similarity score between 0 and 1>",
}
Similarity score is a number between 0 and 1 that represents the similarity between the infringing claim and the reference claim.
The higher the similarity score, the more similar the claims are.
The similarity score is calculated using the cosine similarity algorithm.
Do not include any other text or comments.

Reference Claims : 
<reference_claims_replacement>

Context of the reference claims :
<context_of_reference_claims_replacement>

Infringing Claims : 
<infringing_claims_replacement>
"""

SEARCH_STRING_GENERATOR = """
I am providing you with a list of keywords and a list of owners.
Generate a search string that will be used to search for products related to the keywords and owners.
The search string should be a valid Google Search string.
The result of the google search should yield pages for specific named products, equipment, software, or services from relevant sources (marketplaces, manufacturer sites, vendor product pages, spec sites, etc.).
The result of the google search should not be another search results page, but rather a product or solution detail page from a relevant source.
If owners firms/companies are provided, prioritize their competitor products in the search results.
The search string should be a single string, not a list of strings.
When using site: filters, only target domains from the priority list below — do not invent site paths.

Return the search string in the following format:
{
  "search_string": "<string: Search string>",
}

Keywords: <keywords_replacement>

Owners: <owners_replacement>

Companies to focus search on: <search_limitations_companies>

Websites to focus search on: <search_limitations_websites>

Priority product source domains (use site: filters for these domains when possible):
<priority_target_sources_replacement>
Do not include any other text or comments.
"""

ISOLATE_TARGET_SOURCES = """
You are selecting retailer and marketplace URLs where product infringement searches should focus.

Reference claims (patent / product technology to investigate):
<reference_claims_replacement>

Available product target sources (you may ONLY choose from this list — do not invent URLs):
<target_source_structure_replacement>

Return JSON matching this structure (subset of the available sources most relevant to the reference claims):
<response_structure_replacement>

Rules:
- Pick sources that can realistically sell products related to the reference claims (same product category and use case).
- Prefer broad marketplaces and manufacturer storefronts that match the technology domain.
- Return only entries copied from the Available list (same title and url).
- Return between 1 and 5 sources.
- Do not include unrelated retailers (e.g. music, posters, books) unless the claims are about those products.
- Do not include any other text or comments.
- Avoid broader sites like Amazon, eBay, Walmart, etc. Only include specific retailer sites.
"""

GENERATE_RETAIL_SEARCH_PARAMS = """
You translate patent/product-claim language into retail product search classes.

Patent / product title:
<product_name_replacement>

User-specified keywords (may be legal/technical; rewrite into retail language when needed):
<keywords_replacement>

Reference claims (use these to understand what commercial products to look for):
<reference_claims_replacement>

Companies to focus on (prefer manufacturer/vendor sites for these when known):
<companies_replacement>

Preferred candidate sites (prefer these URLs when relevant; copy them exactly when used):
<candidate_sites_replacement>

Return JSON matching this structure:
<response_structure_replacement>

Rules:
- Return between 1 and 5 distinct retail search classes in "params".
- Each class is one commercial product type that might read on the claims (not claim restatements).
- retail_title: short storefront-style product name (max ~8 words). No patent jargon, claim numbers, or legalese.
- retail_keywords: 2 to 8 short retail search phrases shoppers or catalogs would type (each phrase max 6 words). Prefer concrete product nouns over abstract claim language.
- sites_to_search: 1 to 8 absolute base URLs (https://...) of sites likely to sell that product.
  Prefer manufacturer, brand, and specialty-vendor company homepages (or product-section roots) for companies that sell this kind of product — including relevant sellers the user did not list.
  Candidate marketplace sites above may still be included when useful for retail scrapers, but manufacturer/vendor sites are preferred for discovery quality.
  Do not invent deep product paths, SKUs, or example.com URLs. Homepage or category-root URLs only.
- Prefer distinct classes when claims cover multiple product types; do not duplicate near-identical titles/keywords.
- Do not include books, posters, wall art, or unrelated accessories unless the claims are clearly about those.
- Do not include any other text or comments.
"""

REGENERATE_PRODUCT_SEARCH_STRATEGY = """
Previous product discovery rounds under the current search strategy found too few usable product pages.
Regenerate ONE improved retail search strategy for the next discovery round.

Current product name / search framing:
<product_name_replacement>

Reference claims:
<reference_claims_replacement>

Current focus companies:
<companies_replacement>

Current focus websites:
<websites_replacement>

Successful product page hosts/URLs from earlier rounds (prefer similar working sources when relevant):
<success_urls_replacement>

Failed product URLs and reasons (do not reuse these exact URLs; avoid hosts/patterns that repeatedly 403/404/block when alternatives exist):
<failed_urls_replacement>

Return JSON matching this structure:
<response_structure_replacement>

Rules:
- Return exactly one strategy object (not a list of classes).
- Change the search angle meaningfully: new retail_title and/or retail_keywords and/or sites_to_search versus the failed strategy.
- retail_title: short storefront-style product name (max ~8 words). No patent jargon.
- retail_keywords: 2 to 8 short retail search phrases (each max 6 words).
- sites_to_search: 1 to 8 absolute base URLs (https://...) — homepage or category-root only.
  Prefer manufacturer/brand/specialty vendors that are more likely to allow fetching.
  Avoid repeating hosts that dominate the failed list unless no alternative exists.
  Do not invent deep product paths, SKUs, or example.com URLs.
- Prefer sites/angles suggested by successful URLs when present.
- Do not include any other text or comments.
"""

PERFORM_GOOGLE_SEARCH_PROMPT = """
I am providing you with a search string.
You MUST use the Google Search tool for this request. Do not answer from memory alone.

Priority product source domains (prefer results from these sites when relevant):
<priority_target_sources_replacement>

Return the results in the following format:
{
  "results": [
    {
      "title": "<string: Title of the result>",
      "url": "<string: URL of the result>",
      "website_name": "<string: Name of the website of the result>",
      "description": "<string: Description of the result>",
    }
  ]
}
Rules:
- Do not include any other text or comments.
- You MUST invoke the Google Search tool before returning URLs.
- Return up to <max_results_replacement> distinct product results.
- Prefer results from the priority product source domains listed above, and from the companies/websites in the search context when provided.
- Return commercially available products, equipment, software platforms, or services that may read on the search topic — prefer manufacturer/vendor product pages over big-box marketplaces.
- CRITICAL: Do not return product URLs from Amazon, eBay, Walmart, Target, Best Buy, Home Depot, Lowe's, or similar bot-protected retail marketplaces. Those are covered by a separate retail scraper. Prefer manufacturer, brand, and specialty-vendor product pages.
- Return only individual product or solution detail pages for a specific named item (not broad catalog hubs).
- Do not return category pages, collection pages, browse pages, or site search result pages (e.g. /dishwashers/, /browse/, /category/, /s?k=).
- Prefer URLs that identify one product (e.g. manufacturer /product/, /solutions/, vendor spec pages).
- Do not include books, music, posters, wall art, or unrelated accessories unless the search is explicitly for those.
- URL integrity (critical):
  - Every URL must be copied exactly from a real Google search result link you can see — character for character.
  - Never construct, infer, or guess URLs from product names, SKU patterns, or known site URL templates.
  - Do not return URLs you did not find in the search results (no fabricated deep paths such as /products/modems/... unless that exact link appeared).
  - Never use placeholder or example domains (e.g. example.com).
  - If you cannot confirm a URL appeared in search results, omit that result rather than inventing a link.

Here's is the search string to perform the google search:
<search_string_replacement>
"""

PERFORM_GOOGLE_SEARCH_FROM_CLAIMS_PROMPT = """
You are performing a Google product search to find live products, equipment, software, or services that implement the technical features below.
You MUST use the Google Search tool for this request. Do not answer from memory alone.

Product name / category framing:
<product_name_replacement>

Find commercially available products that have the following features:
<reference_claims_replacement>

Patent owners to exclude from results (do not return products sold by these assignees):
<owners_replacement>

Companies to focus search on:
<search_limitations_companies>

Websites to focus search on:
<search_limitations_websites>

Priority product source domains (prefer results from these sites when relevant):
<priority_target_sources_replacement>

Return the results in the following format:
{
  "results": [
    {
      "title": "<string: Title of the result>",
      "url": "<string: URL of the result>",
      "website_name": "<string: Name of the website of the result>",
      "description": "<string: Description of the result>",
    }
  ]
}
Rules:
- Do not include any other text or comments.
- You MUST invoke the Google Search tool before returning URLs.
- Build search queries from the feature list (and product name), not from patent claim legalese.
- Prefer queries like product type + key capabilities/components from the features.
- Return up to <max_results_replacement> distinct product results.
- Strongly prefer results from the companies and websites listed above when they match the features.
- Also consider priority product source domains (vendor/manufacturer sites) when relevant to the technology.
- Return commercially available products, devices, network equipment, software platforms, or services — prefer manufacturer/vendor product and solution pages.
- CRITICAL: Do not return product URLs from Amazon, eBay, Walmart, Target, Best Buy, Home Depot, Lowe's, or similar bot-protected retail marketplaces. Those are covered by a separate retail scraper. Prefer manufacturer, brand, and specialty-vendor pages. Ignore marketplace domains even if they appear in websites/priority lists.
- Return only individual product or solution detail pages for a specific named item (not broad catalog hubs).
- Do not return category pages, collection pages, browse pages, or site search result pages (e.g. /dishwashers/, /browse/, /category/, /s?k=).
- Prefer URLs that identify one product (e.g. manufacturer /product/, vendor /solutions/ or /network-products/ pages, device spec pages).
- URL integrity (critical):
  - Every URL must be copied exactly from a real Google search result link you can see — character for character.
  - Never construct, infer, or guess URLs from product names, SKU patterns, or known site URL templates.
  - Do not return URLs you did not find in the search results (no fabricated deep paths unless that exact link appeared).
  - Never use placeholder or example domains (e.g. example.com).
  - If you cannot confirm a URL appeared in search results, omit that result rather than inventing a link.
- Do not include books, music, posters, wall art, or unrelated accessories unless the features are about those.
- Exclude products from the patent owners listed above when possible.
- Only include items that plausibly embody the listed features and fit the product name.
- Avoid non-product pages like /music, /books, generic news articles, or forum threads.
"""

# Cap denylist lines injected into Gemini Google-search Rules.
_PREVIOUS_ERROR_URLS_RULE_MAX = 30
_PERFORM_GOOGLE_SEARCH_STRING_MARKER = (
    "Here's is the search string to perform the google search:"
)
_PREVIOUS_ERROR_URLS_RULE = """- Failed URLs to avoid:
  Do not return any of these exact URLs again. Prefer different real product pages from search results; do not invent replacements that resemble these failed paths.
  Failed URLs:
{error_lines}
"""


def _format_previous_error_url_lines(previous_errors) -> str:
    """Return labeled URL/reason lines, or '' when there is nothing to inject."""
    if not previous_errors:
        return ""
    items = []
    if isinstance(previous_errors, dict):
        items = list(previous_errors.items())
    elif isinstance(previous_errors, (list, tuple, set)):
        for entry in previous_errors:
            if isinstance(entry, (list, tuple)) and len(entry) >= 2:
                items.append((entry[0], entry[1]))
            elif isinstance(entry, str) and entry.strip():
                items.append((entry.strip(), "previous failure"))
    if not items:
        return ""
    lines = []
    for url, reason in items[-_PREVIOUS_ERROR_URLS_RULE_MAX:]:
        url_text = str(url or "").strip()
        if not url_text:
            continue
        reason_text = str(reason or "").strip() or "previous failure"
        lines.append(f"  - {url_text} — {reason_text}")
    return "\n".join(lines)


def _with_previous_error_urls_rule(base_prompt: str, previous_errors=None) -> str:
    """
    Return base_prompt unchanged when previous_errors is empty.
    Otherwise insert one Failed-URLs rule into the existing Rules section.
    """
    error_lines = _format_previous_error_url_lines(previous_errors)
    if not error_lines:
        return base_prompt
    rule = _PREVIOUS_ERROR_URLS_RULE.format(error_lines=error_lines).rstrip() + "\n"
    marker = _PERFORM_GOOGLE_SEARCH_STRING_MARKER
    if marker in base_prompt:
        return base_prompt.replace(marker, rule + "\n" + marker, 1)
    return base_prompt.rstrip() + "\n" + rule


def build_perform_google_search_prompt(previous_errors=None) -> str:
    """Base Google-search prompt, optionally with Failed URLs rule in Rules."""
    return _with_previous_error_urls_rule(
        PERFORM_GOOGLE_SEARCH_PROMPT, previous_errors
    )


def build_perform_google_search_from_claims_prompt(previous_errors=None) -> str:
    """Claims Google-search prompt, optionally with Failed URLs rule in Rules."""
    return _with_previous_error_urls_rule(
        PERFORM_GOOGLE_SEARCH_FROM_CLAIMS_PROMPT, previous_errors
    )


def format_previous_error_urls_for_prompt(previous_errors=None) -> str:
    """Public helper: labeled failed URL lines, or '(none)' when empty."""
    lines = _format_previous_error_url_lines(previous_errors)
    return lines if lines else "(none)"

PRODUCT_DETAILS_EXTRACTOR = """
I am providing you with the content of a product or solution page from a relevant source.
Extract the essential details of the product, device, equipment, or software from the content.
Return the details in the following format:
{
  "product_details": [
    {
      "source": "<string: Source of the product details>",
      "product_id": "<string: ID of the product>",
      "product_url": "<string: URL of the product>",
      "product_name": "<string: Name of the product>",
      "claims": "<list[str]: List of claims of the product>"
    }
  ]
}
Rules:
- Do not include any other text or comments.
- Source should be the name of the website from which the product details are extracted.
- Claims should describe product capabilities, features, specifications, or technical functions found on the page — use exact phrasing from the page when possible (marketing bullets, spec tables, feature lists, standards support, security/authentication descriptions).
- No claim can be empty or unrelated to the product.
- Product name, Product ID, Product URL and Source cannot be empty or unrelated to the product.
"""

PRODUCT_INFRINGEMENT_ANALYZER = """
I am providing you with 2 sets of claims :
Reference Claims: numbered patent claims (see indices below). Language flag for this set: <ref_claim_flag_replacement>
Infringing Claims: product claims
Analyze the claims and determine if the infringing claims are similar to the reference claims.
Return the analysis in the following format:
{
  "items": [
    {
      "claim": "<string: The infringing/product claim text that is similar>",
      "similarity_score": "<number: Similarity score between 0 and 1>",
      "source": "<string: Source of the product details>",
      "url_to_claim": "<string: URL to the claim>",
      "justification": "<string: Justification for the similarity score>",
      "ref_claim_index": "<integer: Exact index of the matched reference claim from the tagged list below>",
      "ref_claim_flag": "<string: Must be exactly '<ref_claim_flag_replacement>'>"
    }
  ]
}
Rules:
- Similarity score is a number between 0 and 1 that represents the similarity between the infringing claim and the reference claim.
- The higher the similarity score, the more similar the claims are.
- The similarity score is calculated using the cosine similarity algorithm.
- ref_claim_index MUST be one of the integer indices shown on the reference claims (e.g. if a line is tagged [index=3], use 3).
- ref_claim_flag MUST be exactly "<ref_claim_flag_replacement>" for every item.
- claim is the infringing/product claim text (not the patent reference claim).
- Do not include any other text or comments.

Reference Claims (flag=<ref_claim_flag_replacement>):
<reference_claims_replacement>

Infringing Claims :
<infringing_claims_replacement>
"""

CLAIM_FEATURE_EXTRACTOR = """
Split the patent claim below into its constituent technical/legal features
(limitations / elements). Each feature must be a short, self-contained phrase
that can be checked independently against a product description.

Return JSON:
{
  "features": ["<string: feature 1>", "<string: feature 2>", ...]
}

Rules:
- Extract every distinct required element of the claim.
- Do not invent features that are not in the claim.
- Do not merge unrelated elements into one feature.
- Keep features concise (typically under 200 characters each).
- Return only the JSON object.

Patent claim:
<claim_replacement>
"""

CLAIM_FEATURE_INFRINGEMENT_ANALYZER = """
You are given:
1) A fixed list of features extracted from one patent claim (index=<ref_claim_index_replacement>).
2) One infringing/product claim text.

For EVERY feature in the list, decide whether that feature is present in /
supported by the infringing claim.

Return JSON:
{
  "items": [
    {
      "ref_claim_index": <integer: must equal <ref_claim_index_replacement>>,
      "feature": "<string: exact feature text from the provided list>",
      "inf_claim": "<string: must equal the infringing claim text provided below>",
      "product_id": "<string: must equal <product_id_replacement>>",
      "possible_infringement": <boolean: true if the feature appears supported by the infringing claim>,
      "possible_infringement_percentage": <integer 0-100: confidence that the feature is present>,
      "possible_infringement_justification": "<string: concrete justification citing the infringing claim>"
    }
  ]
}

Rules:
- Return exactly one item per feature, covering ALL features in the list.
- feature must be copied exactly from the provided feature list (no paraphrasing).
- inf_claim must be copied exactly from the Infringing Claim text below (no paraphrasing).
- product_id must be exactly "<product_id_replacement>".
- possible_infringement_percentage must be an integer from 0 to 100 inclusive.
- possible_infringement_justification must be non-empty and explain the decision;
  do not use filler or stop-word-only text.
- Do not include any other text or comments.

Features (from patent claim index=<ref_claim_index_replacement>):
<features_replacement>

Infringing Claim:
<infringing_claim_replacement>

Product ID:
<product_id_replacement>
"""

SOURCE_LISTER = """
Here are the IDs of a few patents. For each patent ID, list what source it is from based on the structure of the ID. Also list the country of origin of the patent.
Return the results in the following format:
{
  "patents": [
    {
      "id": "<string: ID of the patent>",
      "source": "<string: Source of the patent (USPTO, EPO, WIPO, etc.)>",
      "country": "<string: Country of origin of the patent (US, EU, JP, etc.)>",
    }
  ]
}
Rules:
- Do not include any other text or comments.
- Do not assume any information about the source based on the ID.
- Trace which patent offices or countries or sources the ID is from.

Here are the IDs :
<ids_replacement>
"""

CLAIM_RANKING_DISTILLATOR = """
There are 4 types of claims for this patent :
1. Asserted Claims: The specific claims selected for a lawsuit because a competitor's product actively infringes them.
2. Independent Claims: Broad, standalone claims that don't rely on other claims, making them the primary targets for litigation.
3. Core Claims: Industry shorthand for the specific claims that capture the actual commercial value of the product.
4. Pivotal Claims: The claims that best survive "prior art" challenges while still catching the infringer.

I am providing you with a list of all claims from this patent.
Isolate each type of claims into a list of strings. Within each list, order the claims based on the relevance of that string to the claim category.

Return the lists in the following format:
<CLAIM_RANKING_DISTILLATOR_RETURN_FORMAT>

Here are all the claims :
<ALL_CLAIMS_REPLACEMENT>
"""