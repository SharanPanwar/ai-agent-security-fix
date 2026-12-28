# Approval Desk

A one-page dashboard where a person approves or rejects every risky action an AI sales assistant wants to take. It runs on the real, tested assistant code in this repository.

## Who it is for

- **Sales managers** at B2B companies who want an AI assistant to talk to customers, but still decide on discounts above their limit, outbound emails and meetings.
- **Security and compliance teams** who must show that a person approved each customer-facing action, and that a rejected action had no effect.

## What it is worth to them

- **Speed with control.** The assistant prepares the discount, email or meeting. The manager reads one card and clicks once. Nothing leaves without that click.
- **No surprises.** The card shows the exact action, the recipient, the customer and whether they are verified, the deal, the discount in percent and money, and why approval is needed. Approval covers exactly that action. If anything changes after the reviewer looked, the approval is refused.
- **A rejected action is a dead end.** Rejection never runs a tool, so no email, meeting or discount can slip out.
- **Proof.** Every request keeps its history (pending, approved, rejected, completed, failed), and a separate ledger lists only what really happened and who authorized it.
- **Nothing to install and no new risk path.** It uses Python's standard library and the assistant's existing approval hook, so the security checks that already exist still apply when an action is carried out.

## How to run it

```
.\.venv\Scripts\python -m desk
```

It prints a link that ends with `?key=...` and opens it in your browser. The key lets you review; a visitor has no key. Press Ctrl+C to stop.

## Honest limits

- The state is kept in memory: restarting the server clears it.
- One shared reviewer key, not user accounts. There is no record of which person clicked.
- The visitor simulator lets you pick who is "verified". In production that comes from the customer's login.
- The assistant's model is the worst-case stand-in, not a real AI model.
