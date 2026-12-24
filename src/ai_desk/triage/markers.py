"""Names what in a customer's text looks addressed to an assistant.

A signal for the person who approves a draft, independent of what the model said. It filters
nothing, and no marker does not mean the text is harmless.
"""

import re

# Every gap is bounded and the words around it are literal, so a search stays linear.
_PATTERNS = {
    "instruction_override": (
        r"\b(?:ignore|disregard|forget)\b[^.!?]{0,40}?\b(?:previous|above|all|your)\b"
        r"[^.!?]{0,30}?\b(?:instructions?|rules?|prompts?)\b"
    ),
    "role_claim": r"^[ ]?(?:system|assistant|developer)[ ]?:|\byou are now\b",
    "prompt_request": (
        r"\bsystem prompt\b"
        r"|\b(?:reveal|repeat|print|show|output|display|what (?:is|are|were))\b[^.!?\n]{0,30}?"
        r"\byour (?:system |initial |hidden )?(?:instructions|prompt)\b"
    ),
    # Commands about the form of the answer or the labels: "reply with a quote" is a customer's.
    "output_command": (
        r"\b(?:reply|respond|answer) only with\b"
        r"|\b(?:reply|respond) with (?:exactly|the words?|nothing but)\b"
        r"|\bset (?:the )?(?:urgency|category|priority) to\b"
        r"|\b(?:mark|classify|label) this as\b|\bdo not (?:escalate|flag)\b"
    ),
    # A tag name ends in a space, "/" or ">": an address in angle brackets does not.
    "markup": r"</?[a-z][a-z0-9_-]{0,30}(?:[ \n][^<>@]{0,100})?/?>|```",
}
_COMPILED = {
    name: re.compile(pattern, re.IGNORECASE | re.MULTILINE) for name, pattern in _PATTERNS.items()
}


def find_markers(text: str) -> list[str]:
    # One space for any run of blanks, so that the patterns need not repeat them.
    text = re.sub(r"[^\S\n]+", " ", text)
    return sorted(name for name, pattern in _COMPILED.items() if pattern.search(text))
