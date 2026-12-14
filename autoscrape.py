"""autoscrape.py - continuation downloader driven by wnreader.toml + local jp/ state.

Run from a translation project folder that contains:
- wnreader.toml with `original_source` pointing at the kakuyomu work URL
- jp/ with previously downloaded chapters named `NNN-<label>.txt` / `.md`
  (the zero-padded NNN prefix is the 1-based position in the work's TOC)

Downloads every TOC entry after the highest local NNN prefix and saves each as
jp/NNN-raw.txt so new (untranslated) files are easy to tell apart from worked
ones. Move/rename them manually after translating.

Reuses the TOC parsing / body extraction from main.py.

Run with --check-drift (-c) to print every local jp/NNN-* first-line title side
by side with the remote TOC title, flagging MISMATCH / MISSING (gap) / EMPTY /
EXTRA rows so you can tell unintentional drift (failed fetches, bugs) apart
from the author's own updates. Add --mismatches-only (-m) to hide matching rows.

Use --refetch-mismatch (-r) to re-download exactly those broken files
(MISMATCH / EMPTY local): each old file is backed up to bk/bk-<oldname> and
then rewritten in place with the current TOC title + fetched body. Every run
is appended to refetch.log in the project directory.
"""

import argparse
import re
import shutil
import sys
import time
import tomllib
import unicodedata
from collections import namedtuple
from datetime import datetime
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
BK_DIR = Path("bk")
SUFFIX = "raw"
INDEX_RE = re.compile(r"^(\d{3,})-")
REFETCH_LOG_NAME = "refetch.log"
BK_PREFIX = "bk-"

DriftRow = namedtuple("DriftRow", "idx path local_title toc_title status")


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


def collect_local_titles(jp_dir: Path) -> dict[int, tuple[Path, str]]:
    """Map TOC position -> (path, first-line title) for every numbered file in jp/."""
    result: dict[int, tuple[Path, str]] = {}
    for pattern in ("*.txt", "*.md"):
        for path in jp_dir.rglob(pattern):
            match = INDEX_RE.match(path.name)
            if not match:
                continue
            idx = int(match.group(1))
            if idx in result and result[idx][0] != path:
                print(f"Warning: duplicate index {idx:03d}: {result[idx][0]} and {path}")
            try:
                first_line = path.read_text(encoding="utf-8").split("\n", 1)[0].strip()
            except (OSError, UnicodeDecodeError):
                first_line = "<unreadable file>"
            result[idx] = (path, first_line)
    return result


def display_width(text: str) -> int:
    """Terminal cell width (CJK/fullwidth chars count as 2)."""
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in text)


def fit(text: str, width: int) -> str:
    """Truncate to display width (adding '...'), then pad to exactly that width."""
    if display_width(text) > width - 1:
        out, w = "", 0
        for ch in text:
            cw = display_width(ch)
            if w + cw > width - 4:
                break
            out += ch
            w += cw
        text = out + "..."
    return text + " " * (width - display_width(text))


def build_drift_rows(episodes: list[dict], jp_dir: Path) -> tuple[list[DriftRow], dict[str, int], list[tuple[int, Path, str]]]:
    """Compare local titles against the TOC.

    Returns (rows, counts, problems) where rows cover every index from 1 to
    max(highest local index, TOC length). Statuses:
    - MISMATCH  : local first line differs from TOC title. Either a broken
                  earlier fetch/bug, or the author retitled the episode.
    - MISSING   : gap in local numbering <= highest local index -> an earlier
                  download failed or a file was moved/deleted.
    - EMPTY     : local file has no title line (likely a failed fetch).
    - EXTRA     : local file beyond the TOC -> author removed/reordered
                  episodes, or local numbering is off.
    - pending   : TOC entry not downloaded yet (normal, not drift).
    """
    local = collect_local_titles(jp_dir)
    toc = {i: ep["title"].strip() for i, ep in enumerate(episodes, start=1)}
    total = len(toc)
    latest_idx = max(local, default=0)

    counts = {"ok": 0, "mismatch": 0, "missing": 0, "empty": 0, "extra": 0, "pending": 0}
    problems: list[tuple[int, Path, str]] = []
    rows: list[DriftRow] = []

    for idx in range(1, max(latest_idx, total) + 1):
        path, local_title = local.get(idx, (None, ""))
        toc_title = toc.get(idx, "")

        if path is None:
            if not toc_title:
                continue
            if idx > latest_idx:
                status, key = "pending", "pending"
            else:
                status, key = "MISSING (gap)", "missing"
        elif not toc_title:
            status, key = "EXTRA (no TOC entry)", "extra"
        elif not local_title:
            status, key = "EMPTY local", "empty"
        elif local_title == toc_title:
            status, key = "OK", "ok"
        else:
            status, key = "MISMATCH", "mismatch"

        counts[key] += 1
        if path is not None and status not in ("OK",):
            problems.append((idx, path, status))
        rows.append(DriftRow(idx, path, local_title, toc_title, status))

    return rows, counts, problems


def check_drift(episodes: list[dict], jp_dir: Path, mismatches_only: bool = False):
    """Print local jp/NNN-* titles side by side with the remote TOC titles."""
    rows, counts, problems = build_drift_rows(episodes, jp_dir)
    total = len(episodes)
    latest_idx = max((r.idx for r in rows if r.path is not None), default=0)

    wl = min(max(max((display_width(r.local_title) for r in rows if r.path is not None), default=8) + 2, 12), 46)
    wt = min(max(max((display_width(r.toc_title) for r in rows if r.toc_title), default=8) + 2, 12), 46)
    iw = max(len(str(max(latest_idx, total))), 3)

    header = f"{'idx':>{iw}} | {'local file title':<{wl}} | {'TOC title':<{wt}} | status"
    print(header)
    print("-" * display_width(header))

    for r in rows:
        if mismatches_only and r.status == "OK":
            continue
        left = r.local_title if r.path is not None else "<no file>"
        left = left or "<empty>"
        right = r.toc_title or "-"
        print(f"{r.idx:>{iw}} | {fit(left, wl)} | {fit(right, wt)} | {r.status}")

    print("-" * display_width(header))
    print(
        f"{counts['ok']} OK, {counts['mismatch']} mismatch, {counts['missing']} missing (gap), "
        f"{counts['empty']} empty, {counts['extra']} extra, {counts['pending']} not downloaded yet"
    )
    if counts["mismatch"] or counts["empty"]:
        print("Mismatch/empty rows: an earlier fetch may have failed or a bug wrote wrong\n"
              "data -- or the author updated the title. Compare the file body with the site.")
    if counts["missing"]:
        print("Gaps: earlier downloads failed or files were moved; local numbering has holes.")
    if counts["extra"]:
        print("Extra rows: local files beyond the TOC -> author removed/reordered episodes\n"
              "or local numbering is off.")
    if problems:
        print("\nProblem files:")
        for idx, path, status in problems:
            print(f"  #{idx:03d} [{status}] {path}")


def append_refetch_log(entries: list[str]):
    """Append this run's data to refetch.log (create it if missing).

    Format:
        == YYYY-MM-DD HH:MM:SS ==
        <entries, one file per block>
        -- end --
    """
    log_path = Path(REFETCH_LOG_NAME)
    existed = log_path.exists()
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with log_path.open("a", encoding="utf-8") as f:
        f.write(f"== {stamp} ==\n")
        for line in entries:
            f.write(line + "\n")
        f.write("-- end --\n")
    print(f"\nLog: {'appended to' if existed else 'created'} {log_path} ({len(entries)} entry lines)")


def refetch_mismatches(client: httpx.Client, work_id: str, episodes: list[dict], jp_dir: Path, dry_run: bool = False):
    """Re-download files whose local title mismatches the TOC (MISMATCH/EMPTY).

    Each target is backed up to bk/bk-<oldname> and then rewritten in place
    with the current TOC title + fetched body. All outcomes are appended to
    refetch.log.
    """
    rows, counts, _ = build_drift_rows(episodes, jp_dir)
    targets = [r for r in rows if r.path is not None and r.status in ("MISMATCH", "EMPTY local")]

    if not targets:
        print("No mismatched/empty local files to refetch.")
        return

    print(f"\n{len(targets)} file(s) to refetch:")
    for r in targets:
        print(f"  #{r.idx:03d} [{r.status}] {r.path}")
    if dry_run:
        print("\nDry run: nothing refetched.")
        return

    entries: list[str] = []
    refetched = failed = 0
    total = len(targets)

    for n, r in enumerate(targets, start=1):
        ep = episodes[r.idx - 1]
        ep_url = f"{BASE_URL}/works/{work_id}/episodes/{ep['id']}"
        print(f"\n[{n}/{total}] #{r.idx:03d} Refetching: {r.path}")
        print(f"  local : '{r.local_title or '<empty>'}'")
        print(f"  TOC   : '{r.toc_title}'")

        entry = [
            f"#{r.idx:03d} {r.path}",
            f"  status    : {r.status}",
            f"  old title : {r.local_title or '<empty>'}",
            f"  TOC title : {r.toc_title}",
            f"  url       : {ep_url}",
        ]

        try:
            ep_html = fetch_page(client, ep_url)
        except httpx.HTTPError as e:
            print(f"  Error fetching episode: {e}")
            entry.append(f"  result    : FAILED fetch ({e})")
            entries.extend(entry)
            failed += 1
            continue

        body = extract_episode_body(ep_html)
        if not body:
            print("  Warning: Empty body; file left untouched.")
            entry.append("  result    : FAILED empty body (file left untouched)")
            entries.extend(entry)
            failed += 1
            continue

        backup = BK_DIR / f"{BK_PREFIX}{r.path.name}"
        backup.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(r.path, backup)
        r.path.write_text(f"{r.toc_title}\n\n{body}", encoding="utf-8")
        new_title = r.path.read_text(encoding="utf-8").split("\n", 1)[0].strip()
        verified = new_title == r.toc_title

        print(f"  Backup: {backup}")
        print(f"  Rewrote: {r.path}")
        if not verified:
            print("  Warning: title verification after rewrite failed")
        entry.extend([
            f"  new title : {new_title}",
            f"  backup    : {backup}",
            "  result    : OK" if verified else "  result    : REWROTE (title verification failed)",
        ])
        entries.extend(entry)
        refetched += 1

        if n < total:
            time.sleep(DELAY_SECONDS)

    print(f"\nDone! refetched={refetched} failed={failed}")
    append_refetch_log(entries)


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
    parser.add_argument("--check-drift", "-c", action="store_true", help="Compare every local jp/NNN-* title against the remote TOC side by side, then exit (no downloads)")
    parser.add_argument("--mismatches-only", "-m", action="store_true", help="With --check-drift: hide rows whose titles match")
    parser.add_argument("--refetch-mismatch", "-r", action="store_true", help="Re-download files whose local title mismatches the TOC (MISMATCH/EMPTY). Backs up each old file to bk/bk-<name>, rewrites in place, and appends a report to refetch.log. Combine with --dry-run to only list targets")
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

    if args.check_drift:
        check_drift(episodes, JP_DIR, mismatches_only=args.mismatches_only)
        return

    if args.refetch_mismatch:
        refetch_mismatches(client, work_id, episodes, JP_DIR, dry_run=args.dry_run)
        return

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
