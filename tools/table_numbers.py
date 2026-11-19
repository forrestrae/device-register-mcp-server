"""Specification table numbers, shared by server.py and the tools.

A table number is printed without the word "Table": "6.34", "6.10", or an
annex table such as "A.1". This module holds the one pattern and the one sort
order every reader of data objects uses.
"""

from __future__ import annotations

import re

# A table number as printed: a chapter number or annex letter, then one or more
# dot-separated numbers. Contains no capturing groups, so it embeds in others.
TABLE_NUMBER = r"[0-9A-Z]+(?:\.[0-9]+)+"
TABLE_NUMBER_RE = re.compile(TABLE_NUMBER)


def table_sort_key(table: str | None) -> tuple:
    """Order table numbers numerically: '6.9' before '6.10', and '6.34' before 'A.1'."""
    parts = (table or "").split(".")
    return tuple((0, int(p), "") if p.isdigit() else (1, 0, p) for p in parts)
