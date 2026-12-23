---
kind: security
surfaces: [http-api]
---

A runner that starts while its hub cannot answer no longer opens its pages and API to everyone who reaches its web port:
until the hub has said whether it has sign-in, a request over the network needs a signed-in session, and the runner asks
again at most every 30 seconds. A runner whose hub has no sign-in therefore answers `401` over the network after each
start until its hub has answered once. Commands on the runner's own machine keep working through its socket.
