import argparse
import json
import re
import sys
import time
from pathlib import Path

import httpx
from bs4 import BeautifulSoup

BASE_URL = "https://kakuyomu.jp"
DELAY_SECONDS = 1.0
OUTPUT_DIR = Path("jp")


def extract_work_id(url: str) -> str:
    match = re.search(r"/works/(\d+)", url)
    if not match:
        print(f"Error: Invalid kakuyomu URL: {url}")
        sys.exit(1)
    return match.group(1)


def fetch_page(client: httpx.Client, url: str) -> str:
    resp = client.get(url)
    resp.raise_for_status()
    return resp.text


def parse_toc(html: str) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    script = soup.find("script", id="__NEXT_DATA__")
    if script:
        return parse_toc_from_json(script.string)

    return parse_toc_from_html(soup)


def parse_toc_from_json(json_str: str) -> list[dict]:
    data = json.loads(json_str)
    props = data["props"]["pageProps"]
    apollo = props.get("__APOLLO_STATE__", props.get("apolloState", {}))

    toc_key = None
    for key in apollo:
        if key.startswith("TableOfContentsChapter:"):
            toc_key = key
            break

    if not toc_key:
        print("Error: Could not find TOC data in __NEXT_DATA__")
        sys.exit(1)

    toc = apollo[toc_key]
    episodes = []

    all_toc_keys = [k for k in apollo if k.startswith("TableOfContentsChapter:")]
    for toc_key in all_toc_keys:
        toc_chapter = apollo[toc_key]
        for ref in toc_chapter.get("episodeUnions", []):
            ep_ref = ref.get("__ref", "")
            ep_id = ep_ref.split(":")[-1] if ":" in ep_ref else ""
            ep_data = apollo.get(ep_ref, {})
            title = ep_data.get("title", "")
            if ep_id and title:
                episodes.append({"id": ep_id, "title": title})

    return episodes


def parse_toc_from_html(soup: BeautifulSoup) -> list[dict]:
    episodes = []
    for link in soup.find_all("a", href=re.compile(r"/works/\d+/episodes/\d+")):
        href = link.get("href", "")
        title_el = link.find("div", class_=re.compile(r"WorkTocSection_title"))
        if not title_el:
            continue
        title = title_el.get_text(strip=True)
        match = re.search(r"/episodes/(\d+)", href)
        if match:
            episodes.append({"id": match.group(1), "title": title})
    return episodes


def extract_episode_body(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    body_div = soup.find("div", class_="widget-episodeBody")
    if not body_div:
        print("Error: Could not find episode body")
        return ""

    paragraphs = []
    for p in body_div.find_all("p"):
        if p.get("class") and "blank" in p.get("class", []):
            continue
        for br in p.find_all("br"):
            br.replace_with("  \n")
        text = p.get_text()
        if text.strip():
            paragraphs.append(text)

    return "\n\n".join(paragraphs)


def download_novel(
    url: str,
    start: int | None = None,
    end: int | None = None,
    output_dir: Path = OUTPUT_DIR,
    prefix: str = "ch",
):
    work_id = extract_work_id(url)
    work_url = f"{BASE_URL}/works/{work_id}"

    print(f"Fetching work page: {work_url}")
    client = httpx.Client(headers={"User-Agent": "Mozilla/5.0"}, follow_redirects=True, timeout=30.0)

    try:
        work_html = fetch_page(client, work_url)
    except httpx.HTTPError as e:
        print(f"Error fetching work page: {e}")
        sys.exit(1)

    episodes = parse_toc(work_html)
    if not episodes:
        print("Error: No episodes found")
        sys.exit(1)

    total = len(episodes)

    start = start or 1
    end = end or total

    if start < 1 or end > total or start > end:
        print(f"Error: Invalid range {start}-{end} (novel has {total} chapters)")
        sys.exit(1)

    episodes = episodes[start - 1 : end]
    count = end - start + 1
    print(f"Found {total} episodes, downloading chapters {start} to {end} ({count} chapters)")

    output_dir.mkdir(parents=True, exist_ok=True)

    for idx, ep in enumerate(episodes, start=start):
        filename = f"{idx:03d}-{prefix}{idx}.txt"
        filepath = output_dir / filename

        if filepath.exists():
            print(f"[{idx - start + 1}/{count}] Skipping (exists): {ep['title']}")
            continue

        ep_url = f"{BASE_URL}/works/{work_id}/episodes/{ep['id']}"
        print(f"[{idx - start + 1}/{count}] Fetching: {ep['title']}")

        try:
            ep_html = fetch_page(client, ep_url)
        except httpx.HTTPError as e:
            print(f"  Error fetching episode: {e}")
            continue

        body = extract_episode_body(ep_html)
        if not body:
            print(f"  Warning: Empty body for {ep['title']}")
            continue

        content = f"{ep['title']}\n\n{body}"
        filepath.write_text(content, encoding="utf-8")
        print(f"  Saved: {filepath}")

        if idx < end:
            time.sleep(DELAY_SECONDS)

    print(f"\nDone! {count} episodes saved to {output_dir}/")


def main():
    parser = argparse.ArgumentParser(description="Download novel chapters from kakuyomu.jp")
    parser.add_argument("url", help="Kakuyomu work URL (e.g. https://kakuyomu.jp/works/822139839058243554)")
    parser.add_argument("--start", "-s", type=int, default=None, help="First chapter to download (default: 1)")
    parser.add_argument("--end", "-e", type=int, default=None, help="Last chapter to download (default: all)")
    parser.add_argument("--output", "-o", type=str, default="jp", help="Output folder (default: jp)")
    parser.add_argument("--prefix", "-p", default="ch", help="Chapter filename prefix: 001-<prefix>1.txt (default: ch)")
    args = parser.parse_args()

    download_novel(args.url, start=args.start, end=args.end, output_dir=Path(args.output), prefix=args.prefix)


if __name__ == "__main__":
    main()
