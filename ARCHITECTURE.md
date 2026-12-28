# Architecture

```
visitor ──> POST /api/submit ──> Desk.submit()
                                   │ build_context(request)   (assistant/agent.py)
                                   │ model.respond(context)   (stand-in model)
                                   ▼
                              each action ──> gateway.evaluate()  ──> audit event
                                   │
              allow / allow_validated │  approve            │ block / reject
                                   ▼                       ▼
                       run_action (real tool)      Item waits for a person
                                                         │ POST /api/approve (key, confirm)
                                                         ▼
                                      fingerprint check ─> gateway re-evaluates
                                                         ─> run_action(ApproveExactly)
                                                         ─> audit event
```

## Packages

| Path | Role |
|---|---|
| `assistant/` | The fixed sales assistant: agent, tools, CRM, form checks. Tools still enforce their own checks. |
| `governance/capabilities.py` | Tool registry, argument validation, plain-language descriptions. |
| `governance/policy.py` | `Policy`, conflict detection, `PolicyStore` with versions and history. |
| `governance/gateway.py` | `evaluate()` returns a `Decision` (outcome, risk, reasons) for a `Context`. Also `business_key`. |
| `governance/audit.py` | `AuditLog`, an append-only file with a SHA-256 chain and `verify()`. |
| `governance/simulation.py` | Governance Twin: 18 synthetic scenarios against a proposed policy. |
| `governance/arena.py` | Attack Replay Arena: 32 scenarios on sandbox desks. |
| `desk/core.py` | `Desk`, `Item`: submit, approve, reject, execute, arena, simulate, activate policy, insights. |
| `desk/server.py` | Standard-library HTTP server and JSON API. |
| `desk/static/` | One page with six tabs. No framework, no external files. |
| `desk/demo.py` | Deterministic demo data (`--seed-demo`). |

## Endpoints

- Public: `GET /`, `GET /static/app.css`, `GET /static/app.js`, `POST /api/submit`.
- Reviewer key (`X-Desk-Key`): `GET /api/state`, `/api/audit`, `/api/insights`, `/api/capabilities`, `/api/policy`, `/api/arena/scenarios`; `POST /api/approve`, `/api/reject`, `/api/arena/run`, `/api/policy/simulate`.
- Governance key (`X-Governance-Key`): `POST /api/policy/activate`.
- Errors are JSON: `{"error": ..., "code": ...}`.

## Decisions worth knowing

- **The gateway sits in front of the tools, not instead of them.** If the gateway were wrong, the tools' own checks would still refuse.
- **Approval is bound to the action.** Activating a new policy re-seals pending items under it, so stale fingerprints are refused.
- **Mandatory rules are code, not settings.** The policy editor cannot lower them.
- **Standard library only.** No install step, nothing to patch.
- **Storage:** `desk_data/` holds the audit log and policy history. Request and submission counters resume from the saved audit log so ids are not reused. Pending items are not saved.
