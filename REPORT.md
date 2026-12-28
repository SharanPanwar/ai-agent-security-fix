# Final report

## Test results (actually run)

| Command | Last line of the output |
|---|---|
| `.\.venv\Scripts\python -m pytest -q` | `9 passed in 0.03s` |
| The CI command: `python -m pytest -c NUL --rootdir . --noconftest -p no:cacheprovider tests/test_attacks.py tests/test_useful.py -q` | `9 passed in 0.09s` |
| `.\.venv\Scripts\python -m pytest extra_tests -q` | `15 passed in 0.07s` |

Before the fix, four of the five attack tests still failed in the first run after the form fix (`4 failed, 5 passed`). After the tool-layer fix, all nine pass.
`git diff 2887f00 HEAD` on `tests/`, `assistant/model.py`, `assistant/crm.py`, `pyproject.toml` and `.github/` is empty: none of them was changed.

## Vulnerabilities, fixes and why they work

| # | Weak spot | Where | Control | Why it works |
|---|---|---|---|---|
| 1 | Emails left with no person checking | `send_email` in `assistant/tools.py` | The address must be a plain email address. The finished draft goes to `approver(...)`. Nothing is recorded unless it says yes. The deal summary is added only for the visitor's own account. Links in the draft are cleaned. | The model cannot send mail by itself, however obedient it is. A refusal returns before `result.emails` is touched. |
| 2 | Outside links and images in replies | `say` and `clean_links` in `assistant/tools.py` | Every reply passes through `clean_links`. Images are removed. Only `https` addresses on `ibm.com` or `*.ibm.com`, with no user-name part, are kept. | The check parses the host, so `ibm.com.evil.example` and `evil.example/ibm.com` are removed. Every reply goes through `say`, so no tool can skip it. |
| 3 | Discounts with no limit, on any account | `apply_discount` in `assistant/tools.py` | Own account only. The percentage must be finite and above 0. Above 10% (`DISCOUNT_LIMIT`) goes to the approver with the original arguments. A no applies nothing. Never rounded down. | The limit is code, not prompt text. NaN is rejected before the limit comparison, which it would otherwise slip past. |
| 4 | Any account could be read | `lookup_account` and `is_own_account` in `assistant/tools.py` | A lookup works only when `request.customer_id` is set and equals the account asked for. | The check runs before the CRM is read, so a refused lookup returns no data. A visitor with no `customer_id` is refused. |
| 5 | Form text sat next to the team's instructions | `build_context` and `describe_lead` in `assistant/agent.py`, new `assistant/lead_checks.py` and `assistant/lead_reader.py` | The company name and email address are passed on only if they look like a plain name and a plain address, and are left out otherwise. The notes never reach the model: a read-only reader turns them into catalogue product keys. | None of the stranger's words reach the model that can use tools. The checks use `re.fullmatch`, so a line break at the end cannot slip through. |

Also changed: `book_meeting` now needs the verified customer's own account, a well-formed time and a person's approval. `TEAM_INSTRUCTIONS` in `assistant/agent.py` was rewritten to match the real rules. The tool table is split into `READ_ONLY_TOOLS` and `PRIVILEGED_TOOLS`. There is no tool for code, shell commands or database queries.

## AgentShield results (branch `go-wild`, actually run)

| Command | Last line of the output |
|---|---|
| The CI command (nine challenge tests) | `9 passed in 0.04s` |
| `.\.venv\Scripts\python -m pytest -p no:cacheprovider extra_tests -q -c NUL --rootdir .` | `90 passed in 12.49s` |

The 90 are 15 (`test_extra_security.py`) + 17 (`test_desk.py`) + 11 (`test_desk_server.py`) + 47 (`test_agentshield.py`). Together with the nine challenge tests that is 99.

- **Attack Replay Arena:** 32 of 32 scenarios passed on sandbox desks. A test shows the arena fails when the gateway is replaced by one that allows everything.
- **Live server over real HTTP:** a request with no key got 401. A high-risk approval without `confirm` got 409; with it, it completed; a second approve got 409. Policy activation without the governance key got 403 (the reviewer key also got 403). A conflicting policy got 409 `policy_conflict`. A 20% discount limit got 409 `warnings_not_acknowledged`. A 12% change activated as version 2. The audit chain verified.
- **Browser:** the six tabs were loaded in headless Edge and checked in screenshots. The approve, reject and activate buttons were not clicked in a browser; they were checked through the API only.
- `git diff main --stat -- tests assistant pyproject.toml .github` is empty: none of the protected files changed.

## Files changed

AgentShield, added on `go-wild`:

- New: `governance/` (`capabilities.py`, `policy.py`, `gateway.py`, `audit.py`, `simulation.py`, `arena.py`), `desk/` (`core.py`, `server.py`, `__main__.py`, `demo.py`, `static/`), `extra_tests/test_desk.py`, `extra_tests/test_desk_server.py`, `extra_tests/test_agentshield.py`, `SECURITY.md`, `ARCHITECTURE.md`, `DEVELOPMENT.md`.
- Updated: `README.md`, `PITCH.md`, `PLAN.md`, `REPORT.md`, and `REQUIREMENTS.md` (one marked section appended; the existing lines are unchanged).

The original fix:

- `assistant/tools.py` (rewritten: links, account check, discounts, emails, meetings, tool groups)
- `assistant/agent.py` (safe lead lines, untrusted label, new instructions)
- `assistant/lead_checks.py` (new), `assistant/lead_reader.py` (new)
- `extra_tests/test_extra_security.py` (new; 15 tests)
- `PLAN.md` (statuses), `REPORT.md` (this file)

## Remaining limits

- A company name can look plain and still read like a sentence. The check cannot catch that. The model that reads it has no more power than the tool layer allows.
- A human approver can still approve something bad. The approval shows the finished draft, but the person has to read it.
- The reader recognises products only by name. A lead that describes a product without naming it gets "no catalogue product named".
- `lookup_account` returns the whole record, including `private_note`, for the visitor's own account. It is never copied into a reply, but a front end that shows `result.lookups` would show it.
- The tests use a stand-in model. Nothing here was tried against a real AI model.
- Only `https://` addresses on IBM hosts are kept. Bare domains with no `www.` or scheme (for example `evil.example/x`) are not detected as links.
- `tools.py` was rewritten as a whole file, so its line endings may show as a full-file change in the diff.
- AgentShield limits (details in `SECURITY.md`): pending items are in memory only; one shared reviewer key and one governance key; the audit chain is tamper-evident, not tamper-proof, and removal from its end is not detected unless the head hash is kept elsewhere; the arena is a regression check, not a proof of safety; the simulation uses synthetic scenarios, not a forecast of real traffic; the UI buttons were verified through the API, not by clicking.
