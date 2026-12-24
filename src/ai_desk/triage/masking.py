"""Masks contact details before an inquiry is stored: stored runs are shown publicly later.

Phone numbers are recognised by shape: a "+" prefix, a bracketed area code, a leading 0 with
at least nine digits, a 3-4 digit group with an optional area code, or seven or more digits in
a row. Prices, years, dates and house numbers have none of these shapes. A 3-4 group straight
after a currency marker is read as an amount.
"""

import re

from ai_desk.triage.schemas import Inquiry

# The characters an address may hold before the "@". The look-behind makes a match start only
# where such a run starts, which keeps the search linear in long text.
_LOCAL = r"[\w.!#$%&'*+/=?^`{|}~-]"
_EMAIL = re.compile(rf"(?<!{_LOCAL})({_LOCAL}+)[ \t]{{0,3}}@[ \t]{{0,3}}([\w-]+(?:\.[\w-]+)+)")

# Any white space, dot, hyphen, dash or minus sign; up to three between two groups.
_SEP = r"[\s.\-\u2010-\u2015\u2212]"
_PHONE = re.compile(
    rf"""(?<!\d)(?:
        \+{_SEP}{{0,3}}\d (?:{_SEP}{{0,3}}\(?\d\)?){{6,14}}
      | \(\d{{3,5}}\) {_SEP}{{0,3}} \d{{3,4}} (?:{_SEP}{{0,3}}\d{{2,4}}){{0,3}}
      | (?=(?:{_SEP}{{0,3}}\d){{9}}) 0\d{{1,4}} (?:{_SEP}{{0,3}}\d{{2,4}}){{2,4}}
      | (?P<local> (?:\d{{3}}{_SEP}{{1,3}})? \d{{3}}{_SEP}{{1,3}}\d{{4}})
      | \d{{7,15}}
    )(?!\d)""",
    re.VERBOSE,
)
_CURRENCY_BEFORE = re.compile(r"(?:[$€£]|\b(?:USD|EUR|GBP))[ ]?(?:\d+[ ]?-[ ]?)?\Z", re.IGNORECASE)


def _mask_phone(match: re.Match[str]) -> str:
    start = match.start()
    if match["local"] and _CURRENCY_BEFORE.search(match.string[max(0, start - 16) : start]):
        return match[0]
    digits = re.sub(r"\D", "", match[0])
    return f"***-**{digits[-2:]}"


def _mask_email(match: re.Match[str]) -> str:
    local, domain = match[1], match[2]
    return match[0] if not local.strip("*") else f"{local[0]}***@{domain}"


def mask_text(text: str) -> str:
    # Addresses first: their local part may hold a number.
    text = _EMAIL.sub(_mask_email, text)
    return _PHONE.sub(_mask_phone, text)


def mask_inquiry(inquiry: Inquiry) -> dict[str, object]:
    email = inquiry.customer_email
    return {
        "channel": inquiry.channel,
        "subject": mask_text(inquiry.subject),
        "body": mask_text(inquiry.body),
        "customer_email": mask_text(email) if email else None,
    }
