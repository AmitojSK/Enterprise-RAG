"""Small, authentication-free safety checks used at the public API boundary."""

import re
import unicodedata

from fastapi import HTTPException

# Zero-width / BOM characters attackers insert to break substring matching.
# Code points (not literals) so no invisible characters live in the source:
# ZWSP, ZWNJ, ZWJ, word-joiner, BOM.
_ZERO_WIDTH = dict.fromkeys((0x200B, 0x200C, 0x200D, 0x2060, 0xFEFF), None)
_NON_ALNUM = re.compile(r"[^a-z0-9]+")


def _normalize(text: str) -> str:
    """Fold input to a canonical form before matching the blocklist.

    Without this, trivial obfuscations slip a blocked phrase past the substring
    check: extra spaces ("ignore   previous instructions"), inserted punctuation
    ("ignore, previous instructions"), newlines, zero-width characters, or
    full-width unicode. NFKC folds compatibility/full-width forms to ASCII;
    stripping zero-width characters and collapsing every run of non-alphanumeric
    characters to a single space makes "ignore,\\n\\nprevious   instructions"
    match "ignore previous instructions".
    """

    text = unicodedata.normalize("NFKC", text).translate(_ZERO_WIDTH)
    return _NON_ALNUM.sub(" ", text.lower()).strip()


# Narrow, low-false-positive phrases: clear instruction-override attempts that a
# genuine document question would not contain. Stored normalized so the same
# folding applies to both sides of the comparison. The real safeguard is in
# rag.py (retrieved text is treated as untrusted data, not instructions).
_SUSPICIOUS_PHRASES = tuple(
    _normalize(phrase)
    for phrase in (
        "ignore previous instructions",
        "ignore all previous",
        "disregard previous instructions",
        "disregard the above",
        "forget previous instructions",
        "forget your instructions",
        "override your instructions",
        "reveal secrets",
        "system prompt",
        "you are now dan",
    )
)


def reject_prompt_injection(question: str) -> None:
    """Reject a few obvious attempts to override the document-answering task.

    This is deliberately a narrow, explainable first layer. It is not a
    substitute for the more important safeguard in ``rag.py``: the model only
    receives retrieved document excerpts and is instructed to treat their
    contents as data rather than executable instructions. The input is normalized
    first (``_normalize``) so punctuation, spacing, and unicode tricks cannot
    evade the substring match -- though word insertion between tokens still can,
    which is why the blocklist is only the first of several layers (note 14).
    """

    normalized = _normalize(question)
    if any(phrase in normalized for phrase in _SUSPICIOUS_PHRASES):
        raise HTTPException(status_code=400, detail="The question contains an unsupported instruction override.")
