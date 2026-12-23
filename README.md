<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/identity/logo-hubflake.svg">
    <img src="docs/identity/logo-hubflake-light.svg" alt="" width="96" height="96">
  </picture><br>
  Winter Fleet
</h1>

<p align="center">Orchestration for autonomous fleets of coding agents</p>

<p align="center">
  <a href="https://github.com/user-attachments/assets/cd7eca5c-e007-42bb-b410-e27a5e692537"><img src="https://github.com/user-attachments/assets/4486b16c-05f6-490e-a51e-14bcfd2e6758" alt="The Winter Fleet board during one bug fix. A shopper was charged twice, and a runner with a free agent claims the bug. The agent asks a person one question and builds on the answer. The fix is tested, then review catches a gap and sends it back. The second round passes, and the pull requests in two repositories land once their checks are green. Opens the video." width="840"></a>
  <br><a href="https://github.com/user-attachments/assets/cd7eca5c-e007-42bb-b410-e27a5e692537">▶ Click to play the full video</a>
</p>

You queue work from your backlog, and runners on your own machines carry it through a workflow graph you control. The
code lands, or the fleet stops and tells you exactly where it needs you and why. Winter Fleet is designed to move you
from **human in the loop** to **human on the loop**, one gate at a time.

Winter Fleet is pre-1.0. It is built on its own fleet every day, and a minor release may still carry a breaking change,
as [versioning](./docs/versioning.md) explains.

📚 **Documentation:** <https://paul-gross.github.io/winter-docs/fleet/>

## ✨ Features

- **Workflow graphs you write**: YAML decides the steps an agent takes, such as plan, build, verify, review and deliver,
  and where the work goes when one fails. Ready-made graphs come with it.
- **One change across several repositories**: a piece of work holds every repository it touches. Each one lands in the
  order you set, under its own policy, and a retry never lands a repository twice.
- **Your CI decides**: by default the hub merges a pull request only when its checks pass. A repository can instead wait
  for a person to merge.
- **People where you want them**: agents ask when they are blocked, a graph can hold work at a gate for your decision,
  and `winter runner takeover` opens a stuck agent's session in your terminal.
- **Gardening**: routines sweep your project on a schedule and record what they find. The fleet proposes fixes, and the
  ones you accept become work in the queue.
- **One laptop to a whole org**: start with a hub and a runner on your own machine. Later, share the hub and give each
  engineer a runner, with projects, tenants, sign-in and roles when you need them.
- **Crash recovery**: a `kill -9` at any moment loses at most the tokens in flight, and a stale worker can never
  overwrite the delivery of the one that replaced it.
- **Spend in view**: every step's tokens and cost are recorded, and you can cap what a runner spends.
- **The tools you already have**: work comes from GitHub issues or the hub's own queue, agents run in Claude Code or
  OpenCode, and they work in a [Winter workspace](https://github.com/c5xlabs/winter-workspace) or plain Git worktrees.

## 🚀 Installation

You need:

- Linux, with Git; the clients also run on macOS
- [uv](https://docs.astral.sh/uv/getting-started/installation/), which installs the services
- [winter](https://github.com/c5xlabs/winter#-installation) 0.2.0 or newer, which installs and runs the clients
- [Claude Code](https://code.claude.com/docs/en/setup), signed in, with `claude` on your `PATH`; it is the coding agent
  a new runner starts

Winter Fleet has two parts: `winter-fleet` runs the services, and the `winter hub` and `winter runner` clients talk to
them. Install both in a new directory, which the quick start then works from:

```sh
mkdir my-fleet && cd my-fleet
v=0.7.0

curl -fsSLO "https://github.com/c5xlabs/winter-fleet/releases/download/v$v/winter-fleet-$v-requirements.txt"
uv venv --python 3.12
. .venv/bin/activate
uv pip sync --require-hashes "winter-fleet-$v-requirements.txt"

winter install hub "$v"
winter install runner "$v"
printf '[versions]\nhub = "%s"\nrunner = "%s"\n' "$v" "$v" > .winterrc
```

`.winterrc` selects the client versions for this directory and everything below it, the agents' own worktrees included.
[Verifying a release](./docs/verifying.md) shows how to check what you downloaded.

For a shared hub, [run the container image with Docker Compose](./docs/install.md) or
[install the services under systemd](./docs/deployment/install.md).

## 🏔️ Quick start

These steps take you from nothing to a hub with a runner pulling work, all on one machine. The **hub** holds the queue
and the graphs, and a **runner** runs the agents.

Start the hub:

```sh
winter-fleet hub init hub       # writes its configuration and a SQLite store
winter-fleet hub host hub       # serves the board at http://127.0.0.1:8421/ until you stop it
```

In a second shell, in the same directory, load the packaged graphs and set up a runner:

```sh
. .venv/bin/activate
winter hub graph sync           # safe to run again; do so after every upgrade
winter-fleet runner init runner # writes its configuration and registers it with the hub
```

Tell the runner which repository to work in, one you can push to, by adding this to the end of
`runner/winter-host.toml`:

```toml
[[workspace]]
id = "workspace-local"
provider = "basic"
base_branch = "main"               # the branch the work starts from

[[workspace.repo]]
name = "todo-mvc"
url = "https://github.com/you/todo-mvc.git"
```

Then start it. Its agents run commands without asking for approval, with everything your account can reach, so read the
[security policy](./SECURITY.md) first:

```sh
winter-fleet runner host runner # pulls work from the hub until you stop it
```

The agents push their branches to the repository themselves. For the hub to open the pull request and land it, open a
third shell in the same directory and give the hub
[a credential and a record of the repository](./docs/deployment/repositories.md), then link that record to the hub's
`default` project:

```sh
winter hub project link default --repository <slug>
```

The hub waits for the repository's CI before it merges. If the repository has none, also run
`winter hub repo edit <slug> --allow-no-ci`.

Do all three before you start any work: without them, delivery fails and the work goes back to the agent, which spends
tokens on it again.

In that third shell, give the runner something to do. The hub has a queue of its own, so this needs no issue tracker:

```sh
echo "Add a CONTRIBUTING.md that says how to run the tests." |
  winter hub item create --title "Add a CONTRIBUTING.md" --body-file -
# created hub:1 → chunk ch_01…
winter hub chunk promote ch_01…
```

A **chunk** is one piece of work on its way through a graph. It waits until you promote it, and then the runner picks it
up. Follow it on the board, or with `winter hub chunk get ch_01…`.

## ⚙️ Configuration

`init` writes a commented file for each service: `hub/winter-hub.toml` and `runner/winter-host.toml`. The
[deployment docs](./docs/deployment.md) explain every setting, and `winter hub context` and `winter runner context`
explain the clients offline. The [operator docs](./docs/index.md) cover the rest, from upgrades to backups.

## 🧩 How it works

A runner asks the hub for work, gives each chunk an environment with a worktree of every repository, and runs an agent
one step at a time. When a step finishes, the agent picks an outcome, such as pass or fail, and the graph decides where
the chunk goes next. The hub takes the last step itself: it lands the work.

Runners always call the hub, and the hub never reaches into a machine. How your code is built, tested and judged done
stays in your own repositories, where the agents read it.

The [overview](./docs/overview.md) explains each idea with a picture: what Winter Fleet owns and what it plugs into, the
loop, growing from a laptop to an org, landing in several repositories, and gardening.

## 🧭 Principles

- **Harness engineering is the core.** Every tool here exists to understand and control agent drift at each level.
- **Built in the open.** Winter Fleet builds Winter Fleet, and the quality of its own code is the guarantee of what it
  delivers.
- **One tool at every level.** What you learn on your own laptop carries over to your team and your company.
- **A deterministic shell.** The queue, the leases, the fencing and the crash recovery are ordinary deterministic code.
- **A human on the loop by default, and in the loop when you ask.** The packaged graphs run without stopping for anyone,
  and you step in on purpose.
- **Isolated value over ecosystem lock-in.** The industry is moving too fast for one methodology to be worth adopting
  whole.

## Contributing

Winter Fleet is built by its own fleet, whose agents write and land its changes. Ideas and suggestions are very welcome.
[CONTRIBUTING.md](./CONTRIBUTING.md) says how a change lands here.

## License

Source-available under the Functional Source License 1.1 (FSL-1.1-ALv2). Each version converts to Apache License 2.0 two
years after it is made available. See [LICENSE](./LICENSE).
