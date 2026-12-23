# Overview

The ideas behind Winter Fleet, each with a picture. To try it first, follow the quick start in the
[README](../README.md).

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="media/hero-tabs-dark.png">
    <img src="media/hero-tabs.png" alt="Two halves. By hand: you sit at the centre of eight agent tabs; two are working and six wait on you, done and waiting, asked a question, stuck or idle. With Winter Fleet: your queue, where one item waits its turn, feeds eight agents working at once; their work lands in api, web and infra in order, one question comes to you, and it keeps going while you sleep." width="840">
  </picture>
</p>

## Winter Fleet's focus

Winter Fleet mechanizes handing work to agents, deterministically. Anything outside that is deliberately yours to
control.

Winter Fleet assumes a capable agent, dropped into your workspace, can follow the conventions your repos already have:
how they build, how they test, what "done" means. So that knowledge stays in your repos, not in Winter Fleet. What
Winter Fleet owns is the part an agent can't be trusted with just by being good at its job: delivering exactly once,
recovering from a crash, keeping spend in check, and keeping a truthful record of what happened.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="media/pillar-scope-dark.png">
    <img src="media/pillar-scope.png" alt="Two halves. Left, inside Winter Fleet, what it owns: agent orchestration (a shared queue, distributed runners, driving agents one step at a time); workflow design (graphs you write: steps, loops, gates); gardening, or organic engineering (evaluating the code on a cadence, managing findings and proposals); governance (spend caps on every runner, your human gates where you want them); and telemetry and data (fine-grained token usage and cost, OTEL traces for each chunk of work, NDJSON fact exports). Right, what it plugs into: work sources such as GitHub issues, so your backlog stays where it is; forges such as GitHub, with your CI/CD pipeline's checks, merge policies and pipelines, which Winter Fleet relies on but never runs; workspaces, winter or worktrees, bring your own or use ours; and the coding harness, Claude Code or OpenCode. No second backlog, no build system, no per-app config." width="840">
  </picture>
</p>

## Engineer the loop around the agents

You decide how work moves through your agents by writing a workflow graph: plan, build, verify, review, deliver, or
whatever steps your team actually uses. Winter Fleet comes with a few ready-made graphs you can start from and tweak.

When a step finishes, the agent picks an outcome, like pass or fail, and the graph decides what happens next. If verify
or review fails, the work goes back to build to get fixed. Reviews start a fresh session so they look at the code with
fresh eyes, while build picks up where it left off so it remembers what it already tried.

By default, nothing merges until your CI passes, so "the tests pass" means CI said so, not the agent. And when an agent
gets stuck and needs you, `winter runner takeover <chunk>` opens that agent's session right in your terminal so you can
jump in.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="media/pillar-loop-dark.png">
    <img src="media/pillar-loop.png" alt="Two workflow graphs. Top: the packaged advanced graph, plan, plan-review, build, verify, review, pre-release and deliver. A failed plan-review loops back to plan, and a failed verify or review loops back into build. A conflict or failed check at deliver goes to resolve, which delivers again. Each verdict is an edge, and Winter Fleet carries the work along it. Bottom: your own graph, a four-step bug triage of triage, reproduce, fix and deliver, where cannot-reproduce loops back to triage, beside the YAML that defines it: a prompt for each node, each verdict an edge, a prompt for each edge." width="840">
  </picture>
</p>

## Grow from one laptop to a whole org

You can start alone, on a side project or on the repo you work on. The **hub** is the control plane that holds the queue
and the workflow graphs, and a **runner** is the daemon that runs coding agents on its own machine. A hub and a runner
on one laptop, on the default SQLite store, is a complete deployment.

When your team wants in, you move the hub to a shared host or a cloud machine. Each engineer runs their own runner and
owns their agents' work, and those agents run on the subscriptions the engineer already pays for. An org splits its work
into projects, and each runner serves one or more of them.

Runners always call the hub, and the hub never reaches into a machine. Tenants, SSO and roles are there when an operator
needs them, as the [deployment docs](./deployment.md) describe.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="media/pillar-scale-dark.png">
    <img src="media/pillar-scale.png" alt="Three stages of one system, left to right. Solo: a hub and a runner on one laptop. Team: one shared hub with four runners calling in to it, one of them on a shared cloud host. Org: one hub, three projects named storefront, platform and analytics, and four runners that each call the hub and serve one or more of those projects." width="840">
  </picture>
</p>

## Land changes in multiple repos

A **chunk** is the unit of work. One chunk holds every repository a change touches, and the runner gives it an
environment with its own worktree of each. At delivery, each repository lands under its own landing policy, in the order
its project sets, and the hub records each landing so a retry never lands a repository twice.

A runner holds a chunk under a lease, and each lease carries an epoch. A stale worker can never overwrite its
successor's delivery, and a `kill -9` at any moment loses at most the tokens in flight. Missing CI checks, a
branch-protection refusal, or a pull request closed without merging escalates to a person instead of being bypassed.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="media/pillar-landing-dark.png">
    <img src="media/pillar-landing.png" alt="Three bands. Top: one chunk touching api, web and infra goes to the hub, which lands them on GitHub one at a time in the project's order. api merges once CI passes, web fast-forwards once CI is proven, and infra is parked for a person to merge. The hub keeps a record of each landing so a retry never lands twice. Middle: chunks land on a branch in arrival order, while another chunk lands alongside on a release branch. Bottom: when delivery doesn't land, the work goes back into the graph. A conflict or failure goes to resolve, an inherited failure goes back to build, and the hub stops for a person only when it can't act safely." width="840">
  </picture>
</p>

## Gardening

A **routine** sweeps your project along an axis you define, and records each problem it finds as a **finding** with its
location. A finding stays live until a later run sees it gone or a person closes it.

The fleet then writes **proposals** that cite the findings behind them. A person accepts or declines each one, and an
accepted proposal becomes a work item for the fleet. When that work lands, the findings it answered are marked
delivered, and the routine's next run checks that each one is gone.

Each finding records the commit that introduced it. From there you can trace it back to the chunk that landed that
commit, the graph that let it through, and the runner that did the work. That gives frontier agents what they need to
find the root cause of the weeds that grow in through everyday engineering.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="media/pillar-garden-dark.png">
    <img src="media/pillar-garden.png" alt="One clockwise cycle. A cadence triggers a routine, which sweeps your project and records findings, each with its location, such as auth.rs:41, tax.go:ApplyRate and cart.ts:72. A proposal cites those findings. A person accepts it or declines it, and an accepted proposal goes to the hub as new work in the queue for the fleet." width="840">
  </picture>
</p>
