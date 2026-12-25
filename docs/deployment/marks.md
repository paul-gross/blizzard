# Marks

A mark is one emoji or one small image. Whatever carries no mark goes by its name. Mark a graph, its nodes and its ends
in the definition, and a host or runner in its settings.

## The rules

A mark is an emoji or an image, never both.

- **An emoji** is at most 16 code points, with no whitespace, control character, or ASCII letter; a digit, `#` or `*`
  stands only as a keycap's base.
- **An image** is a PNG or WebP of at most 32 KiB, its bytes matching its type. SVG is refused.

An [urgency's mark](./urgencies.md#the-fields) follows the same rules.

## Marking a graph and its nodes

Beside its `name`, a graph definition takes `emoji:` or `icon:`, and so does each entry under `nodes:`:

```yaml
name: release-train
emoji: "🚂"
entry: build
ends:
  done:
    icon: ./icons/done.png
  stopped:
    emoji: "🛑"
nodes:
  build:
    icon: ./icons/build.png
    executor: runner
    # ...
  ship:
    emoji: "🚢"
    executor: hub
    # ...
```

| Field   | Meaning                                                                                                |
| ------- | ------------------------------------------------------------------------------------------------------ |
| `emoji` | The emoji. Quote it: YAML reads an unquoted `#️⃣` as a comment, which leaves the graph or node unmarked. |
| `icon`  | The path of a `.png` or `.webp` file, relative to the definition file.                                 |

Under `ends:`, mark `done`, `stopped` or both with the same fields as a node. No other key is accepted there. The
diagram shows the `done` mark at its end. A finished or stopped chunk shows the corresponding mark on its step and in
its history, from the graph it ended on. Omit `ends:` to leave both ends unmarked.

`winter hub graph mint` reads each `icon:` file and sends its media type and bytes in place of the path, as it does a
prompt file. A definition sent on standard input or posted to `POST /api/graphs` is sent as is, so its `icon:` is
already `{media_type, data}`, the bytes in base64; a path there is refused. A bad mark is refused `422` with the
definition's other errors, each naming the graph, node or end.

A mark is part of what a mint freezes. A graph minted without one keeps none; to add or change a mark, mint the
definition again.

## Marking a host and a runner

The host's settings record and each runner's take the same two keys:

| Key              | Meaning                                                                                     |
| ---------------- | ------------------------------------------------------------------------------------------- |
| `mark.emoji`     | The emoji.                                                                                  |
| `mark.icon_file` | The path of a PNG or WebP file on the host. A relative path starts at the host's directory. |

```sh
winter runner settings set mark.emoji '"🚂"' --host
winter runner settings set mark.icon_file '"icons/builder.png"' --runner <id>
winter runner settings unset mark.icon_file --runner <id>
```

A value is a TOML literal, so its quotes reach the command.

Setting one key while the other is set is refused, naming both. To change an emoji for an image or back, unset the one
in place first, or state both in one `PATCH` of the [settings API](./runner-settings.md#operate):
`{"set":{"mark.icon_file":"icons/builder.png"},"unset":["mark.emoji"]}`. A settings document never unsets a key, so
`winter runner settings apply` cannot make that change by itself.

In `winter-host.toml`, `[mark]` marks the host and `[runner.mark]`, under its `[[runner]]`, marks a runner. The file
seeds only a key with no stored entry. A runner without a mark has none: it never takes its host's.

The image file is judged when a write sets `mark.icon_file`: a file that is missing, is SVG, is over 32 KiB, or is
neither PNG nor WebP by its bytes is refused `422`. Afterwards the host reads it at each report, so replacing the file
changes the mark with no settings write. A file that can no longer be used is logged once and stops nothing: the hub
keeps the mark it holds.

A runner and a host report their mark each tick, with no restart. The report names an image by its digest, and the image
itself is uploaded once, when the hub does not hold it. A host reports only when it holds a
[host token](./runner-auth.md); a host without one shows no mark at the hub.

## Upgrade order

A hub from before marks ignores what a graph definition, a host, or a runner states of one, without refusing it. Once
the hub is upgraded, hosts and runners mark themselves at their next report; a graph minted before then has to be minted
again.

A hub that supports graph and node marks but not end marks accepts `ends:` and ignores it. After upgrading the hub,
mint the definition again to give the new graph its end marks.

## Reading marks

Every graph read carries `mark` on the graph and on each node: `{emoji, icon_digest}`, one of them set, or `null`. The
graph's `ends` maps each marked end to a mark of the same shape. `GET /api/runners` and `GET /api/hosts` carry `mark` on
each runner and host in the same shape. `GET /api/marks/graphs` lists marked graphs by `graph_id`, nodes by `node_id`
and ends by `graph_id` and `end`, retired and superseded graphs included. `GET /api/marks/icons/{digest}` serves an
image, with its media type, the digest as the `ETag`, `Content-Security-Policy: default-src 'none'` and
`X-Content-Type-Options: nosniff`. These reads need `fleet:view`.
