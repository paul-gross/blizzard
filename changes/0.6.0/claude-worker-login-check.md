---
kind: fixed
---

Claude Code login health now reads credentials from the worker's `CLAUDE_CONFIG_DIR` or `HOME`, unless an explicit
credentials path is configured. The subscription sampler continues to use its own account credentials. When passed
through to a worker, `CLAUDE_CONFIG_DIR` must be an absolute path.
