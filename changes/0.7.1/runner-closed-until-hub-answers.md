---
kind: security
surfaces: [http-api]
---

A runner that starts while its hub cannot answer no longer opens its pages and API to everyone who reaches its web port.

**Who is affected:** every runner from 0.2.0 to 0.7.0 whose hub has sign-in turned on and whose web port other people or
machines can reach. If such a runner started while its hub was down, still starting or unreachable, anyone who reached
that port could read its pages, pause it and change its settings without signing in, until the runner restarted.

**What to do:** update every such runner to 0.7.1 and restart it. Until you can, restart the runner while its hub is up,
then open one of the runner's pages while the hub is still up. If the page sends you to sign in, the runner is closed
and stays closed until its next restart.

**What changes:** until the hub has said whether it has sign-in, a request over the network needs a signed-in session,
and the runner asks again at most every 30 seconds. A runner whose hub has no sign-in therefore answers `401` over the
network after each start until its hub has answered once. Commands on the runner's own machine keep working through its
socket.
