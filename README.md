# kakuscrape

A small script to download novel chapters from [kakuyomu.jp](https://kakuyomu.jp) and save them as plain text files.

## Requirements

- Python 3.13+
- [httpx](https://www.python-httpx.org/)
- [Beautiful Soup 4](https://www.crummy.com/software/BeautifulSoup/)

This project uses [uv](https://docs.astral.sh/uv/) for dependency management. Dependencies are listed in `pyproject.toml`.

## Setup

Install dependencies (with uv):

```bash
uv sync
```

Or with pip:

```bash
pip install httpx beautifulsoup4
```

## Usage

```bash
python main.py <url> [options]
```

### Arguments

| Argument           | Description                                              | Default |
| ------------------ | -------------------------------------------------------- | ------- |
| `url`              | Kakuyomu work URL (e.g. `https://kakuyomu.jp/works/...`) | —       |
| `-s`, `--start`    | First chapter to download                                | `1`     |
| `-e`, `--end`      | Last chapter to download                                 | all     |
| `-o`, `--output`   | Output folder                                            | `jp`    |
| `-p`, `--prefix`   | Chapter filename prefix (e.g. `001-ch1.txt`)               | `ch`    |

When using uv, prefix the commands with `uv run`:

```bash
uv run python main.py <url> [options]
```

### Examples

Download every chapter of a novel into the default `jp/` folder:

```bash
python main.py https://kakuyomu.jp/works/822139839058243554
```

Download only chapters 5 through 10:

```bash
python main.py https://kakuyomu.jp/works/822139839058243554 --start 5 --end 10
```

Save chapters into a custom folder:

```bash
python main.py https://kakuyomu.jp/works/822139839058243554 -o output
```

Use a custom filename prefix (produces `001-custom1.txt`, `002-custom2.txt`, etc.):

```bash
python main.py https://kakuyomu.jp/works/822139839058243554 --prefix custom
```

## Output

Each chapter is saved as a UTF-8 text file in the output folder. Files are named by their chapter index, e.g.:

```
jp/
├── 001-ch1.txt
├── 002-ch2.txt
└── ...
```

Each file starts with the episode title, followed by a blank line and the chapter body.

A one-second delay is applied between chapter fetches to be respectful to the site. Already-downloaded files are skipped, so you can re-run the script to resume an interrupted download.

## autoscrape.py (auto-continuation downloader)

For translation projects that keep raw downloads in a `jp/` folder and have a
`wnreader.toml` (with `original_source` pointing at the kakuyomu work URL).
It detects the highest `NNN-` numbered file already in `jp/` (searched
recursively, `.txt` or `.md`, e.g. `jp/chapter05/213-sidestory54.txt`), fetches
the work's table of contents, and downloads everything after that point.

New files are saved as **`jp/NNN-raw.txt`** — the `NNN` index continues the
existing numbering, and the `-raw` suffix marks them as not-yet-translated.
Move/rename them manually after translating.

A sanity check compares the first line of the latest local file against the
kakuyomu TOC title at the same position; on mismatch it aborts (override with
`--force`). Re-running is safe: existing `NNN-raw.txt` files are skipped.

### Setup

Add this alias to `~/.bashrc` (note: `.venv`, and absolute script path so it
works from any project folder):

```bash
alias kakuscrape='/home/s4if/Workspaces/python_work/kakuscrape/.venv/bin/python /home/s4if/Workspaces/python_work/kakuscrape/autoscrape.py'
```

Then reload: `source ~/.bashrc`

### Usage

Run from the translation project folder (the one containing `wnreader.toml`):

```bash
cd /home/s4if/Workspaces/jptranslationproject/twinswordvagabond
kakuscrape              # download all new episodes as jp/NNN-raw.txt
kakuscrape --dry-run    # show what would be downloaded, fetch nothing
kakuscrape --limit 5    # download at most 5 episodes this run
kakuscrape --outdir raw # save somewhere other than jp/ (scanning still uses jp/)
kakuscrape --force      # skip the title sanity check
```

### Example

```
$ kakuscrape --dry-run
Series: Twin Sword Vagabond
Source: https://kakuyomu.jp/works/7667601420162999739
Latest local file: jp/ch101-ch120/102-ch101.txt (index 102)
TOC has 103 episodes
Sanity check OK: 102-ch101.txt -> TOC #102 '第101話'

Pending: 1 episode(s) (#103 to #103) -> jp/NNN-raw.txt
  #103 第102話 -> 103-raw.txt

Dry run: nothing downloaded.
```

If the work is complete and everything is downloaded, it just prints
`Already up to date.`

## Disclaimer

This tool is intended for personal use only. Respect the site's terms of service and the author's rights. Only download content you are permitted to access.
