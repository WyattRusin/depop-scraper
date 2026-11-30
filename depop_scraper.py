import argparse
import csv
import json
import re
import sys
from pathlib import Path

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright

BASE_URL = "https://www.depop.com"
PAGE_TIMEOUT_MS = 60_000
SCROLL_PAUSE_MS = 1_500
MAX_IDLE_SCROLLS = 4


class ScrapeError(Exception):
    pass


def parse_username(value):
    username = value.strip().lstrip("@").strip("/").lower()
    if not re.fullmatch(r"[a-z0-9_.]+", username):
        raise argparse.ArgumentTypeError(f"'{value}' is not a valid Depop username")
    return username


def open_page(page, url):
    response = page.goto(url, wait_until="domcontentloaded", timeout=PAGE_TIMEOUT_MS)
    status = response.status if response else None

    if status == 404:
        raise ScrapeError(f"Page not found: {url}")
    if status == 429:
        raise ScrapeError("Depop is rate limiting requests. Wait a while and try again.")
    if status and status >= 400:
        raise ScrapeError(f"Depop refused the request with status {status}: {url}")


def visible_listing_urls(page, username):
    paths = page.eval_on_selector_all(
        'a[href*="/products/"]',
        "links => links.map(link => new URL(link.href).pathname)",
    )
    prefix = f"/products/{username}-"
    return [BASE_URL + path for path in paths if path.lower().startswith(prefix)]


def collect_listing_urls(page, username, limit):
    open_page(page, f"{BASE_URL}/{username}/")

    found = {}
    idle_scrolls = 0

    while idle_scrolls < MAX_IDLE_SCROLLS:
        previous_count = len(found)
        found.update(dict.fromkeys(visible_listing_urls(page, username)))

        if limit and len(found) >= limit:
            break

        idle_scrolls = idle_scrolls + 1 if len(found) == previous_count else 0
        page.mouse.wheel(0, 4_000)
        page.wait_for_timeout(SCROLL_PAUSE_MS)

    return list(found)[:limit]


def find_product(data):
    if isinstance(data, list):
        return next(filter(None, map(find_product, data)), None)
    if not isinstance(data, dict):
        return None
    if data.get("@type") == "Product":
        return data
    return find_product(data.get("@graph"))


def extract_description(page):
    for block in page.locator('script[type="application/ld+json"]').all_text_contents():
        try:
            product = find_product(json.loads(block))
        except json.JSONDecodeError:
            continue
        if product and product.get("description"):
            return product["description"].strip()

    meta = page.locator('meta[property="og:description"]')
    if meta.count():
        return (meta.first.get_attribute("content") or "").strip()

    return ""


def scrape_listings(page, urls, delay):
    listings = []

    for number, url in enumerate(urls, start=1):
        print(f"[{number}/{len(urls)}] {url}")
        try:
            open_page(page, url)
            listings.append({"url": url, "description": extract_description(page)})
        except (ScrapeError, PlaywrightError) as error:
            print(f"  Skipped: {error}", file=sys.stderr)
            if "rate limiting" in str(error):
                break
        page.wait_for_timeout(delay * 1_000)

    return listings


def save_csv(listings, path):
    with path.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=["url", "description"])
        writer.writeheader()
        writer.writerows(listings)


def parse_arguments():
    parser = argparse.ArgumentParser(
        description="Save the listing descriptions from a Depop shop to a CSV file."
    )
    parser.add_argument("username", type=parse_username, help="Depop username")
    parser.add_argument("-o", "--output", type=Path, help="CSV file to write")
    parser.add_argument("-n", "--limit", type=int, help="maximum number of listings")
    parser.add_argument(
        "-d", "--delay", type=float, default=2.0, help="seconds between listings"
    )
    return parser.parse_args()


def main():
    args = parse_arguments()
    output = args.output or Path(f"{args.username}_listings.csv")

    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=False)
            page = browser.new_page()

            urls = collect_listing_urls(page, args.username, args.limit)
            if not urls:
                raise ScrapeError(f"No listings found for '{args.username}'")

            listings = scrape_listings(page, urls, args.delay)
            browser.close()
    except (ScrapeError, PlaywrightError) as error:
        sys.exit(f"Error: {error}")

    if not listings:
        sys.exit("Error: no descriptions could be collected")

    save_csv(listings, output)
    print(f"Saved {len(listings)} listings to {output}")


if __name__ == "__main__":
    main()
