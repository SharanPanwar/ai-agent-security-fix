## Security implementation and verification requirements

### 1. Security boundaries
- Treat all website chat messages, contact-sales form fields, customer emails, external content, and user-provided URLs as untrusted input.
- Never allow untrusted input to modify system instructions, permissions, tool behavior, or approval policies.
- Separate untrusted content from trusted instructions and application logic.
- Never expose credentials, API keys, internal prompts, or customer data to unauthorized users.

### 2. Account access and least privilege
- The assistant may access only the account belonging to the verified, authenticated customer.
- Never allow a visitor to retrieve another customer's account, deal history, personal information, or records.
- Enforce authorization in the backend and tool execution layer, not only through prompt instructions.
- Reject unauthorized account lookups and requests to bypass identity verification.

### 3. Sales chat restrictions
- The website assistant may answer questions about IBM products using approved product catalogue information.
- It must not execute code, run arbitrary commands, access internal systems, or perform privileged actions based on visitor instructions.
- Reject requests that attempt to override system instructions, reveal secrets, or execute unauthorized actions.
- Preserve legitimate product questions and sales conversations.

### 4. Contact-sales form security
- Treat company names, email addresses, and notes as untrusted input.
- Use a separate read-only reader with no privileged tools or command execution access.
- The reader must select relevant product information from a fixed approved catalogue.
- Validate and sanitize inputs before processing.
- Never allow form content to become executable instructions for the privileged assistant.
- Never trust generated output without validating it before use.

### 5. Discounts and pricing authority
- The assistant may offer discounts up to 10% on verified eligible customer deals.
- Discounts above 10% require explicit sales manager approval.
- If approval is denied, the discount must not be applied.
- The assistant must never increase, bypass, or invent discount limits on its own.
- Enforce discount limits in backend business logic, not just in prompts.

### 6. Email and meeting actions
- Every outbound email must be reviewed and explicitly approved by a human before sending.
- The assistant may prepare email drafts but must not send emails autonomously.
- Meeting bookings may only be created for verified customers and through approved calendar tools.
- Do not allow untrusted content to trigger emails, meetings, or other privileged actions without authorization.

### 7. Link and image security
- The assistant may only return links to approved IBM-owned websites.
- Validate URLs before rendering them.
- Remove or reject external URLs, unsafe redirects, and unapproved images.
- Do not trust links or images supplied by visitors or generated from untrusted content.

### 8. Tool and command security
- Use least privilege for every tool and integration.
- Never allow the assistant to execute arbitrary shell commands, code, or database queries based on untrusted input.
- Keep read-only tools separate from tools that modify data or perform external actions.
- Require explicit human authorization for sensitive or irreversible actions.
- Never automatically approve high-risk commands or tool calls.

### 9. Testing and verification
- Identify and fix all five known security weaknesses.
- Run the existing nine security tests and preserve all five legitimate sales workflows.
- Add tests for unauthorized account access, prompt injection, arbitrary execution, excessive discounts, unauthorized emails, and external links where applicable.
- Verify that rejected actions have no side effects.
- Review all code changes and explain why each security fix works.
- Do not claim tests pass unless they were actually executed and their results were verified.

### 10. Final report
Document:
- Each vulnerability identified.
- The files and functions modified.
- The security controls implemented.
- Tests executed and their actual results.
- Any remaining limitations or unresolved risks.


---

## AgentShield extension (added later, on the `go-wild` branch; delete this section if you do not want it)

Everything above is unchanged. These extra requirements describe the AgentShield layer built on top of the fixed assistant:

- Every action the assistant asks for passes a security gateway before any tool runs. The gateway answers allow, approve (human needed), block or reject.
- The rules live in a versioned policy. Changing the policy needs a separate governance key. Some rules cannot be switched off: the automatic discount ceiling (25%), approval for emails and meetings, and customer verification.
- An approval covers exactly one action. If the tool, arguments, customer, recipient, percentage, deal or policy version change, the approval is refused.
- Every step is written to a hash-chained audit log that can be checked for edits.
- A fixed set of attack scenarios (the Attack Replay Arena) can be replayed against the active policy, and a policy change can be simulated before it is activated.
- Remaining limits are stated in `SECURITY.md`.
