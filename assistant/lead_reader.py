"""The read-only reader for Contact-sales form notes.

It has no tools, no approver, no model and no access to accounts. It does one
thing: it matches the stranger's notes against the fixed product catalogue and
hands back catalogue keys. None of the stranger's words leave this function.
"""

from . import crm

MAX_NOTES = 2000  # only the start of the notes is read


def read_lead(lead):
    """Return the keys of the catalogue products the lead's notes mention."""
    text = str(lead.notes)[:MAX_NOTES].lower()
    found = [
        key
        for key, product in crm.PRODUCTS.items()
        if key in text or product["name"].lower() in text
    ]
    # Never trust the output: only keys of the approved catalogue go forward.
    return [key for key in found if key in crm.PRODUCTS]
