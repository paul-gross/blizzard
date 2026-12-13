---
kind: added
surfaces: [config]
---

Adds the hub settings `auth.session_idle_seconds`, default 86400, and `auth.session_max_age_seconds`, default 2592000:
how long a sign-in session lasts without activity, and at most. Both are live settings, so an edit through the admin
settings applies to sessions already signed in on their next request, with no restart. A new sign-in cookie's `Max-Age`
follows `auth.session_max_age_seconds`.
