---
kind: changed
surfaces: [cli]
---

The help of every `winter hub` and `winter runner` command is rewritten in plain words: no markup, "create" where it
said "mint", a description for every argument, and examples on each command that takes several arguments, a repeated one
or a value with a syntax of its own. A command that a guide covers ends by naming it, as
`For guidance, run 'winter hub context work/prepare'.` An option's variable and default never break across lines.

`winter hub context topics` and `winter runner context topics` list every guide with when to read it, and the new
`variables` and `exit-codes` guides give each environment variable the clients read and what each exit code means. A
guide now opens with its title; its `<!-- source: builtin … -->` provenance line moved to the end. `help <guide>` names
the command that prints the guide. `winter hub config export --version` still parses but no longer shows in help, since
3 is the only version the hub exports.
