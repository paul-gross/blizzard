---
title: Overview
when_to_read: When identifying Fleet components and your session's role
links:
  - connection
  - workers
  - runner-hosts
---

# Overview

Winter Fleet moves work through a graph of steps. A hub coordinates the work; runners execute it.

| Component   | What it is                                                                                    |
| ----------- | --------------------------------------------------------------------------------------------- |
| Hub         | The shared service that owns work state, graph progress, questions, decisions and delivery.   |
| Tenant      | An isolated scope on a hub; every work read or change names one.                              |
| Project     | A group of repositories and work sources inside a tenant.                                     |
| Chunk       | The unit of work the hub schedules, holding one or more work items from a tracker or the hub. |
| Graph       | The ordered steps a chunk moves through: worker steps, hub steps and human decisions.         |
| Runner host | A machine-local daemon hosting one or more runners and their environments.                    |
| Runner      | Claims eligible chunks for its projects and leases each step to a worker session.             |
| Worker      | An agent session carrying out one leased node-step.                                           |

## Client roles

The Fleet CLI has two roles. `winter hub` talks to a hub: status, chunks, projects, questions and administration.
`winter runner` talks to a runner host: local availability and controls, and the interfaces a leased worker uses. Each
role works without the other installed, and each carries this same guide under `winter hub context` and
`winter runner context`.

A machine running either client need not host a hub or a runner. A hub answering on this machine is not evidence that it
is the hub your work belongs to.

## Identify this session

| Session                                 | How to proceed                                                                                             |
| --------------------------------------- | ---------------------------------------------------------------------------------------------------------- |
| Human operator or interactive assistant | Use the hub, tenant and project your workspace declares, within the authority your sign-in grants.         |
| Leased fleet worker                     | Take the chunk, node, lease and permitted actions from your execution context; never infer them elsewhere. |
| Host operator                           | Administer a runner host only on the machine responsible for it.                                           |

Participating in a factory neither makes a session a fleet worker nor grants it operator authority. A task to inspect
work is not permission to change its graph, priority, credentials or host.

This guide explains how to use the clients. Live chunk state, graph declarations, published artifacts, configured
prompts and worker assignments come from the fleet through their own commands, not from this guide.
