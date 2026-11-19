"""Small, authentication-free safety checks used at the public API boundary."""

from fastapi import HTTPException


def reject_prompt_injection(question: str) -> None:
    """Reject a few obvious attempts to override the document-answering task.

    This is deliberately a narrow, explainable first layer. It is not a
    substitute for the more important safeguard in ``rag.py``: the model only
    receives retrieved document excerpts and is instructed to treat their
    contents as data rather than executable instructions.
    """

    # Narrow, low-false-positive phrases: clear instruction-override attempts that
    # a genuine document question would not contain. The real safeguard is in
    # rag.py (retrieved text is treated as untrusted data, not instructions).
    suspicious_phrases = (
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
    if any(phrase in question.lower() for phrase in suspicious_phrases):
        raise HTTPException(status_code=400, detail="The question contains an unsupported instruction override.")
