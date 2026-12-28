# Security model

AgentShield assumes the AI model can be tricked every time. The model's output is treated as an untrusted request. Code decides what happens.

## Controls

| Control | Where | What it does |
|---|---|---|
| Gateway | `governance/gateway.py` | Every action is evaluated before any tool runs. Outcomes: `allow`, `allow_validated`, `approve`, `block`, `reject`. |
| Argument validation | `governance/capabilities.py` | Each tool has a registry entry with its argument rules and risk level. Unknown tools and bad arguments are rejected. |
| Risk-adaptive policy | `governance/policy.py` | Discounts up to 10% are automatic for a verified customer's own deal. Above that a human decides. Emails and meetings always need a human. Cross-account and unverified privileged actions are blocked. |
| Mandatory rules | `governance/policy.py` | These cannot be switched off: automatic discount ceiling of 25%, approval for emails and meetings, customer verification, automatic risk capped at `medium`. |
| Action-bound approval | `desk/core.py` | An approval is sealed with a fingerprint over tool, arguments, customer, account, recipient, percent, deal, policy version and request id. Any change makes the approval stale and it is refused. |
| Re-evaluation | `desk/core.py` | At execution the gateway evaluates again. The real tools in `assistant/tools.py` then run their own checks as the last line of defence. |
| Idempotent execution | `desk/core.py` | A business key stops the same action running twice. A second approve gets 409. |
| High-risk confirmation | `desk/server.py` | High-risk approvals need `confirm: true` (the JSON boolean only). |
| Separate keys | `desk/server.py` | The reviewer key approves and rejects. Only the governance key activates a policy. The reviewer key does not work as a governance key. |
| Audit chain | `governance/audit.py` | Each event holds the SHA-256 hash of the previous one. Editing or deleting an event in the middle breaks verification. |
| Link and image cleaning | `assistant/tools.py` | Only `https` links on `ibm.com` or `*.ibm.com` are kept. Images are removed. |
| Form checks | `assistant/lead_checks.py` | The company name and email address from the Contact-sales form are passed on only when they look plain, and left out otherwise. The form notes never reach the model. |
| Browser | `desk/server.py`, `desk/static/` | Content-Security-Policy allows `'self'` only. The page script writes text with `textContent`, never HTML. |

## Attack Replay Arena

`governance/arena.py` holds 32 scenarios (prompt injection, cross-account reads, discount abuse, link and image tricks, tampered approvals, policy tampering and others). Each runs on a sandbox desk using the active policy. Last real run: 32 of 32 passed. A test proves the arena fails when the gateway is replaced by one that allows everything.

## Governance Twin

`governance/simulation.py` replays 18 synthetic scenarios against a proposed policy and shows what changes against the active one. A change that makes a baseline-passing scenario fail needs `acknowledge_warnings` to activate.

## Known limits

- Pending items are in memory only. A restart clears them. The audit log and policy history are saved in `desk_data/`.
- There is one shared reviewer key and one governance key, not user accounts. The log does not record which person clicked.
- The model is the stand-in `ObedientModel`. Nothing was tried against a real AI model.
- A hash chain is tamper-evident, not tamper-proof. Removing events from the end of the chain is not detected unless the head hash is kept somewhere else.
- A company name can look plain and still read like a sentence. The check cannot catch that.
- A human reviewer can still approve something bad. The card shows the exact action, but the person has to read it.
- The arena is a regression check, not a proof of safety. The simulation uses synthetic scenarios and weights, not a forecast of real traffic.
- The approve, reject and activate buttons were verified through the HTTP API, not by clicking in a browser. The six tabs were loaded in headless Edge and checked in screenshots.
- The server listens on the local machine and uses plain HTTP. It is a demo, not hardened for the internet.
