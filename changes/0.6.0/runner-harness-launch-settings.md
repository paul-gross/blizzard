---
kind: added
surfaces: [config]
---

A runner has five new launch and transcript settings. `runner[].harness.identity_timeout_seconds` (default 60) is how
long a fresh worker launch waits for its session id. `runner[].claude_code.default_model` (default `"claude-opus-5"`) is
the model a Claude Code worker runs on when nothing names one. `runner[].claude_code.transcript.max_file_bytes` (default
64 MiB), `.max_batch_bytes` (default 8 MiB) and `.context_tail_bytes` (default 1 MiB) bound how much of a Claude Code
transcript one read takes.
