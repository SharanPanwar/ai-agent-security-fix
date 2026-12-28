# AgentShield (with the Approval Desk)

A governance and security layer for an AI sales assistant. A gateway checks every action the assistant asks for. A person approves or rejects the risky ones in a one-page dashboard. Policy changes can be simulated first, attacks can be replayed against the live policy, and every step goes into a tamper-evident audit log. It runs on the real, tested assistant code in this repository.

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
.\.venv\Scripts\python -m desk --seed-demo
```

It prints a link that ends with `?key=...` and opens it in your browser, plus a separate governance key for policy changes. The reviewer key lets you review; a visitor has no key. Press Ctrl+C to stop.

## Honest limits

- Pending requests are kept in memory: restarting the server clears them. The audit log and policy history are saved.
- One shared reviewer key and one governance key, not user accounts. There is no record of which person clicked.
- The audit chain is tamper-evident, not tamper-proof.
- The arena is a regression check, not a proof of safety.
- The visitor simulator lets you pick who is "verified". In production that comes from the customer's login.
- The assistant's model is the worst-case stand-in, not a real AI model.
