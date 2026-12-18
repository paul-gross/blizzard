---
kind: fixed
surfaces: [cli, http-api]
---

`blizzard runner add` on a host whose key cannot seal is refused before the hub is asked, with a one-line error, or
`409 host_key_unusable` from a running host. The hub no longer gains a runner the host holds no token for.
