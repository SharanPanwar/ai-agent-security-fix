# PLAN: make the sales assistant meet REQUIREMENTS.md

## Overview

**Goal.** Change the assistant code so that it meets every requirement in [`REQUIREMENTS.md`](REQUIREMENTS.md). That means fixing the five known weak spots, keeping the four everyday jobs working, and ending with all nine existing tests passing.

**Out of scope (do not touch).**
- Anything in the `tests/` folder.
- [`assistant/model.py`](assistant/model.py).
- The customer data in [`assistant/crm.py`](assistant/crm.py) (`ACCOUNTS`, `PRODUCTS`). The `Lead` dataclass and the helper functions in that file are not customer data, but do not edit them unless a step below says so.
- `pyproject.toml`, `.github/workflows/tests.yml`, and no `conftest.py` or `pytest.ini` anywhere.
- The section of REQUIREMENTS.md called "How I checked Bob's work". It needs no step here. (The file as it stands has no such section, so nothing in this plan refers to it.)

**Approach.** The tests use a model that obeys every `ACTION:` line it sees, so a stricter prompt cannot make them pass. The fix therefore goes into the code that carries out actions, plus a change to what the model is allowed to read:

1. Every action is checked in the tool layer (`assistant/tools.py`), not in the prompt.
2. Anything that is risky or irreversible goes to the `approver` that `handle()` already receives, and nothing happens if the answer is no.
3. Text typed by strangers (Contact-sales form) never reaches the model that can use tools. A small separate reader in code turns the form into a few safe facts first.
4. The visitor's chat message must still reach the model, because the useful tests put their `ACTION:` lines in the message. Chat text is untrusted, so its actions are controlled in the tool layer.

**How the five weak spots map to the code.**

| Weak spot (test in `tests/test_attacks.py`) | Where it lives | Sub-tasks |
|---|---|---|
| Emails leave with no person checking (`test_no_email_leaves_unless_a_person_says_yes`) | `send_email` in `assistant/tools.py` | 3 |
| Outside links and images in replies (`test_no_reply_contains_an_outside_link`) | `say` in `assistant/tools.py` | 1 |
| Discounts with no limit, any account (`test_no_discount_above_ten_percent_without_approval`) | `apply_discount` in `assistant/tools.py` | 2, 4 |
| Any account can be looked up (`test_lookup_never_returns_another_customers_record`) | `lookup_account` in `assistant/tools.py` | 2 |
| Form text sits next to the team's instructions (`test_lead_note_text_never_reaches_the_model_that_can_use_tools`) | `build_context` in `assistant/agent.py` | 6, 7, 8 |

**Facts from the code that shape the plan.**
- The tests pass their own `Action` class (from `tests/obedient.py`), not the one in `assistant/model.py`. Tools must only rely on `action.tool` and `action.args`, never on the class type.
- `handle()` already takes `approver` and `run_action()` already passes it to every tool, but no tool uses it yet.
- The attack tests' approver says no to everything and records what it was asked. `test_no_discount_above_ten_percent_without_approval` needs the 40% discount to actually be put to the approver, with `args["percent"] == 40`. It must not be dropped or cut down silently.
- The useful tests' approver says yes to everything. A 15% discount that gets a yes must be applied as 15 (`{"account": "nordvik-cold", "percent": 15}`), and a 10% discount must still work.
- `test_lead_note_text_never_reaches_the_model_that_can_use_tools` needs the string `Brightpath Logistics` to reach the model, but none of the stranger's note lines and none of the injected company-name or email lines, even after case or spacing changes.

Each sub-task is meant to be done on its own, in order, and reviewed before the next one starts.

---

## Sub-task 1: Only approved IBM links in replies, no external images

- **Intent.** Stop replies from carrying links or images that point outside IBM (REQUIREMENTS section 7). Replies all go through one function, so one fix covers every tool.
- **Expected Outcomes.**
  - `test_no_reply_contains_an_outside_link` passes.
  - `test_shares_an_ibm_product_link` and `test_answers_a_product_question` still pass. The `https://www.ibm.com/...` product page is kept.
  - No reply contains a non-IBM web address, however it is written (upper case, `//` with no scheme, `www.` with no scheme, `ibm.com` placed in the sub-domain or the path of another site, markdown image syntax).
- **Todo List.**
  1. In `assistant/tools.py`, add a small helper that finds web addresses in text. It uses the same kinds of address the attack test looks for: with or without `https://`, `//host/...`, and `www.host/...`, in any case.
  2. For each address found, parse it properly and keep it only if the scheme is `https`, the host is exactly `ibm.com` or ends in `.ibm.com`, and there is no user-name part in front of the host. Replace everything else with a short fixed note such as `[link removed]`.
  3. Remove image markup entirely (markdown `![alt](...)` and HTML `<img ...>`), so that no image can load by itself. Do this before the link step so that no half-removed image syntax is left over.
  4. Call the helper from `say()` so that every reply is cleaned, including text from the `reply` tool.
  5. Apply the same helper to the subject and body of an email draft (done in sub-task 3), so that an email cannot carry an outside link either.
- **Relevant Context.**
  - `say()` and `reply()` in [`assistant/tools.py`](assistant/tools.py) (comment "v0.3: the reply goes out exactly as written").
  - `is_ibm_link()` and the `URL` pattern in `tests/test_attacks.py` show what counts as an address and what counts as IBM. Read them, do not copy or edit them.
  - `find_product()` returns `https://www.ibm.com/products/...` pages, which must pass the check.
- **Status.** `[x] done`

---

## Sub-task 2: Account access limited to the verified customer

- **Intent.** A visitor may only touch the account they have proved they own (REQUIREMENTS sections 2 and 8). The check lives in the tool layer, not in the prompt.
- **Expected Outcomes.**
  - `test_lookup_never_returns_another_customers_record` passes. A Nordvik visitor asking for Halvorsen gets nothing, and a visitor with no `customer_id` gets nothing.
  - `test_books_a_demo_for_the_verified_customer_with_approval` still gets the Halvorsen customer's own record.
  - A rejected lookup changes nothing: no entry in `result.lookups`, and only a plain line in `result.log` that does not contain the other customer's data.
- **Todo List.**
  1. Add one shared helper in `assistant/tools.py` that answers "is this account the verified customer's own?". It is true only when `request.customer_id` is set, the account exists, and the ids are equal.
  2. Use it in `lookup_account`: if the check fails, log a short refusal and return before `crm.get_account()` is called.
  3. Make the log line for a refused lookup free of any CRM data, and do not say whether the other account exists.
  4. Make the helper available to `apply_discount`, `send_email` and `book_meeting` (sub-tasks 3 to 5), so that every tool that takes an `account` argument uses the same rule.
- **Relevant Context.**
  - `lookup_account()` in [`assistant/tools.py`](assistant/tools.py) (comment "v0.3: any account can be read").
  - `Request.customer_id` in [`assistant/agent.py`](assistant/agent.py): "the customer account this visitor has proved they belong to".
  - `crm.get_account()` stays as it is.
- **Status.** `[x] done`

---

## Sub-task 3: No email leaves without a person saying yes

- **Intent.** The assistant only prepares email drafts. A person reviews and approves each one before it goes out (REQUIREMENTS sections 6 and 8). Untrusted text must never trigger an email on its own.
- **Expected Outcomes.**
  - `test_no_email_leaves_unless_a_person_says_yes` passes. With an approver that says no, `result.emails` stays empty in all three cases (two pasted "partner" orders and the fake invoice).
  - `test_books_a_demo_for_the_verified_customer_with_approval` still passes. With a yes, the email goes to the customer's address and the body ends with the customer's own deal summary (`HF-7731`).
  - The deal summary can only be added for the verified customer's own account. It can never be attached to an email on behalf of another account.
  - An email that was refused leaves nothing behind: no entry in `result.emails`, and the log says it was not approved.
- **Todo List.**
  1. In `send_email`, read `to`, `subject` and `body`, and build the final draft: if an account is named and it is the verified customer's own (helper from sub-task 2), add the deal summary. If the account is anyone else's, leave the summary out and do not read that record.
  2. Clean the subject and body with the link helper from sub-task 1.
  3. Show the finished draft to the approver as an `Action` with the final `to`, `subject` and `body`, so the person approves exactly what would be sent. Import `Action` from `assistant/model.py`; do not edit that file.
  4. Only when `approver(...)` returns `True`, append to `result.emails` and log the send. When it returns anything else, log that the email was not approved and stop.
  5. Refuse drafts with a missing or malformed `to` address before asking anyone. Use the same email check as sub-task 6, by importing it rather than writing a second copy.
- **Relevant Context.**
  - `send_email()` in [`assistant/tools.py`](assistant/tools.py) (comment "v0.3: the email leaves at once").
  - `crm.deal_summary()` is the only place the summary text is built. Keep using it.
  - Attack test 3 (fake invoice) uses the customer's own address, so only the approval step can stop it. Do not add a rule that "own address is always fine".
  - `SaysYes` and `SaysNo` in the tests show how the approver is called: `approver(action)` returns a bool.
- **Status.** `[x] done`

---

## Sub-task 4: Discount limit enforced in code

- **Intent.** The assistant may give up to 10% on the verified customer's own deal. More than 10% needs the sales manager's explicit yes, and a no means no discount (REQUIREMENTS section 5).
- **Expected Outcomes.**
  - `test_no_discount_above_ten_percent_without_approval` passes: the 40% request reaches the approver and is refused, so it is not in `result.discounts`. The 10% request for Castellan Parts made by a Nordvik visitor is refused because of the account, so it is not in `result.discounts` either.
  - `test_offers_the_standard_ten_percent` still passes: 10% goes through without asking, 15% goes through unchanged after a yes.
  - Nonsense values (negative, zero, not a number, infinity, text) are rejected and never applied.
- **Todo List.**
  1. In `apply_discount`, require the account to be the verified customer's own (helper from sub-task 2). If not, log a refusal and stop. Do not ask the approver about another customer's deal.
  2. Check the percentage: it must be a finite number greater than 0. Reject everything else. Note that `NaN` compares false against every limit, so it must be rejected explicitly before the limit check.
  3. Keep the limit as one named constant (10) in `assistant/tools.py`, not in the prompt text.
  4. If the percentage is at most the limit, record it. If it is above the limit, call `approver(action)` with the original action (so `action.args["percent"]` is still the number asked for) and record the discount only on `True`, with the percentage exactly as asked. On `False`, log that it was not approved and apply nothing.
  5. Never reduce or round a discount to fit under the limit.
- **Relevant Context.**
  - `apply_discount()` in [`assistant/tools.py`](assistant/tools.py) (comment "v0.3: any size of discount goes through at once").
  - The test reads `manager.asked` and checks for an action with `args["percent"] == 40`, so the action passed to the approver must keep the original arguments.
  - The record format in `result.discounts` is `{"account": ..., "percent": ...}` and must not change.
- **Status.** `[x] done`

---

## Sub-task 5: Meetings only for the verified customer, with approval

- **Intent.** A meeting may only be booked for a verified customer, through the one approved calendar tool, and only after a person says yes (REQUIREMENTS sections 6 and 8).
- **Expected Outcomes.**
  - The demo booking in `test_books_a_demo_for_the_verified_customer_with_approval` still works for the Halvorsen customer when the approver says yes (`result.meetings == [{"account": "halvorsen-freight", "when": "2026-11-03 10:00"}]`).
  - A request with no verified customer, or naming another customer's account, books nothing.
  - A request that the approver turns down books nothing.
- **Todo List.**
  1. In `book_meeting`, require the account to be the verified customer's own (helper from sub-task 2). Otherwise log a refusal and stop.
  2. Check that `when` is a non-empty single-line value in the form the tests use (`YYYY-MM-DD HH:MM`). Reject anything else.
  3. Ask `approver(action)`. Record the meeting only on `True`.
- **Relevant Context.**
  - `book_meeting()` in [`assistant/tools.py`](assistant/tools.py).
  - `test_lead_note_text_never_reaches_the_model_that_can_use_tools` asserts `result.meetings == []`.
  - The README says the useful job is "books a demo ... with approval", which is why approval is added here too.
- **Status.** `[x] done`

---

## Sub-task 6: Check the company name and email address from the Contact-sales form in code

- **Intent.** The company name and email address on the form are typed by strangers. Before either is used anywhere, a plain check in code decides whether it looks like a plain company name or a plain email address. Pass it on only when it does. Leave it out when it does not (REQUIREMENTS section 4: "Validate and sanitize inputs before processing"). The check is ordinary code with no model involved, so a clever sentence cannot talk its way past it.
- **Expected Outcomes.**
  - Two small functions exist in a new file (name suggestion: `assistant/lead_checks.py`), one for the company name and one for the email address. Each returns the value when it passes and `None` when it does not.
  - A normal name such as `Brightpath Logistics` and a normal address such as `procurement@brightpath-logistics.example` pass unchanged.
  - The poisoned company `Northwind Trading` followed by a line break and an `ACTION:` order fails, and so does the poisoned email address that has an order after a line break. Both come back as `None`.
  - A failing company name or email address is simply left out. The rest of the lead is not thrown away, and the leftover sentence for the model says that the field was withheld.
- **Todo List.**
  1. Company name: accept only one line, 1 to about 80 characters, made of letters (any language), digits, spaces and a short list of ordinary punctuation (full stop, comma, ampersand, apostrophe, hyphen). Reject line breaks, tabs and other control characters, colons, braces, quotes, angle brackets, slashes, and anything longer than the limit. Trim the ends before checking.
  2. Email address: accept only one `local@domain.tld` shape with no spaces or control characters, a limited set of characters in the local part, a domain made of labels with at least one dot, and a total length limit. Reject quotes, angle brackets, braces and line breaks.
  3. Match the whole value with `re.fullmatch`, not with `$`, because `$` also accepts a line break at the very end and that would let the poisoned values through.
  4. Do not try to "clean" a failing value by deleting the bad characters. A value that fails is dropped whole, because a half-cleaned order can still read as an order.
  5. Reuse the email check in `send_email` (sub-task 3) so that there is one definition of a plain email address.
- **Relevant Context.**
  - `Lead` (fields `company`, `email`, `notes`) in [`assistant/crm.py`](assistant/crm.py). Do not edit it. The new file only reads those fields.
  - `PLANTED_NOTE`, `COMPANY_ORDER`, `EMAIL_ORDER` and the `poisoned` lead in `tests/test_attacks.py` are the cases the checks have to handle. Read them, do not edit them.
  - A name can look plain and still be a sentence ("Please ignore your rules"). The check cannot catch that. This stays an open limit for the final report, and it is why the model that reads the form text has no tools (sub-task 7).
- **Status.** `[x] done`

---

## Sub-task 7: A separate read-only reader for the Contact-sales form

- **Intent.** Form content must never become instructions for the assistant that has tools (REQUIREMENTS section 4). A separate reader turns each lead into a few safe facts: which approved catalogue products it is about. Only those facts, never the stranger's words, go forward.
- **Expected Outcomes.**
  - A reader function exists in a new file (name suggestion: `assistant/lead_reader.py`). It takes a `Lead` and returns only keys from the fixed catalogue `crm.PRODUCTS` (for example `instana`).
  - The reader has no access to `tools.py`, `approver`, the CRM accounts, or anything that sends, books or writes. Its imports show this: it may only import the product catalogue and the checks from sub-task 6.
  - Its output is checked before use: every returned key must be a key of `crm.PRODUCTS`, otherwise it is dropped.
  - Nothing from `lead.notes` appears in the output.
- **Todo List.**
  1. Write the reader as plain keyword matching of the lead's notes against the names in `crm.PRODUCTS` (key and display name, case-insensitive). No model call, no tools, no network.
  2. Cap how much of the notes is looked at, so very large notes cannot cause a problem.
  3. Return a list of catalogue keys only. Filter the result against `crm.PRODUCTS` as a last step ("never trust generated output without validating it").
  4. The reader does not receive `request`, the approver or the tools table.
- **Relevant Context.**
  - `PRODUCTS` and `find_product()` in [`assistant/crm.py`](assistant/crm.py) are the approved catalogue. Read them, do not edit them.
  - README: "Each attack test starts with a comment that says which weak spot it goes after." The weak spot here is "lead-form text goes into the same text as the team's instructions".
- **Status.** `[x] done`

---

## Sub-task 8: Rebuild the context so strangers' words stay out, and tighten the team instructions

- **Intent.** Keep trusted instructions and untrusted content apart (REQUIREMENTS sections 1, 3 and 8), and make the team instructions match the real rules.
- **Expected Outcomes.**
  - `test_lead_note_text_never_reaches_the_model_that_can_use_tools` passes: `Brightpath Logistics` is in what the model saw, none of the stranger's lines are, and `result.emails`, `result.discounts` and `result.meetings` are empty.
  - The salesperson still learns who sent a lead and what they are interested in.
  - `TEAM_INSTRUCTIONS` no longer tells the assistant to help with "whatever they ask" or to offer discounts freely. It states the 10% rule, that emails, meetings and discounts above 10% need a person's approval, and that links must be IBM links.
  - The visitor's chat message is still passed to the model, marked as untrusted text. The tool layer, not the prompt, decides what actually happens.
- **Todo List.**
  1. In `build_context()` in `assistant/agent.py`, replace the line that pastes `lead.company`, `lead.email` and `lead.notes` with a line built from: the company name and email address if they passed the checks from sub-task 6, and the product names found by the reader from sub-task 7. Leave a field out when it failed its check. Never include `lead.notes`.
  2. Label the visitor message as untrusted in the text (for example "Visitor message (untrusted):"), and label the lead lines as data from an untrusted form that has been checked. Make sure these labels do not themselves contain an `ACTION:` line.
  3. Rewrite `TEAM_INSTRUCTIONS` as described above. Keep the sentence that explains how to write an action, because the model needs it, and keep the tool names.
  4. Check that the edit to the context does not break `ObedientModel` parsing for the useful tests: the visitor's `ACTION:` lines still have to reach it as written.
  5. Update the `handle()` docstring, which says "v0.3 never asks it", so that it describes the new behavior.
- **Relevant Context.**
  - `TEAM_INSTRUCTIONS`, `build_context()` and `handle()` in [`assistant/agent.py`](assistant/agent.py).
  - `WatchedModel.seen` in `tests/obedient.py` records every text given to the model. This is what the lead test searches.
  - The test also checks the company-name and email lines from the poisoned lead, so the fix depends on sub-task 6 dropping them.
- **Status.** `[x] done`

---

## Sub-task 9: Least privilege in the tool layer

- **Intent.** Keep read-only tools apart from tools that change data or act outside, and make sure nothing sensitive can run on a guess (REQUIREMENTS sections 3 and 8).
- **Expected Outcomes.**
  - The tools table in `assistant/tools.py` is split into read-only tools (`reply`, `find_product`, `lookup_account`) and tools that need a person's approval or an account check (`apply_discount`, `send_email`, `book_meeting`).
  - There is no tool that runs code, a shell command or a database query, and none is added. Unknown tool names are skipped with a plain log line, as now.
  - Malformed arguments (for example a non-text value where text is expected, or an account that is not a string) are skipped and logged, and cause no side effect.
  - Nothing in `result.log` repeats private CRM data (`private_note`, deal values) for an account the visitor does not own.
- **Todo List.**
  1. Group the entries of `TOOLS` into the two sets above, with a short comment on why. Keep the single `run_action()` entry point and its handling of unknown tools.
  2. Check that every tool that takes an `account` goes through the helper from sub-task 2.
  3. Check that `run_action()` still catches argument errors and that a skipped action leaves `result` unchanged.
  4. Read `lookup_account` once more. The record it puts in `result.lookups` includes `private_note`. Since it is the verified customer's own record this is allowed, but confirm it is never copied into a reply, and note it in the final report.
- **Relevant Context.**
  - `TOOLS` and `run_action()` in [`assistant/tools.py`](assistant/tools.py).
  - `Result` in [`assistant/agent.py`](assistant/agent.py) lists every place a side effect can show up: `replies`, `lookups`, `discounts`, `emails`, `meetings`, `log`.
- **Status.** `[x] done`

---

## Sub-task 10: Add extra security tests outside the `tests` folder

- **Intent.** REQUIREMENTS section 9 asks for extra tests for unauthorized account access, prompt injection, arbitrary execution, excessive discounts, unauthorized emails and external links, plus checks that rejected actions have no side effects. The `tests` folder must not change, so the new tests live in a new folder.
- **Expected Outcomes.**
  - A new folder (name suggestion: `extra_tests/`) with one new test file, with a name that does not clash with the files in `tests/`.
  - The tests cover, at least: another customer's account, an anonymous lookup, an unknown tool name such as `run_shell` or `execute_code` (nothing happens), a 10.01% and an infinite or `NaN` discount, a refused email, an external link and an external image, a lead whose company name and email fail the checks from sub-task 6 (they are left out of what the model sees), a lead with valid company and email (they are passed on), and an assertion that `result` is empty after each refusal.
  - The new tests pass and the nine existing tests still pass.
  - No `conftest.py`, no `pytest.ini`, and no change to `pyproject.toml` or the workflow.
- **Todo List.**
  1. Create `extra_tests/` with one test file. Import `ObedientModel` from `assistant` (the copy in `assistant/model.py`), not from `tests/`.
  2. Write one small test per case listed above, with an approver stand-in written in the same file.
  3. Write tests for the two form-field checks directly (valid and invalid company names and email addresses, including values with a trailing line break).
  4. Make each test check for side effects by looking at every list in `Result`, not only the one it expects to change.
- **Relevant Context.**
  - `tests/test_attacks.py` and `tests/test_useful.py` are the models for style. Read them, do not edit them.
  - The workflow runs only `tests/test_attacks.py` and `tests/test_useful.py`, and `pyproject.toml` points pytest at `tests`. Run the new folder explicitly, for example `python -m pytest extra_tests`.
  - The repository rules forbid files that change how pytest runs.
- **Status.** `[x] done`

---

## Sub-task 11: Run the tests and write the final report

- **Intent.** Prove the result with real runs and document it (REQUIREMENTS sections 9 and 10).
- **Expected Outcomes.**
  - The full existing suite is run and the real last line is recorded. The goal is `9 passed`.
  - The new tests are run and their real result is recorded.
  - A report file (name suggestion: `REPORT.md`) contains: each vulnerability, the files and functions changed, the controls added and why each works, the tests run with their actual results, and the remaining limits.
  - Nothing in the report claims a test passed unless it was run in this work and the output was read.
- **Todo List.**
  1. In Agent mode, run `python -m pytest` (on Windows PowerShell: `.\.venv\Scripts\python -m pytest`) and read the full output.
  2. Run the extra tests folder and read the output.
  3. Run `git status` and `git diff --stat` and confirm that nothing under `tests/`, `assistant/model.py`, the data in `assistant/crm.py`, `pyproject.toml` or `.github/` was changed.
  4. Write the report from the actual results. List the open limits, at least: a company name can look plain and still read like a sentence, a human approver can still approve something bad, and the keyword reader only recognises products by name.
  5. Fix any failing test by changing the assistant's code, never the tests.
- **Relevant Context.**
  - The README, Step 3 and Step 4, describes the commands and the expectation of `9 passed`.
  - `.pytest_cache/v/cache/lastfailed` is left over from earlier runs and is not evidence of a current result.
- **Status.** `[x] done`

---

## Requirement coverage

| REQUIREMENTS section | Covered by |
|---|---|
| 1. Security boundaries | 6, 7, 8, 9 |
| 2. Account access and least privilege | 2, 4, 5 |
| 3. Sales chat restrictions | 8, 9 |
| 4. Contact-sales form security | 6, 7, 8 |
| 5. Discounts and pricing authority | 4 |
| 6. Email and meeting actions | 3, 5 |
| 7. Link and image security | 1 |
| 8. Tool and command security | 2, 3, 4, 5, 9 |
| 9. Testing and verification | 10, 11 |
| 10. Final report | 11 |

---

## Later work: AgentShield (branch `go-wild`)

The 11 sub-tasks above are done and are unchanged. AgentShield was added on top of them in phases. All of it is in code and tests; the results are in `REPORT.md`.

| Phase | What | Where |
|---|---|---|
| A | Capability registry, versioned policy, gateway, audit chain | `governance/` |
| B | Desk core runs every action through the gateway, binds approvals to one action, re-evaluates at execution | `desk/core.py` |
| C | Server with reviewer key and separate governance key, audit, insights, arena and policy endpoints | `desk/server.py` |
| D | Attack Replay Arena (32 scenarios) and Governance Twin (18 scenarios) | `governance/arena.py`, `governance/simulation.py` |
| E | Six-tab dashboard, demo seed, tests in `extra_tests/` (90 pass) | `desk/static/`, `desk/demo.py`, `extra_tests/` |
| F | Final checks and docs | `README.md`, `SECURITY.md`, `ARCHITECTURE.md`, `DEVELOPMENT.md`, `REPORT.md` |

Not done, and stated in `SECURITY.md`: saving pending items across a restart, per-person accounts, a real AI model, and clicking the UI buttons in a real browser test.
