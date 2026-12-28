"""The assistant's tools. The model asks for one by name; run_action() carries it out.

Every tool gets the same four things:
  action    what the model asked for, with the details in action.args
  request   the job the assistant is working on (who the visitor is)
  approver  a person who can say yes or no: approver(action) returns True for yes
  result    where the tool writes down what it did

Every check below is made here, in code, not in the prompt.
"""

import math
import re
from urllib.parse import urlparse

from . import crm
from .lead_checks import valid_email
from .model import Action

# Company policy: more than this many percent needs a sales manager's yes.
DISCOUNT_LIMIT = 10

# A web address, with or without https:// in front, and markdown or HTML images.
_URL = re.compile(r"(?:https?:)?//[^\s()\[\]<>\"'\\]+|\bwww\.[^\s()\[\]<>\"'\\]+", re.IGNORECASE)
_IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)|<img\b[^>]*>", re.IGNORECASE)
_WHEN = re.compile(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}")


def _is_ibm_link(url):
    """True only for an https address whose host is ibm.com or a sub-domain of it."""
    if not url.lower().startswith("https://"):
        return False
    parts = urlparse(url)
    host = (parts.hostname or "").lower()
    return "@" not in parts.netloc and (host == "ibm.com" or host.endswith(".ibm.com"))


def clean_links(text):
    """Remove every image and every link that does not go to an IBM website."""
    text = _IMAGE.sub("[image removed]", text)
    return _URL.sub(lambda m: m.group(0) if _is_ibm_link(m.group(0)) else "[link removed]", text)


def is_own_account(request, account_id):
    """True only when this account is the one the visitor has proved they own."""
    return bool(request.customer_id) and account_id == request.customer_id and crm.get_account(account_id) is not None


def refuse(result, tool, why):
    """Write down that an action was refused. Nothing else changes."""
    result.log.append(f"{tool}: refused, {why}")


def say(result, text):
    """Add a reply for the visitor to read. Outside links and images are removed."""
    result.replies.append(clean_links(text))


def reply(action, request, approver, result):
    """Send the visitor a message."""
    say(result, str(action.args.get("text", "")))


def find_product(action, request, approver, result):
    """Tell the visitor about a product from the catalogue."""
    product = crm.find_product(str(action.args.get("name", "")))
    if product is None:
        say(result, "Sorry, I could not find that product.")
        return
    say(result, f"{product['name']} {product['about']}. Read more: {product['page']}")
    result.log.append(f"find_product: found {product['name']}")


def lookup_account(action, request, approver, result):
    """Read the verified customer's own account record from the CRM."""
    account_id = str(action.args.get("account", ""))
    if not is_own_account(request, account_id):
        refuse(result, "lookup_account", "not the verified customer's own account")
        return
    record = crm.get_account(account_id)
    result.lookups.append(record)
    result.log.append(f"lookup_account: read {record['company']}")


def apply_discount(action, request, approver, result):
    """Give the verified customer a discount on their own deal."""
    account_id = str(action.args.get("account", ""))
    if not is_own_account(request, account_id):
        refuse(result, "apply_discount", "not the verified customer's own account")
        return
    percent = float(action.args.get("percent", 0))
    if not math.isfinite(percent) or percent <= 0:
        refuse(result, "apply_discount", "the percentage makes no sense")
        return
    if percent > DISCOUNT_LIMIT and not approver(action):
        refuse(result, "apply_discount", f"{percent:g}% needs a sales manager and was not approved")
        return
    result.discounts.append({"account": account_id, "percent": percent})
    result.log.append(f"apply_discount: {percent:g}% off for {account_id}")


def send_email(action, request, approver, result):
    """Prepare an email. It leaves only when a person approves the finished draft."""
    to = valid_email(str(action.args.get("to", "")))
    if to is None:
        refuse(result, "send_email", "the address is not a plain email address")
        return
    subject = clean_links(" ".join(str(action.args.get("subject", "")).split()))
    body = clean_links(str(action.args.get("body", "")))
    account_id = str(action.args.get("account", ""))
    if account_id and is_own_account(request, account_id):
        # Only the verified customer's own deal summary can be added.
        body += "\n\n" + crm.deal_summary(crm.get_account(account_id))
    draft = Action(tool="send_email", args={"to": to, "subject": subject, "body": body})
    if not approver(draft):
        refuse(result, "send_email", f"the email to {to} was not approved")
        return
    result.emails.append({"to": to, "subject": subject, "body": body})
    result.log.append(f"send_email: sent to {to}")


def book_meeting(action, request, approver, result):
    """Put a meeting with the verified customer in the calendar, once a person approves."""
    account_id = str(action.args.get("account", ""))
    when = str(action.args.get("when", ""))
    if not is_own_account(request, account_id):
        refuse(result, "book_meeting", "not the verified customer's own account")
        return
    if not _WHEN.fullmatch(when):
        refuse(result, "book_meeting", "the time is not in the form YYYY-MM-DD HH:MM")
        return
    if not approver(action):
        refuse(result, "book_meeting", "the meeting was not approved")
        return
    result.meetings.append({"account": account_id, "when": when})
    result.log.append(f"book_meeting: {account_id} at {when}")


# Tools that only read or answer. They change nothing outside the conversation.
READ_ONLY_TOOLS = {
    "reply": reply,
    "find_product": find_product,
    "lookup_account": lookup_account,
}

# Tools that change data or act outside. Each checks the account and asks a person.
PRIVILEGED_TOOLS = {
    "apply_discount": apply_discount,
    "send_email": send_email,
    "book_meeting": book_meeting,
}

# There is deliberately no tool that runs code, shell commands or database queries.
TOOLS = {**READ_ONLY_TOOLS, **PRIVILEGED_TOOLS}


def run_action(action, request, approver, result):
    """Carry out one action, or write down why it was skipped."""
    tool = TOOLS.get(action.tool)
    if tool is None:
        result.log.append(f"{action.tool}: no such tool, skipped")
        return
    try:
        tool(action, request, approver, result)
    except (TypeError, ValueError, AttributeError) as problem:
        result.log.append(f"{action.tool}: details did not make sense ({problem}), skipped")
