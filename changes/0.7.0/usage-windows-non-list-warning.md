---
kind: fixed
---

The hub log now warns when a subscription usage sample arrives with a `windows` value that is not a list, including
`null`. The sample is still recorded with no windows, and a sample that omits `windows` logs nothing.
