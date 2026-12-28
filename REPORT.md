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

## Files changed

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
