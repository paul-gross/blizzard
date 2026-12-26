---
kind: changed
surfaces: [http-api, wire, cli]
---

A refusal no longer tells a member granted a role in some projects only about the others. Where it named a chunk they
cannot see, it now says `a chunk in another project`: the chunk that already holds a work item, in `existing_chunk_id`
too, and the chunks that keep another chunk or a work item from being deleted, however many there are. The refusal of an
unclaimed token lists only the work sources their projects link, and a token of any other source is refused as
unclaimed. A write that names a work source or repository none of their projects links is refused as if it did not exist,
and so is unlinking one again after that link was all that showed it to them. A member who sees the whole tenant gets
the same refusals as before.
