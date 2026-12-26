---
title: Connection
when_to_read: Before your first fleet call, or when the target, sign-in or installed client is unclear
links:
  - overview
  - work
---

# Connection

Every fleet call names its destination. A client default is not a destination: the default loopback address may answer
with nothing, or with the wrong service on this machine.

## Choose the hub, tenant and project

Pass the hub with `--hub-url` (or `WH_URL`), the tenant with `--tenant` (or `WH_TENANT`) and, on project-scoped lists,
the project with `--project`. Take all three from your workspace's binding. The deprecated `BZ_HUB_URL` and
`BZ_HUB_TENANT` still work; set either spelling, not both with different values.

<!-- context-example: syntax-only -->

```sh
winter hub project get <project-id> --tenant <tenant-id> --hub-url https://factory.example.invalid
```

<!-- context-example: syntax-only -->

```sh
winter hub status --project <project-id> --tenant <tenant-id> --hub-url https://factory.example.invalid
```

Confirm the returned project and repositories match the task before going further. Commands addressing a chunk by id
take the tenant but not the project, so read the chunk and check its project before you change it.

<!-- context-example: read-only-fixture -->

```sh
winter hub chunk get <chunk-id> --tenant <tenant-id> --hub-url https://factory.example.invalid
```

`winter runner` commands address a runner host instead: `--dir` (or `WR_DIR`) names its local socket directory and
`--runner-url` (or `WR_URL`) a TCP address, with `BZ_RUNNER_DIR` and `BZ_RUNNER_URL` as deprecated aliases. Only the
machine responsible for the host has either.

## Sign in securely

A hub requiring human sign-in issues a session through its login flow, which the client stores for that hub URL:

<!-- context-example: syntax-only -->

```sh
winter hub login --hub-url https://factory.example.invalid
```

Use `--paste` only when the approved headless flow asks for it. Keep tokens in the client's session store or your
approved secret storage, never in Markdown or committed instructions, and do not print them while diagnosing access. A
human session and a runner's machine token are different identities: never borrow one to bypass the other. A permission
refusal calls for the right access, not another identity.

In a session the fleet launched, where `WR_FLEET` is set, hub commands use only the token that session was given and
never a saved sign-in, and `login` and `logout` refuse. `this step has no access to the hub` means the hub wants a
credential the session does not hold: report it, and do not look for another.

## Know which version answers

This guide describes the client that printed it; its last line names that client's version. `winter hub --version` and
`winter runner --version` report the installed clients. The hub reports its own version separately, and a newer or older
hub may refuse a command this client offers or offer one it lacks. When they disagree, stop at the unsupported operation
and ask for a supported client or hub; do not upgrade a live service yourself.

## Bind your workspace

The workspace owns where its factory is and how it participates; the client owns how to operate. Two workspace-owned
fragments carry that: an eager entry every agent loads, and the binding it points to. They are prose the workspace
writes, not a client configuration format, and the client never reads them.

```markdown
<!-- Human-authored workspace context; not a Fleet CLI configuration format. -->

# Factory participation

This workspace participates in Winter Fleet. Participation grants neither operator authority nor a fleet-worker
assignment. Use only the target declared below; do not infer production from a running local hub.

Read `context/project/factory.md`, then run `winter hub context` on a hub client or `winter runner context` on a runner
client before factory interaction. If the binding or required client is missing, ask the operator to supply it; do not
install, scan siblings, or substitute localhost. A leased worker takes its assignment from its execution context.

<!-- Separate workspace-owned binding: context/project/factory.md -->

# Factory binding

| Fact                               | Workspace-owned value                                  |
| ---------------------------------- | ------------------------------------------------------ |
| Hub                                | https://factory.example.invalid                        |
| Tenant / project                   | <tenant-id> / <project-id-or-slug>                     |
| CLI availability                   | <operator-provided executable or supported invocation> |
| Machine responsibility             | Client only; no hub or runner-host administration here |
| Repository / work-source mappings  | <workspace-owned mappings or pointer>                  |
| Local approval / priority policies | <workspace-owned policy pointer>                       |
| Authentication                     | <secure sign-in instructions; no committed token>      |
```

Apply the binding through the options above: `--hub-url`, `--tenant` and `--project` on each call. Once applied,
continue with `work` to inspect a chunk and with `delivery` to follow it from its status to the evidence of its landing.

## When setup is missing

If the binding, the sign-in or the client your task needs is missing, stop and ask the operator to supply it. Do not
substitute localhost, search sibling checkouts for an executable or credentials, install a dependency, start a daemon or
enroll a runner to make a read work.

On a connection or authorization failure, report the target, the command and the error without its secrets. An
unreachable hub, an expired sign-in, a denied permission and an unknown resource are different failures; none justifies
switching targets.
