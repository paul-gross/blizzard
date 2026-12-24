---
kind: changed
surfaces: [cli]
---

`winter hub --help` and `winter runner --help`, and the help of every group under them, now open with what the group is
for and list its commands under headings, each with a one-line summary, instead of bare names in alphabetical order.
Both clients accept `-h` wherever they accept `--help`, `-V` beside `--version`, and `help <command>` for a command's
help. The help of a single command and every error are unchanged.
