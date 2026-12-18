---
kind: fixed
surfaces: [http-api]
---

The urgency list no longer slows, and then times out, as open chunks accumulate. Each urgency's open-chunk count is now
counted by the database instead of rebuilt chunk by chunk, and the delivery tick likewise looks only at chunks standing
at a hub step. Responses and what the tick submits are unchanged.
