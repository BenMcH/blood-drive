# blood-drive

Skydive-style desktop agent client written in Blood 0.0.27. Bring your own model tokens
(OpenAI / OpenCode / OpenAI-compatible endpoints) and drive a desktop with a
real-time capture -> model -> action loop. The same engine is exposed as an MCP
server (`blood-drive mcp`).

Rules:
- Run `blood check`, `blood test`, and `blood lint` after edits (with `BLOOD_CPU=generic`).
- Keep platform specifics behind the backend layer (`linux_*.blood`, future `macos_*.blood`).
- Docs under `docs/`; no secrets in the repo.
