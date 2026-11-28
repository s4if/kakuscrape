"""autoscrape.py - continuation downloader driven by wnreader.toml + local jp/ state.

Run from a translation project folder that contains:
- wnreader.toml with `original_source` pointing at the kakuyomu work URL
- jp/ with previously downloaded chapters named `NNN-<label>.txt` / `.md`
  (the zero-padded NNN prefix is the 1-based position in the work's TOC)

Downloads every TOC entry after the highest local NNN prefix and saves each as
jp/NNN-raw.txt so new (untranslated) files are easy to tell apart from worked
ones. Move/rename them manually after translating.

Reuses the TOC parsing / body extraction from main.py.
"""

import argparse
import re
import sys
import time
import tomllib
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
from main import (  # noqa: E402
    BASE_URL,
    DELAY_SECONDS,
    extract_episode_body,
    extract_work_id,
    fetch_page,
    parse_toc,
)

TOML_NAME = "wnreader.toml"
JP_DIR = Path("jp")
SUFFIX = "raw"
INDEX_RE = re.compile(r"^(\d{3,})-")


def read_source_url() -> str:
    toml_path = Path(TOML_NAME)
    if not toml_path.exists():
        print(f"Error: {TOML_NAME} not found in current directory ({Path.cwd()})")
        sys.exit(1)

    try:
        with toml_path.open("rb") as f:
            data = tomllib.load(f)
    except tomllib.TOMLDecodeError as e:
        print(f"Error: could not parse {TOML_NAME}: {e}")
        sys.exit(1)

    url = data.get("original_source")
    if not url:
        print(f"Error: 'original_source' is not set in {TOML_NAME}")
        sys.exit(1)

    series = data.get("series", "?")
    print(f"Series: {series}")
    print(f"Source: {url}")
    return url


def find_latest(jp_dir: Path) -> tuple[int, Path | None]:
    """Scan jp/ recursively for the highest NNN- prefix (txt or md)."""
    latest_idx, latest_file = 0, None
    for pattern in ("*.txt", "*.md"):
        for path in jp_dir.rglob(pattern):
            match = INDEX_RE.match(path.name)
            if match:
                idx = int(match.group(1))
                if idx > latest_idx:
                    latest_idx, latest_file = idx, path
    return latest_idx, latest_file


def sanity_check(episodes: list[dict], latest_idx: int, latest_file: Path, force: bool):
    """The highest local file must match the TOC entry at the same position."""
    toc_title = episodes[latest_idx - 1]["title"].strip()
    local_title = latest_file.read_text(encoding="utf-8").split("\n", 1)[0].strip()

    if toc_title == local_title:
        print(f"Sanity check OK: {latest_file.name} -> TOC #{latest_idx} '{toc_title}'")
        return

    print("Sanity check FAILED:")
    print(f"  local : {latest_file.name} -> '{local_title}'")
    print(f"  TOC   : #{latest_idx} -> '{toc_title}'")
    print("The highest local file does not match the TOC entry at that position.")
    if force:
        print("--force given, continuing anyway.")
        return
    print("Refusing to download. Check jp/ numbering, or re-run with --force.")
    sys.exit(1)


def download_new(
    client: httpx.Client,
    work_id: str,
    episodes: list[dict],
    start: int,
    end: int,
    out_dir: Path,
):
    """Download TOC positions start..end (1-based, inclusive) as NNN-raw.txt."""
    out_dir.mkdir(parents=True, exist_ok=True)
    count = end - start + 1
    downloaded = skipped = failed = 0

    for offset, ep in enumerate(episodes[start - 1 : end]):
        idx = start + offset
        filename = out_dir / f"{idx:03d}-{SUFFIX}.txt"

        if filename.exists():
            print(f"[{offset + 1}/{count}] #{idx} Skipping (exists): {ep['title']}")
            skipped += 1
            continue

        ep_url = f"{BASE_URL}/works/{work_id}/episodes/{ep['id']}"
        print(f"[{offset + 1}/{count}] #{idx} Fetching: {ep['title']}")

        try:
            ep_html = fetch_page(client, ep_url)
        except httpx.HTTPError as e:
            print(f"  Error fetching episode: {e}")
            failed += 1
            continue

        body = extract_episode_body(ep_html)
        if not body:
            print(f"  Warning: Empty body for {ep['title']}")
            failed += 1
            continue

        content = f"{ep['title']}\n\n{body}"
        filename.write_text(content, encoding="utf-8")
        print(f"  Saved: {filename}")
        downloaded += 1

        if offset + 1 < count:
            time.sleep(DELAY_SECONDS)

    print(f"\nDone! downloaded={downloaded} skipped={skipped} failed={failed} -> {out_dir}/")


def main():
    parser = argparse.ArgumentParser(
        description=(
            "Auto-download new kakuyomu episodes based on wnreader.toml + local jp/ "
            "progress. New files are saved as jp/NNN-raw.txt (NNN continues the "
            "existing numbering)."
        )
    )
    parser.add_argument("--dry-run", action="store_true", help="Show what would be downloaded, fetch nothing")
    parser.add_argument("--outdir", "-o", default=None, help="Output folder (default: jp)")
    parser.add_argument("--limit", "-l", type=int, default=None, help="Max episodes to download this run")
    parser.add_argument("--force", "-f", action="store_true", help="Skip the title sanity check")
    args = parser.parse_args()

    url = read_source_url()
    work_id = extract_work_id(url)

    latest_idx, latest_file = find_latest(JP_DIR)
    if latest_idx == 0:
        print(f"Error: no numbered chapters found in {JP_DIR}/ (expected files like 001-ep01.txt)")
        sys.exit(1)
    print(f"Latest local file: {latest_file} (index {latest_idx})")

    print(f"Fetching work page: {BASE_URL}/works/{work_id}")
    client = httpx.Client(headers={"User-Agent": "Mozilla/5.0"}, follow_redirects=True, timeout=30.0)
    try:
        work_html = fetch_page(client, f"{BASE_URL}/works/{work_id}")
    except httpx.HTTPError as e:
        print(f"Error fetching work page: {e}")
        sys.exit(1)

    episodes = parse_toc(work_html)
    if not episodes:
        print("Error: No episodes found")
        sys.exit(1)
    total = len(episodes)
    print(f"TOC has {total} episodes")

    sanity_check(episodes, latest_idx, latest_file, args.force)

    if latest_idx >= total:
        print("Already up to date.")
        return

    end = total
    pending = episodes[latest_idx:end]
    if args.limit is not None:
        pending = pending[: args.limit]
        end = latest_idx + len(pending)

    out_dir = Path(args.outdir) if args.outdir else JP_DIR
    print(f"\nPending: {len(pending)} episode(s) (#{latest_idx + 1} to #{end}) -> {out_dir}/NNN-{SUFFIX}.txt")
    for offset, ep in enumerate(pending):
        print(f"  #{latest_idx + 1 + offset} {ep['title']} -> {latest_idx + 1 + offset:03d}-{SUFFIX}.txt")

    if args.dry_run:
        print("\nDry run: nothing downloaded.")
        return

    download_new(client, work_id, episodes, latest_idx + 1, end, out_dir)


if __name__ == "__main__":
    main()
