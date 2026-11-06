#!/usr/bin/env python3
"""Search LinkedIn jobs and list job title, company, and date posted.

Usage:
    python scrape_linkedin.py
    python scrape_linkedin.py software engineer
    python scrape_linkedin.py python --max-pages 2
    python scrape_linkedin.py "data engineer" --all
    python scrape_linkedin.py python --location Singapore

LinkedIn has no public job-search API. This reads the logged-out jobs page
(10 cards per request). Default location is Hong Kong. Results are sorted
latest first. Pages stop at an empty page, a repeated page, or the guest cap
of about 1,000 jobs. Pass --max-pages to stop sooner, or --all to keep going
until a page comes back empty. Writes results_linkedin/<date-time>_<keyword>.csv
and prints the same rows to the terminal.
"""

from __future__ import annotations

import argparse
import csv
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path

API_URL = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
PAGE_SIZE = 10
GUEST_RESULT_CAP = 1000
PAGE_DELAY_SECONDS = 1.0
DEFAULT_LOCATION = "Hong Kong"
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

CSV_FIELDS = ("title", "company", "date_posted", "location", "url")
RESULTS_DIR = Path(__file__).resolve().parent / "results_linkedin"


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="List LinkedIn jobs for a keyword (title, company, date posted)."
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
        help="Stop after this many pages (10 jobs each). Default: scrape until results run out.",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="Scrape every page until one comes back empty.",
    )
    parser.add_argument(
        "--location",
        default=DEFAULT_LOCATION,
        help=f"Job location text (default: {DEFAULT_LOCATION}).",
    )
    args = parser.parse_args(argv)
    if args.max_pages is not None and args.max_pages < 1:
        parser.error("--max-pages must be at least 1")
    if args.all and args.max_pages is not None:
        parser.error("--all scrapes until an empty page; do not combine it with --max-pages")
    if not args.location.strip():
        parser.error("--location must not be empty")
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


def _class_tokens(attrs: list[tuple[str, str | None]]) -> set[str]:
    for key, value in attrs:
        if key == "class" and value:
            return set(value.split())
    return set()


def _attr(attrs: list[tuple[str, str | None]], name: str) -> str:
    for key, value in attrs:
        if key == name and value:
            return value
    return ""


class _JobCardParser(HTMLParser):
    """Pull title, company, location, and date from guest job-card HTML."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.jobs: list[dict[str, str]] = []
        self._current: dict[str, str] | None = None
        self._capture: str | None = None
        self._capture_tag: str | None = None
        self._buf: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        urn = _attr(attrs, "data-entity-urn")
        if urn.startswith("urn:li:jobPosting:"):
            self._flush_capture()
            self._current = {
                "id": urn.removeprefix("urn:li:jobPosting:"),
                "title": "",
                "company": "",
                "location": "",
                "date": "",
                "relative": "",
            }

        if self._current is None:
            return

        classes = _class_tokens(attrs)
        if tag == "h3" and "base-search-card__title" in classes:
            self._begin_capture("title", tag)
        elif tag == "h4" and "base-search-card__subtitle" in classes:
            self._begin_capture("company", tag)
        elif tag == "span" and "job-search-card__location" in classes:
            self._begin_capture("location", tag)
        elif tag == "time" and any(token.startswith("job-search-card__listdate") for token in classes):
            self._current["date"] = _attr(attrs, "datetime").strip()
            self._begin_capture("relative", tag)

    def handle_endtag(self, tag: str) -> None:
        if self._capture_tag == tag:
            self._flush_capture()
        if tag == "li" and self._current is not None:
            self._flush_capture()
            if self._current["id"] or self._current["title"]:
                self.jobs.append(self._current)
            self._current = None

    def handle_data(self, data: str) -> None:
        if self._capture is not None:
            self._buf.append(data)

    def _begin_capture(self, field: str, tag: str) -> None:
        self._flush_capture()
        self._capture = field
        self._capture_tag = tag
        self._buf = []

    def _flush_capture(self) -> None:
        if self._capture is None or self._current is None:
            self._capture = None
            self._capture_tag = None
            self._buf = []
            return
        text = " ".join("".join(self._buf).split())
        if text:
            self._current[self._capture] = text
        self._capture = None
        self._capture_tag = None
        self._buf = []


def parse_jobs(html: str) -> list[dict[str, str]]:
    parser = _JobCardParser()
    parser.feed(html)
    parser.close()
    return parser.jobs


def fetch_page(keyword: str, location: str, start: int) -> list[dict[str, str]]:
    query = urllib.parse.urlencode(
        {
            "keywords": keyword,
            "location": location,
            "start": start,
        }
    )
    request = urllib.request.Request(
        f"{API_URL}?{query}",
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "text/html",
            "Accept-Language": "en-US,en;q=0.9",
            "Referer": "https://www.linkedin.com/jobs/",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = response.read()
    except urllib.error.HTTPError as exc:
        if exc.code == 400 and start >= GUEST_RESULT_CAP:
            return []
        detail = exc.read().decode("utf-8", errors="replace")[:300]
        raise SystemExit(f"LinkedIn returned HTTP {exc.code} at start {start}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise SystemExit(f"Could not reach LinkedIn at start {start}: {exc.reason}") from exc

    return parse_jobs(payload.decode("utf-8", errors="replace"))


def date_posted(job: dict[str, str]) -> str:
    day = job["date"][:10] if len(job["date"]) >= 10 else job["date"]
    relative = job["relative"]
    if day and relative:
        return f"{day} ({relative})"
    return day or relative


def job_row(job: dict[str, str]) -> dict[str, str]:
    job_id = job["id"]
    return {
        "title": job["title"],
        "company": job["company"],
        "date_posted": date_posted(job),
        "location": job["location"],
        "url": f"https://www.linkedin.com/jobs/view/{job_id}" if job_id else "",
    }


def collect_jobs(
    keyword: str,
    location: str,
    max_pages: int | None,
    until_empty: bool,
) -> list[dict[str, str]]:
    collected: list[tuple[str, dict[str, str]]] = []
    seen: set[str] = set()
    page = 1
    start = 0

    while True:
        if not until_empty and max_pages is not None and page > max_pages:
            break
        if start >= GUEST_RESULT_CAP:
            print(f"Guest results cap ({GUEST_RESULT_CAP}), stopping", file=sys.stderr)
            break

        jobs = fetch_page(keyword, location, start)
        if not jobs:
            print(f"Page {page}: empty, stopping", file=sys.stderr)
            break

        page_ids = [job["id"] for job in jobs]
        if page_ids and all(job_id and job_id in seen for job_id in page_ids):
            print(f"Page {page}: repeated results, stopping", file=sys.stderr)
            break

        added = 0
        for job in jobs:
            job_id = job["id"]
            if job_id and job_id in seen:
                continue
            if job_id:
                seen.add(job_id)
            collected.append((job["date"], job_row(job)))
            added += 1

        print(f"Page {page}: {added} jobs", file=sys.stderr)

        reached_end = len(jobs) < PAGE_SIZE
        if reached_end or (not until_empty and max_pages is not None and page >= max_pages):
            break

        page += 1
        start += PAGE_SIZE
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
    rows = collect_jobs(keyword, args.location.strip(), args.max_pages, args.all)
    if not rows:
        print(f"No jobs found for {keyword!r} in {args.location.strip()!r}.")
        return
    print_table(rows)
    path = csv_path_for(keyword)
    write_csv(path, rows)
    print(f"Wrote {path}", file=sys.stderr)


if __name__ == "__main__":
    main()
