import html
import re
import time
from typing import Any
import httpx
from apify import Actor

API_URL = "https://remoteok.com/api"


def clean_html_to_text(raw_value: Any) -> str:
    if not raw_value:
        return ""
    unescaped = html.unescape(str(raw_value))
    without_tags = re.sub(r"<[^>]+>", " ", unescaped)
    cleaned = html.unescape(without_tags)
    return re.sub(r"\s+", " ", cleaned).strip()


def to_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        digits = value.strip().replace(",", "").replace("$", "")
        try:
            return int(float(digits))
        except ValueError:
            return default
    return default


def normalize_url(raw_url: Any, base: str = "https://remoteok.com") -> str:
    text = str(raw_url or "").strip()
    if not text:
        return ""
    if text.startswith(("http://", "https://")):
        return text
    if text.startswith("/"):
        return f"{base}{text}"
    return f"{base}/{text}"


def transform_job(item: dict[str, Any], include_description: bool) -> dict[str, Any]:
    raw_tags = item.get("tags")
    tags = [str(t).strip() for t in raw_tags if str(t).strip()] if isinstance(raw_tags, list) else []

    sal_min_raw = to_int(item.get("salary_min"), 0)
    sal_max_raw = to_int(item.get("salary_max"), 0)
    salary_min = sal_min_raw if sal_min_raw > 0 else None
    salary_max = sal_max_raw if sal_max_raw > 0 else None

    description_text = clean_html_to_text(item.get("description"))[:8000] if include_description else ""
    location = str(item.get("location") or "").strip() or "Worldwide"

    return {
        "jobId": str(item.get("id") or "").strip(),
        "slug": str(item.get("slug") or "").strip(),
        "position": html.unescape(str(item.get("position") or "")).strip(),
        "company": html.unescape(str(item.get("company") or "")).strip(),
        "location": location,
        "salaryMin": salary_min,
        "salaryMax": salary_max,
        "tags": tags,
        "tagsSummary": ", ".join(tags[:8]),
        "postedDate": str(item.get("date") or "").strip(),
        "epoch": to_int(item.get("epoch"), 0),
        "companyLogo": normalize_url(item.get("company_logo") or item.get("logo")),
        "jobUrl": normalize_url(item.get("url")),
        "applyUrl": normalize_url(item.get("apply_url")),
        "description": description_text,
    }


async def main() -> None:
    async with Actor:
        actor_input = await Actor.get_input() or {}

        keyword = str(actor_input.get("keyword") or "").strip().lower()
        raw_tags = actor_input.get("tags")
        tag_filters = [str(t).strip().lower() for t in raw_tags if str(t).strip()] if isinstance(raw_tags, list) else []
        location_query = str(actor_input.get("location") or "").strip().lower()
        min_salary = max(0, to_int(actor_input.get("minSalary"), 0))
        days_back = max(0, min(to_int(actor_input.get("daysBack"), 0), 365))
        include_description = bool(actor_input.get("includeDescription", True))
        max_items = max(1, min(to_int(actor_input.get("maxItems"), 100), 2000))

        cutoff_epoch = int(time.time()) - days_back * 86400 if days_back > 0 else 0

        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            ),
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "en-US,en;q=0.9",
        }

        async with httpx.AsyncClient(timeout=30.0, follow_redirects=True, headers=headers) as client:
            resp = await client.get(API_URL)
            resp.raise_for_status()
            payload = resp.json()

        if not isinstance(payload, list):
            raise RuntimeError("Unexpected response format from RemoteOK API.")

        records: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        total_raw = 0

        for item in payload:
            if not isinstance(item, dict):
                continue
            if not item.get("position") or not item.get("id"):
                continue

            total_raw += 1
            rec = transform_job(item, include_description)
            if rec["jobId"] in seen_ids:
                continue
            seen_ids.add(rec["jobId"])

            if cutoff_epoch > 0 and rec["epoch"] > 0 and rec["epoch"] < cutoff_epoch:
                continue

            if min_salary > 0:
                best_salary = max(rec["salaryMax"] or 0, rec["salaryMin"] or 0)
                if best_salary < min_salary:
                    continue

            if location_query and location_query not in rec["location"].lower():
                continue

            if tag_filters:
                job_tags_blob = " ".join(rec["tags"]).lower()
                title_lower = rec["position"].lower()
                if not any(t in job_tags_blob or t in title_lower for t in tag_filters):
                    continue

            if keyword:
                search_blob = " ".join([
                    rec["position"],
                    rec["company"],
                    rec["location"],
                    rec["tagsSummary"],
                    rec["description"],
                ]).lower()
                if keyword not in search_blob:
                    continue

            records.append(rec)

        records.sort(key=lambda r: r.get("epoch") or 0, reverse=True)
        final_records = records[:max_items]

        chunk_size = 200
        for i in range(0, len(final_records), chunk_size):
            await Actor.push_data(final_records[i : i + chunk_size])

        Actor.log.info(
            f"Extraction complete: scanned {total_raw} RemoteOK jobs, matched {len(records)}, exported {len(final_records)} records."
        )
