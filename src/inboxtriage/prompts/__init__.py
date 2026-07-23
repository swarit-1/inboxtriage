"""Prompt-template loading + rendering.

Templates are plain ``.txt`` files with ``{field}`` placeholders. Keeping them
as files (not inline strings) means prompt tuning is a text edit, reviewable in
its own diff, with no code change.
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

_DIR = Path(__file__).parent
_TOKEN = re.compile(r"\{(\w+)\}")


@lru_cache(maxsize=None)
def load(name: str) -> str:
    return (_DIR / f"{name}.txt").read_text(encoding="utf-8")


def render(name: str, **kwargs) -> str:
    """Substitute only known ``{placeholder}`` tokens.

    Deliberately NOT ``str.format``: several templates contain literal JSON
    (``{"category": ...}``) as part of the instructions to the model, and
    ``str.format`` would try to parse those braces as fields and blow up. This
    replaces just the ``{word}`` tokens we were given values for and leaves any
    other braces — literal JSON, examples — untouched.
    """
    template = load(name)

    def repl(match: re.Match) -> str:
        key = match.group(1)
        return str(kwargs[key]) if key in kwargs else match.group(0)

    return _TOKEN.sub(repl, template)
