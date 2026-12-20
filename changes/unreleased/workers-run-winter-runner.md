---
kind: changed
surfaces: [cli]
upgrade-guide: workers-run-the-native-runner-client
---

Workers run `winter runner`, the native Runner client: the packaged graphs, the worker preamble, the ask command, the
heartbeat and session-end hooks and the instructions the hub adds to a step name it in place of `blizzard runner`. A
chunk on an already minted graph sees both: its own prompts keep `blizzard runner`, which still works.

## Upgrade

Install the native Runner client on every runner host **before upgrading the hub**, one still on the older release
included. Without it, workers on the upgraded hub cannot ask a question or submit their work.
