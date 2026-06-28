#!/usr/bin/env python3
"""
scraper.py — Generic CLI web scraper (BeautifulSoup + requests)

Features
--------
- Scrapes a list-style page (e.g. quotes, products, articles)
- Follows pagination automatically (either a "next page" link, or
  a numbered ?page=N pattern you control with --max-pages)
- Saves results to CSV or JSON
- Handles missing fields, broken requests, timeouts, bad status codes,
  and retries failed requests with backoff
- Configurable entirely from the command line — no code edits needed
  for a new run (only the CSS selectors are site-specific, set below)

Usage
-----
    python scraper.py --url https://quotes.toscrape.com --output quotes.csv
    python scraper.py --url https://quotes.toscrape.com --format json --max-pages 5
    python scraper.py --url https://example.com/page/1 --max-pages 3 --delay 1.5 -v

Author: built for Wansh's Python internship Task 2
"""

import argparse
import csv
import json
import logging
import sys
import time
from dataclasses import dataclass, asdict, field
from typing import List, Optional
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

# --------------------------------------------------------------------------
# 1. DATA MODEL
# --------------------------------------------------------------------------
# This is what one "row" of scraped data looks like. Adjust fields to match
# whatever you're scraping (product name/price, article title/date, etc.)


@dataclass
class Item:
    text: str = ""
    author: str = ""
    tags: List[str] = field(default_factory=list)
    page: int = 0


# --------------------------------------------------------------------------
# 2. SCRAPER CORE
# --------------------------------------------------------------------------


class Scraper:
    def __init__(self, base_url: str, max_pages: int, delay: float,
                 timeout: int, max_retries: int):
        self.base_url = base_url
        self.max_pages = max_pages
        self.delay = delay
        self.timeout = timeout
        self.max_retries = max_retries
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": "Mozilla/5.0 (compatible; SimpleCLIScraper/1.0)"
        })
        self.items: List[Item] = []
        self.errors: List[str] = []

    # ---- networking, with retries + graceful error handling -------------
    def fetch(self, url: str) -> Optional[str]:
        for attempt in range(1, self.max_retries + 1):
            try:
                resp = self.session.get(url, timeout=self.timeout)
                resp.raise_for_status()
                return resp.text
            except requests.exceptions.Timeout:
                logging.warning(f"Timeout on {url} (attempt {attempt}/{self.max_retries})")
            except requests.exceptions.HTTPError as e:
                logging.warning(f"HTTP error on {url}: {e}")
                if resp.status_code in (404, 410):
                    return None  # don't retry, page genuinely doesn't exist
            except requests.exceptions.ConnectionError as e:
                logging.warning(f"Connection error on {url}: {e}")
            except requests.exceptions.RequestException as e:
                logging.warning(f"Request failed on {url}: {e}")

            if attempt < self.max_retries:
                backoff = self.delay * attempt + 1
                logging.info(f"Retrying in {backoff:.1f}s...")
                time.sleep(backoff)

        msg = f"Giving up on {url} after {self.max_retries} attempts"
        logging.error(msg)
        self.errors.append(msg)
        return None

    # ---- parsing one page -------------------------------------------------
    def parse_page(self, html: str, page_num: int) -> Optional[str]:
        """Parse a page, append found items, return the next page URL or None."""
        soup = BeautifulSoup(html, "html.parser")

        cards = soup.select(".quote")  # CSS selector for one "item" on the page
        if not cards:
            logging.warning(f"No items found on page {page_num} (selector may be wrong, or page is empty)")

        for card in cards:
            text_el = card.select_one(".text")
            author_el = card.select_one(".author")
            tag_els = card.select(".tags .tag")

            item = Item(
                text=text_el.get_text(strip=True) if text_el else "MISSING",
                author=author_el.get_text(strip=True) if author_el else "Unknown",
                tags=[t.get_text(strip=True) for t in tag_els] if tag_els else [],
                page=page_num,
            )
            self.items.append(item)

        next_link = soup.select_one("li.next a")
        if next_link and next_link.get("href"):
            return urljoin(self.base_url, next_link["href"])
        return None

    # ---- pagination driver -------------------------------------------------
    def run(self):
        url = self.base_url
        page_num = 1

        while url and page_num <= self.max_pages:
            logging.info(f"Fetching page {page_num}: {url}")
            html = self.fetch(url)
            if html is None:
                break  # already logged in fetch()

            next_url = self.parse_page(html, page_num)
            page_num += 1
            url = next_url

            if url:
                time.sleep(self.delay)

        logging.info(f"Done. Scraped {len(self.items)} items across {page_num - 1} page(s).")
        if self.errors:
            logging.warning(f"{len(self.errors)} page(s) failed: {self.errors}")


# --------------------------------------------------------------------------
# 3. SAVING OUTPUT
# --------------------------------------------------------------------------


def save_csv(items: List[Item], path: str):
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["text", "author", "tags", "page"])
        for it in items:
            writer.writerow([it.text, it.author, ", ".join(it.tags), it.page])


def save_json(items: List[Item], path: str):
    with open(path, "w", encoding="utf-8") as f:
        json.dump([asdict(it) for it in items], f, indent=2, ensure_ascii=False)


# --------------------------------------------------------------------------
# 4. CLI
# --------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Scrape a paginated site and save results to CSV/JSON."
    )
    p.add_argument("--url", required=True, help="Starting URL to scrape")
    p.add_argument("--output", default="output.csv", help="Output file path")
    p.add_argument("--format", choices=["csv", "json"], default=None,
                    help="Output format (inferred from --output extension if omitted)")
    p.add_argument("--max-pages", type=int, default=5,
                    help="Maximum number of pages to follow (default: 5)")
    p.add_argument("--delay", type=float, default=1.0,
                    help="Seconds to wait between page requests (default: 1.0)")
    p.add_argument("--timeout", type=int, default=10,
                    help="Per-request timeout in seconds (default: 10)")
    p.add_argument("--max-retries", type=int, default=3,
                    help="Retries per failed request (default: 3)")
    p.add_argument("-v", "--verbose", action="store_true", help="Verbose logging")
    return p


def main():
    args = build_parser().parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
    )

    fmt = args.format or ("json" if args.output.lower().endswith(".json") else "csv")

    scraper = Scraper(
        base_url=args.url,
        max_pages=args.max_pages,
        delay=args.delay,
        timeout=args.timeout,
        max_retries=args.max_retries,
    )
    scraper.run()

    if not scraper.items:
        logging.error("No data scraped — nothing to save.")
        sys.exit(1)

    if fmt == "json":
        save_json(scraper.items, args.output)
    else:
        save_csv(scraper.items, args.output)

    logging.info(f"Saved {len(scraper.items)} items to {args.output}")


if __name__ == "__main__":
    main()