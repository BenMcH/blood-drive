# Safety and privacy hardening

This document describes the safety floor layered on top of the desktop loop:
screenshot redaction, secret-like typed-text detection, last-scroll undo,
privacy-preserving audit logs and secret/config file permission checks. It is a
pragmatic guardrail set, not a sandbox or a guarantee that a model cannot leak
something it can still see.

## 1. Screenshot redaction (before anything leaves the process)

Configure pixel rectangles relative to the captured view:

| Source | Setting |
| --- | --- |
| env / `.env` | `BLOOD_DRIVE_REDACT_REGIONS="x,y,w,h;x,y,w,h"` |
| env / `.env` | `BLOOD_DRIVE_REDACT_MODE=solid` (default) or `blur` |
| `agent` CLI | `--redact x,y,w,h` (repeatable), `--redact-mode solid\|blur` |
| `mcp` CLI | `--redact x,y,w,h` (repeatable), `--redact-mode solid\|blur` |

- `x,y` are non-negative view pixels; `w,h` are positive. Multiple rectangles
  are separated by `;` (whitespace around segments/numbers is accepted). Invalid
  regions/modes fail configuration rather than silently capturing unredacted.
- `solid` overwrites the clamped rectangle with opaque black `(0,0,0,255)`.
  `blur` applies two separable box-blur passes inside the rectangle (clamped
  edges, no samples outside the rectangle); `solid` is the strongest and
  recommended default.
- Redaction runs in `Driver.observe()` after capture and before the PNG is used
  for a provider request, `observe` output, saved `observe --out`/MCP
  `save_path`, or MCP `desktop_observe` returned image (including supplied
  `image_path`/`image_url` images). If redaction fails (unsupported/corrupt PNG),
  the capture fails closed: no unredacted image is returned or uploaded.
- Zero configured regions is a byte-for-byte no-op (the original PNG bytes are
  returned unchanged).
- Image dimensions and the coordinate space (`view`, normalized `0..1000`
  actions, pixel click coordinates) are unchanged. Redaction does not alter
  local click targeting.
- The pure-Blood PNG codec handles non-interlaced PNG screenshots at bit depths
  8/16 (RGB/RGBA/gray/gray+alpha) and palette/gray 1/2/4/8-bit, preserving
  dimensions. Interlaced/APNG or non-PNG supplied MCP images fail closed when
  redaction is configured.
- Redaction is spatial only: secrets outside the configured rectangles are
  still visible to the model. It does not OCR the screen or auto-detect
  password fields/windows. Choose rectangles for password managers, terminals,
  chat panes, notification banners, etc. An optional OCR-based secret filter is
  still future work.

## 2. Secret-like typed-text safety floor

`types.blood` provides `looks_like_secret(text)`, `redact_text(text)`,
`redact_action(action)`, `redact_description(action)`,
`describe_actions_redacted(actions)` and `write_action_redacted(...)`.

High-confidence patterns currently redacted/flagged:

- Provider tokens: `sk-...` (OpenAI/Anthropic/OpenCode-style, boundary +
  length), GitHub `ghp_`/`gho_`/`ghu_`/`ghs_`/`ghr_`/`github_pat_...`, AWS
  `AKIA...`/`ASIA...` access-key IDs.
- PEM/OpenSSH private-key blocks (`-----BEGIN ... PRIVATE KEY-----`).
- Sensitive assignments such as `password=...`, `passwd: ...`, `api_key=...`,
  `token=...`, `client_secret=...`, `authorization: ...`, `cookie: ...`
  (case-insensitive key, `=` or `:`, optional quotes).
- `Bearer <token>` values.
- Luhn-valid 13–19 digit payment-card-like number sequences (spaces/hyphens
  allowed).
- Data URLs (`data:...;base64,...`) are redacted as `[data-url redacted]` in
  logs/errors so screenshots never leak through diagnostics.

Policy when actions are about to execute:

- `agent` with `--approval ask` or `smart`: the approval prompt shows only the
  redacted description (for example
  `type("[redacted secret-like text]")`) and asks for an explicit `y/yes`; the
  raw secret is never printed, logged or added to history.
- `agent` with `--approval auto`: secret-like `type` actions are refused (not
  auto-executed) and history/audit record `refused_secret`.
- MCP `desktop_act live:true`: secret-like `type` actions are rejected because
  MCP has no interactive approval path. Dry-run output redacts the text and
  marks `secret_like_text_rejected_live: true`.
- CLI `act --live` rejects secret-like typed text; direct `blood-drive type
  "..."` is a single explicit user-invoked action and is not intercepted, but
  it never echoes the text to logs/audit.
- `Move`/normal words such as "password", "Enter your password", "password
  field" and window titles are not blocked; only actual secret-like *typed
  text/assignments* match.
- Provider/model `summary`, `done`, `ask`, and history lines pass through
  redaction on display and in audit records.

Limitations: heuristics cannot catch every format (novel prefixes, unprefixed
random secrets, secrets split across multiple actions, secrets read from the
screen rather than typed). Luhn-valid numeric IDs can false-positive; very
short secrets may not match. This floor complements, not replaces, user review.

Provider errors/diagnostics: `provider.blood` runs snippets of model/provider
error responses through the same redactor (including data-URL/secret masking)
and never logs headers, API keys or request bodies. Config status still shows
only `set (N chars)`/source names.

## 3. Undo last action (scroll only)

- `Driver` keeps a lightweight last-action record (kind, redacted description,
  whether reversible, and the scroll position/delta/view). Wait/annotations do
  not replace it; a subsequent click/drag/move/type/key makes the last action
  non-undoable.
- Only the most recent **scroll** action is reversible: `Driver.undo_last()`
  sends `Scroll { dx: -dx, dy: -dy }` at the stored scroll location/view. It is
  one-shot and clears the record. Clicks, drags, typing and key presses cannot
  be generically undone and fail with a clear message.
- CLI: `blood-drive undo` executes the reverse scroll; `blood-drive undo
  --clear` discards the record. MCP: `desktop_undo { live?, clear? }` —
  dry-run by default reports `undoable`/`action`; `live:true` requires
  `--allow-live` and is rejected in guide-only mode; `clear:true` only clears
  state and injects no input.
- For cross-process `blood-drive undo`, the scroll record is persisted in
  `BLOOD_DRIVE_STATE_DIR` (default `.blood-drive`) as `undo.json` with mode
  `0600` (directory `0700` on POSIX). It contains only version/kind, optional
  pointer x/y, dx/dy and view rectangle — no keys, typed text or images. Symlinked
  state files are refused; non-scroll actions clear the file. Add `.blood-drive/`
  to your ignore patterns (already in this repo's `.gitignore`).

## 4. Privacy-preserving audit log

Enable with `BLOOD_DRIVE_AUDIT_LOG=path` (env or `.env`), `agent --audit PATH`,
or `mcp --audit PATH`.

Each line is one JSON object appended to the file:

```json
{"ts":"2026-...Z","event":"action","step":2,"provider":"custom","model":"mock-vision","action":"type(\"password=[redacted]\")","status":"executed","error":"","tokens_in":0,"tokens_out":0}
```

- Events: `observe`, `plan`, `action`, `annotate`, `provider_error` (agent/MCP
  use per-step/per-action records). Fields: `ts` (RFC3339 UTC), `event`, `step`,
  `provider`, `model`, `action` (redacted description), `status`, `error`
  (redacted/truncated), `tokens_in`, `tokens_out`.
- Never logged: screenshots/pixels/base64, data URLs, prompts/goals, raw typed
  text, API keys/tokens/cookies, request/response bodies. Action/error text is
  passed through redaction again defensively and truncated.
- File creation/appends use mode `0600` (POSIX) and refuse symlinks or
  non-regular files. Parent directories are created when missing. `audit_init`
  fails startup if the path cannot be opened privately; per-record append
  failures in the agent emit a single warning instead of leaking content or
  crashing mid-action.
- The log is local, unencrypted and append-only by convention (not tamper-proof
  or access-controlled beyond file mode). Protect the directory; `doctor`
  warns if a configured audit file is group/world accessible or a symlink.
  Windows does not enforce POSIX mode bits; rely on Windows ACLs there.

## 5. Config/secret file permission checks

- On startup (non-doctor commands) and in `doctor`, `.env` /
  `BLOOD_DRIVE_ENV_FILE`, `BLOOD_DRIVE_CONFIG` and configured audit logs are
  inspected with `lstat`: symlinks and non-regular files warn, and POSIX
  group/world-readable modes warn (`chmod 600` recommended). Warnings are
  non-fatal except that config loading refuses a symlinked/non-regular `.env`
  or `BLOOD_DRIVE_ENV_FILE` (`BadInput`).
- `doctor` prints redaction configuration (count/mode), audit log status,
  secret-safety status (`enabled`) and any warnings; `doctor --json` includes
  `redaction_regions`, `redaction_mode`, `audit_log_enabled`, `secret_safety`
  and `warnings`.
- Windows cannot express POSIX owner/group/world bits through this API; mode
  warnings are skipped there while symlink/regular-file checks remain. File
  creation mode `0600` is still requested through the platform API.

## 6. Threat model and limits

In scope: accidental leakage of marked screen regions to model providers or
MCP clients; accidental model/agent typing of obvious secrets; accidental
secret/image data in console history, provider error snippets or audit logs;
casual exposure of `.env`/audit files through loose permissions; one-step
reversal of an accidental scroll.

Out of scope: a compromised model/provider or local attacker with your user
permissions; secrets outside redaction rectangles; screen-recorded secrets read
from OCR/screen; OS-level sandboxing of input; reversing clicks/typing; encrypted
or tamper-evident audit storage; per-window/OCR automatic redaction; all
provider token formats. MCP live input remains powerful even with these
checks; use `--allow-live` intentionally and keep guide-only/dry-run defaults.
