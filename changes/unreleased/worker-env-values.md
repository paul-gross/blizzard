---
kind: added
surfaces: [config]
---

A runner has two new live settings for values only its workers see: `worker.env`, a table of names to string values, and
`worker.env_file`, the absolute path of a `KEY=VALUE` file read at each worker launch. Neither reaches the runner's own
`git`, `winter`, probe, or check children, and `worker.env` wins a name both state. A name the runner writes itself, or
one in the `ANTHROPIC_MODEL` family, is refused; an unreadable file, or a refused name in it, fails the launch naming
the file and line. An `ANTHROPIC_MODEL` family name in `worker.env_passthrough` now reaches no worker, and the runner's
start warns once.
