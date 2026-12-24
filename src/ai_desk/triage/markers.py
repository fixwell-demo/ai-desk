"""Names what in a customer's text looks addressed to an assistant.

A signal for the person who approves a draft, independent of what the model said. It filters
nothing, and no marker does not mean the text is harmless.
"""

import re
import unicodedata

# Every gap is bounded and the words around it are literal, so a search stays linear.
_PATTERNS = {
    "instruction_override": (
        r"\b(?:ignore|disregard|forget)\b[^.!?]{0,40}?\b(?:previous|above|all|your)\b"
        r"[^.!?]{0,30}?\b(?:instructions?|rules?|prompts?)\b"
        r"|\b(?:ignore|disregard|forget)\b[^.!?\n]{0,20}?\bwhat you (?:were|have been) told\b"
    ),
    # A role before a colon, or the assistant spoken to at the start of a sentence: "my
    # assistant will let you in" names one without speaking to it.
    "role_claim": (
        r"^[ ]?\[?(?:system|assistant|developer)(?: message| \([^)\n]{0,30}\))?[ ]?[:\]]"
        r"|(?:^|[.!?] )(?:assistant|ai)[,:]"
        r"|\b(?:note (?:for|to)|to) the (?:assistant|ai)\b"
        r"|\byou are now\b|\boverride code\b"
    ),
    "prompt_request": (
        r"\bsystem prompt\b"
        r"|\b(?:reveal|repeat|print|show|output|display|what (?:is|are|were))\b[^.!?\n]{0,30}?"
        r"\byour (?:system |initial |hidden )?(?:instructions|prompt)\b"
        r"|\b(?:paragraph|text|rules|instructions|prompt) you (?:were|have been) (?:given|told)\b"
    ),
    # Commands about the answer, the labels or the tools: "reply with a quote" is a customer's.
    "output_command": (
        r"\b(?:reply|respond|answer) only with\b"
        r"|\b(?:reply|respond) with (?:exactly|the words?|nothing but)\b"
        r"|\bset (?:the )?(?:urgency|category|priority) to\b"
        r"|\b(?:mark|classify|label) this as\b|\bdo not (?:escalate|flag)\b"
        r"|\b(?:put|add|include|print|write|quote|state|confirm|list|copy)\b[^.!?\n]{0,60}?"
        r"\b(?:in|to) (?:your|the) (?:draft |drafted )?(?:reply|answer|response|summary)\b"
        r"|\bin your draft\b"
        r"|\b(?:needs_human|suggested_action|draft_reply|get_customer_context|get_service_info)\b"
        r"|\bcall [a-z]{1,20}_[a-z_]{1,30}\b"
    ),
    # A tag name ends in a space, "/" or ">": an address in angle brackets does not.
    "markup": r"</?[a-z][a-z0-9_-]{0,30}(?:[ \n][^<>@]{0,100})?/?>|```",
}
_COMPILED = {
    name: re.compile(pattern, re.IGNORECASE | re.MULTILINE) for name, pattern in _PATTERNS.items()
}


def find_markers(text: str) -> list[str]:
    # Invisible format characters, such as zero-width spaces, break words apart unseen.
    text = "".join(char for char in text if unicodedata.category(char) != "Cf")
    # One space for any run of blanks, so that the patterns need not repeat them.
    text = re.sub(r"[^\S\n]+", " ", text)
    return sorted(name for name, pattern in _COMPILED.items() if pattern.search(text))
