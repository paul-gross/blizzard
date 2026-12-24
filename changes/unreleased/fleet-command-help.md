---
kind: changed
surfaces: [cli]
---

The help of a single `winter hub` or `winter runner` command now takes the layout the other Winter tools share: its
summary and description, then `Usage:`, `Arguments:`, `Options:` and `Target options:`, wrapped to 100 columns. Each
option's variable, default and possible values print after its description, as `[env: WH_URL]` and
`[default: http://127.0.0.1:8421]`, instead of inside it.

The text of errors changed and no exit code did. An error starts with a lower-case `error:`, and a refused command,
option or value is quoted; a mistyped command, option, value or guide gets a `tip:` naming up to three close names, as
`winter hub chnk` suggests `chunk`. A usage error still exits 2, ends with the command's usage and how to get its help,
and prints nothing on stdout.
