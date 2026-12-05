# Threat model, security and privacy

## Assets
1. Call transcripts. They contain PII and secrets (OTP, card numbers, Aadhaar, PAN, contact details).
2. Audit records. They are evidence for compliance and disciplinary action, so they must be accurate and tamper-evident.
3. Policy configuration. Whoever controls it controls what counts as a violation.

## Actors and threats (STRIDE-style)
| Threat | Example | Mitigation in this repo | Residual risk / production step |
|---|---|---|---|
| **Spoofing** an API client | Unauthenticated caller submits or reads audits | `X-API-Key` on every `/v1` route. Constant-time compare. No default key: a random key is generated if none is configured | Use mTLS or OAuth2 client credentials with per-tenant keys, and rotate them |
| **Tampering** with audit records | An insider flips a verdict in the DB | SHA-256 hash chain over the result JSON. `verify_chain()` detects edits and deletions (tested) | Anchor the daily chain head in WORM storage or an external log |
| **Repudiation** | "The auditor never flagged that call" | Every violation has a finding id, evidence and a chain entry (INV-6) | Sign the chain head |
| **Information disclosure** | PII in logs, reports, API responses or error messages | Redaction before any output. Keyed HMAC fingerprints instead of values. A redacting log filter. Validator messages carry no values. Tests scan exported files for raw card numbers | Keep the salt in a KMS. Apply field-level encryption if raw transcripts must be stored elsewhere |
| **Denial of service** | Huge bodies, huge transcripts, regex backtracking, floods | 1 MiB body limit. Schema caps (2,000 turns, 20k chars per turn, 500 tool calls). Batch cap. A bounded queue with reject mode. A test bounds a 20k-char adversarial utterance to under 5 s | Add a rate limit per key at the gateway |
| **Elevation / policy evasion** | Prompt injection against the *voice agent*, obfuscated text against the *auditor* | Injection detector over the de-obfuscated view (NFKC, zero-width, homoglyph, leet). Structural bypass detection (an unverified high-impact action after an attempt) | Paraphrase recall is limited (measured). Route the review band to a second-stage model |
| **Poisoned input to the auditor** | Records crafted to crash the auditor or to look compliant | `validate()` is total. The engine fails closed (internal error becomes INVALID). Property tests run arbitrary JSON through it | - |
| **Replay / duplicate** | Re-sending the same call to inflate or mask stats | Call-level dedup (call_id + content hash). Conflicting re-delivery is quarantined. DB UNIQUE constraint | Use a distributed dedup store (Redis) at scale |

## Privacy controls across the pipeline
1. **Ingress.** Raw text exists only in memory inside `AuditEngine.audit()`.
2. **Preprocessing.** PII spans are detected once per turn, and `redacted` text is derived immediately.
3. **Detection and verification.** These work on normalised views in memory. Evidence objects are built from the **redacted** text only.
4. **Output.** `AuditResult` carries only the redacted transcript and evidence, plus `content_hash` (SHA-256 of the input, which is not reversible for practical purposes).
5. **Storage.** Redacted results only. Raw input is not persisted.
6. **Logs.** JSON logs pass through `RedactingFilter`.
7. **Data minimisation and retention (policy).** The recommended production retention is: raw transcripts 0 days in the auditor; redacted audit results 13 months (one annual audit cycle plus margin); aggregated metrics kept indefinitely. Retention is enforced by partition drop in PostgreSQL. It is not implemented in the SQLite prototype.
8. **Access control (design).** Roles are `auditor` (read redacted results), `reviewer` (resolve the review queue), `admin` (config). The prototype implements a single API key. Role separation is the documented next step.
9. **Synthetic data.** All sample data is generated. Card numbers are random Luhn-valid numbers with a "4" prefix. No real person's data is included.

## Known gaps (honest list)
* There is only one API key with no per-role authorisation, and no TLS termination in the app. Deploy behind a TLS gateway.
* The PII salt has a development default. Production must set `VOICEGUARD_PII_SALT`.
* Name and address detection is not implemented. Free-text names are not redacted.
* The hash chain proves integrity relative to its head, but the head itself is not externally anchored.
