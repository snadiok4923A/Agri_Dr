"""KRISIVEDA: server-side agricultural web evidence retrieval.

Search results are untrusted evidence, not verified answers or instructions.
Requires requests and the TAVILY_API_KEY environment variable.
"""
import argparse
import os
from urllib.parse import urlsplit

import requests

API_URL = "https://api.tavily.com/search"
TRUSTED_DOMAINS = (
    "irri.org",
    "icar.org.in",
    "icar-crri.in",
    "icar-iirr.org",
    "ipm.ucanr.edu",
    "agritech.tnau.ac.in",
    "agriwelfare.gov.in",
    "bckv.edu.in",
)


class WebSearchError(RuntimeError):
    """A search could not be completed safely."""


def allowed_url(url):
    if not isinstance(url, str):
        return False
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower().rstrip(".")
        if parsed.scheme not in ("http", "https") or parsed.username or parsed.password:
            return False
        return any(host == d or host.endswith("." + d) for d in TRUSTED_DOMAINS)
    except ValueError:
        return False


def search_web(query, max_results=5):
    """Return candidate evidence dictionaries; never generate an answer."""
    query = " ".join(query.split())
    if not query or len(query) > 400:
        raise ValueError("Search query must contain 1–400 characters.")
    if not isinstance(max_results, int) or not 1 <= max_results <= 5:
        raise ValueError("max_results must be between 1 and 5.")
    key = os.environ.get("TAVILY_API_KEY", "").strip()
    if not key.startswith("tvly-"):
        raise WebSearchError("TAVILY_API_KEY is missing or invalid.")
    payload = {
        "query": query,
        "search_depth": "basic",
        "max_results": max_results,
        "include_answer": False,
        "include_raw_content": False,
        "include_domains": list(TRUSTED_DOMAINS),
        "auto_parameters": False,
    }
    try:
        response = requests.post(
            API_URL, json=payload,
            headers={"Authorization": "Bearer " + key},
            timeout=(5, 25), allow_redirects=False,
        )
    except requests.exceptions.RequestException:
        raise WebSearchError("Search connection failed or timed out.") from None
    if response.status_code == 401:
        raise WebSearchError("Tavily authentication failed.")
    if response.status_code in (429, 432, 433):
        raise WebSearchError("Tavily rate or usage limit reached.")
    if response.status_code != 200:
        raise WebSearchError(f"Tavily returned HTTP {response.status_code}.")
    try:
        data = response.json()
    except ValueError:
        raise WebSearchError("Invalid search response.") from None
    if not isinstance(data, dict) or not isinstance(data.get("results"), list):
        raise WebSearchError("Invalid search response structure.")
    results, seen = [], set()
    for item in data["results"]:
        if not isinstance(item, dict):
            continue
        url = item.get("url")
        content = item.get("content")
        if not allowed_url(url) or url in seen or not isinstance(content, str) or not content.strip():
            continue
        seen.add(url)
        results.append({
            "title": str(item.get("title") or "Untitled source")[:300],
            "url": url,
            "content": content.strip()[:4000],
            "score": item.get("score"),
            "published_date": item.get("published_date"),
        })
        if len(results) >= max_results:
            break
    return results


def main():
    parser = argparse.ArgumentParser(description="Retrieve agricultural web evidence")
    parser.add_argument("query", nargs="?", default="What is black rice? Nutritional and cultivation characteristics of pigmented rice")
    args = parser.parse_args()
    print("===== KRISIVEDA WEB SEARCH =====")
    print("Query:", args.query)
    try:
        results = search_web(args.query)
    except (WebSearchError, ValueError) as exc:
        print("Search error:", exc)
        return 1
    print("Candidate sources:", len(results))
    for i, result in enumerate(results, 1):
        print(f"\n[{i}] {result['title']}")
        print("URL:", result["url"])
        print("Published:", result["published_date"] or "Not supplied")
        print("Evidence:", result["content"])
    print("\nSearch finished. Evidence relevance and facts still require verification.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
