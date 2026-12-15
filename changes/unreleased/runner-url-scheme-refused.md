---
kind: fixed
surfaces: [cli]
---

A `--runner-url` whose scheme is not `http` or `https` is now refused before any request is made, and the refusal
shows neither the URL nor its scheme, where a scheme-less `user:password@host` URL could print its user as the scheme.
