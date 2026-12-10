---
kind: removed
surfaces: [http-api, cli, config]
breaking: true
breaks:
  - RoutineCreateRequest.slug
  - RoutineEntry.slug
retires: deprecate-routine-name-as-slug
---

A routine create must state its `slug`, on `POST /api/projects/{project}/routines` and on the deprecated
`POST /api/routines`; a create stating only `name` is refused with a field error on `slug`. A configuration document
routine entry must state `slug` too, and one without it is refused at apply, dry run included, naming the entry and the
field. `GET /api/config/schema/routines` marks `slug` required. `name` stays optional and, when omitted, takes the slug.
`blizzard hub routine create` already states the slug.

## Upgrade

State `slug` on every routine create, and add `name` only when a display name different from the slug is wanted. In a
configuration document, give every `routines` entry a `slug`. Upgrade a `blizzard` CLI from a release before the routine
slug, since its `hub routine create` sends only the name.
