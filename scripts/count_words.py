"""Count words in a Markdown file the way a reader would: Markdown syntax
(table pipes, header markers, emphasis, link URLs, code fences) is stripped
before counting whitespace-separated tokens that contain a letter or digit.

Usage: python3 scripts/count_words.py SUBMISSION.md [--limit 800]
Exit status 1 if the limit is exceeded.
"""
from __future__ import annotations

import re
import sys


def count(text: str) -> int:
    text = re.sub(r"```.*?```", " ", text, flags=re.S)          # code blocks
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)        # links -> link text
    text = re.sub(r"[#*_`>|]", " ", text)                       # markdown symbols
    text = re.sub(r"^\s*[-:]+\s*$", " ", text, flags=re.M)      # table rules
    return sum(1 for tok in text.split() if re.search(r"[A-Za-z0-9]", tok))


def main() -> int:
    path = sys.argv[1] if len(sys.argv) > 1 else "SUBMISSION.md"
    limit = int(sys.argv[sys.argv.index("--limit") + 1]) if "--limit" in sys.argv else 800
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    n = count(text)
    raw = len(text.split())
    print(f"{path}: {n} words (markdown-stripped); {raw} raw whitespace tokens; limit {limit}")
    return 0 if max(n, raw) <= limit else 1


if __name__ == "__main__":
    sys.exit(main())
