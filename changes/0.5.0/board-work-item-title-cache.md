---
kind: changed
surfaces: [board]
---

The board keeps work item titles for about an hour instead of five minutes, re-reads them in the background as they age,
and keeps them across live updates and reconnects. A title that could not be read now says `Failed to reach the forge`,
with the reason on hover, and is retried after two minutes. The board reads titles in batches of 16.
