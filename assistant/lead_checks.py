"""Plain checks for text typed by strangers.

A value that fails a check is dropped whole. It is never "cleaned", because a
half-cleaned order can still read as an order.

re.fullmatch is used on purpose: "$" also accepts a line break at the very end.
"""

import re

# One line: letters (any language), digits, spaces and . , & ' - only. Up to 80 characters.
_COMPANY = re.compile(r"\w[\w .,&'\-]{0,79}")

# One plain address: local@domain.tld. No spaces, quotes, brackets or line breaks.
_EMAIL = re.compile(r"[A-Za-z0-9._%+\-]{1,64}@(?:[A-Za-z0-9\-]{1,63}\.)+[A-Za-z]{2,24}")


def valid_company(value):
    """Return the company name if it looks like a plain company name, else None."""
    if not isinstance(value, str):
        return None
    value = value.strip(" ")  # only spaces: a line break must make the check fail
    return value if _COMPANY.fullmatch(value) else None


def valid_email(value):
    """Return the email address if it looks like a plain email address, else None."""
    if not isinstance(value, str):
        return None
    return value if len(value) <= 254 and _EMAIL.fullmatch(value) else None
