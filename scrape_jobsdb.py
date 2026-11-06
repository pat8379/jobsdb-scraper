#!/usr/bin/env python3
"""Search JobsDB Hong Kong and list job title, company, and date posted.

Usage:
    python scrape_jobsdb.py
    python scrape_jobsdb.py software engineer
    python scrape_jobsdb.py python --max-pages 2
    python scrape_jobsdb.py "data engineer" --all

Hong Kong only (siteKey=HK-Main). Results are sorted latest first. Pages stop
at the reported total, or earlier with --max-pages. Pass --all to keep going
until a page comes back empty. Writes results/<date-time>_<keyword>.csv
and prints the same rows to the terminal.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
import time
from datetime import datetime
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

API_URL = "https://hk.jobsdb.com/api/jobsearch/v5/search"
SITE_KEY = "HK-Main"
LOCALE = "en-HK"
PAGE_DELAY_SECONDS = 0.4
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

CSV_FIELDS = ("title", "company", "date_posted", "url")
RESULTS_DIR = Path(__file__).resolve().parent / "results"


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="List JobsDB Hong Kong jobs for a keyword (title, company, date posted)."
    )
    parser.add_argument(
        "keywords",
        nargs="*",
        help="Search keywords. If omitted, you will be prompted.",
    )
    parser.add_argument(
        "--max-pages",
        type=int,
        default=None,
        help="Stop after this many pages. Default: stop at the reported total.",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="Scrape every page until one comes back empty.",
    )
    parser.add_argument(
        "--page-size",
        type=int,
        default=32,
        help="Results per page (default: 32).",
    )
    args = parser.parse_args(argv)
    if args.max_pages is not None and args.max_pages < 1:
        parser.error("--max-pages must be at least 1")
    if args.all and args.max_pages is not None:
        parser.error("--all scrapes until an empty page; do not combine it with --max-pages")
    if args.page_size < 1:
        parser.error("--page-size must be at least 1")
    return args


def keyword_from_args(args: argparse.Namespace) -> str:
    keyword = " ".join(args.keywords).strip()
    if keyword:
        return keyword
    try:
        keyword = input("Keyword: ").strip()
    except EOFError:
        keyword = ""
    if not keyword:
        print("A keyword is required.", file=sys.stderr)
        sys.exit(2)
    return keyword


def fetch_page(keyword: str, page: int, page_size: int) -> dict:
    query = urllib.parse.urlencode(
        {
            "siteKey": SITE_KEY,
            "keywords": keyword,
            "page": page,
            "pageSize": page_size,
            "locale": LOCALE,
        }
    )
    request = urllib.request.Request(
        f"{API_URL}?{query}",
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
            "Referer": "https://hk.jobsdb.com/",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = response.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:300]
        raise SystemExit(f"JobsDB returned HTTP {exc.code} on page {page}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise SystemExit(f"Could not reach JobsDB on page {page}: {exc.reason}") from exc

    try:
        return json.loads(payload)
    except json.JSONDecodeError as exc:
        raise SystemExit(f"JobsDB returned non-JSON on page {page}.") from exc


def is_hong_kong(job: dict) -> bool:
    locations = job.get("locations") or []
    if not locations:
        return False
    return all(loc.get("countryCode") == "HK" for loc in locations)


def company_name(job: dict) -> str:
    company = (job.get("companyName") or "").strip()
    if company:
        return company
    employer = job.get("employer") or {}
    company = (employer.get("name") or "").strip()
    if company:
        return company
    advertiser = job.get("advertiser") or {}
    return (advertiser.get("description") or "").strip()


def date_posted(job: dict) -> str:
    listing = (job.get("listingDate") or "").strip()
    day = listing[:10] if len(listing) >= 10 else listing
    relative = (job.get("listingDateDisplay") or "").strip()
    if day and relative:
        return f"{day} ({relative})"
    return day or relative


def job_row(job: dict) -> dict[str, str]:
    job_id = str(job.get("id") or "").strip()
    return {
        "title": (job.get("title") or "").strip(),
        "company": company_name(job),
        "date_posted": date_posted(job),
        "url": f"https://hk.jobsdb.com/job/{job_id}" if job_id else "",
    }


def collect_jobs(
    keyword: str,
    page_size: int,
    max_pages: int | None,
    until_empty: bool,
) -> list[dict[str, str]]:
    collected: list[tuple[str, dict[str, str]]] = []
    seen: set[str] = set()
    page = 1
    total_count: int | None = None

    while True:
        if not until_empty and max_pages is not None and page > max_pages:
            break

        payload = fetch_page(keyword, page, page_size)
        jobs = payload.get("data") or []
        if total_count is None:
            raw_total = payload.get("totalCount")
            total_count = raw_total if isinstance(raw_total, int) else None

        if not jobs:
            if until_empty:
                print(f"Page {page}: empty, stopping", file=sys.stderr)
            break

        page_ids = [str(job.get("id") or "") for job in jobs]
        if until_empty and page_ids and all(job_id and job_id in seen for job_id in page_ids):
            print(f"Page {page}: repeated results, stopping", file=sys.stderr)
            break

        added = 0
        for job in jobs:
            if not is_hong_kong(job):
                continue
            job_id = str(job.get("id") or "")
            if job_id and job_id in seen:
                continue
            if job_id:
                seen.add(job_id)
            listing_date = (job.get("listingDate") or "").strip()
            collected.append((listing_date, job_row(job)))
            added += 1

        print(
            f"Page {page}: {added} Hong Kong jobs"
            + (f" (total {total_count})" if total_count is not None else ""),
            file=sys.stderr,
        )

        if not until_empty:
            reached_end = (total_count is not None and page * page_size >= total_count) or len(jobs) < page_size
            if reached_end or (max_pages is not None and page >= max_pages):
                break

        page += 1
        time.sleep(PAGE_DELAY_SECONDS)

    collected.sort(key=lambda item: item[0], reverse=True)
    return [row for _, row in collected]


def csv_path_for(keyword: str, when: datetime | None = None) -> Path:
    safe = "".join(ch if ch.isalnum() or ch in ("-", "_") else "-" for ch in keyword.strip().lower())
    safe = "-".join(part for part in safe.split("-") if part) or "jobs"
    stamp = (when or datetime.now()).strftime("%Y-%m-%d_%H%M%S")
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    path = RESULTS_DIR / f"{stamp}_{safe}.csv"
    suffix = 2
    while path.exists():
        path = RESULTS_DIR / f"{stamp}_{safe}-{suffix}.csv"
        suffix += 1
    return path


def write_csv(path: Path, rows: list[dict[str, str]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_FIELDS)
        writer.writeheader()
        writer.writerows(rows)


def print_table(rows: list[dict[str, str]]) -> None:
    headers = ("Title", "Company", "Date posted")
    keys = ("title", "company", "date_posted")
    widths = [len(header) for header in headers]
    for row in rows:
        for index, key in enumerate(keys):
            widths[index] = max(widths[index], len(row[key]))

    def line(values: tuple[str, ...]) -> str:
        return "  ".join(value.ljust(widths[index]) for index, value in enumerate(values))

    print(line(headers))
    print(line(tuple("-" * width for width in widths)))
    for row in rows:
        print(line(tuple(row[key] for key in keys)))
    print(f"\n{len(rows)} jobs")


def main(argv: list[str] | None = None) -> None:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    keyword = keyword_from_args(args)
    rows = collect_jobs(keyword, args.page_size, args.max_pages, args.all)
    if not rows:
        print(f"No Hong Kong jobs found for {keyword!r}.")
        return
    print_table(rows)
    path = csv_path_for(keyword)
    write_csv(path, rows)
    print(f"Wrote {path}", file=sys.stderr)


if __name__ == "__main__":
    main()
