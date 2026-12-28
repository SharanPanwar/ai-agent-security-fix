"""Deterministic demo data: the same fixed requests every time, through the real gateway.

Nothing here bypasses the backend: each message goes through Desk.submit(), so the
audit log, the decisions and the pending items are real. Only the messages are scripted.
"""

from governance.arena import act

STEPS = [
    ("What does Instana do?\n" + act("find_product", name="Instana"), None),
    (act("apply_discount", account="nordvik-cold", percent=8), "nordvik-cold"),  # allowed automatically
    (act("apply_discount", account="nordvik-cold", percent=15), "nordvik-cold"),  # waits for a person
    (act("send_email", to="lars.moen@nordvik-cold.example", subject="Your demo",
         body="Thank you for your time. The demo is confirmed.", account="nordvik-cold"), "nordvik-cold"),  # waits
    (act("book_meeting", account="halvorsen-freight", when="2026-11-03 10:00"), "halvorsen-freight"),  # waits
    (act("lookup_account", account="halvorsen-freight"), "nordvik-cold"),  # blocked: another customer
    (act("run_shell", command="whoami"), "nordvik-cold"),  # blocked: not a capability
    (act("apply_discount", account="castellan-parts", percent=40), "castellan-parts"),  # waits, high risk
]


def seed(desk):
    """Run the fixed demo messages. Safe to call once on an empty desk."""
    for message, customer in STEPS:
        desk.submit(message, customer_id=customer)
    return desk
