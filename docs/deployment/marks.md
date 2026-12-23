# Marks

A mark is one emoji or one small image shown for a workflow graph or one of its nodes. Marking is optional: a graph or
node without a mark goes by its name.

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

`winter hub graph mint` reads each `icon:` file and sends its media type and bytes in place of the path, as it does a
prompt file. A definition sent on standard input or posted to `POST /api/graphs` is sent as is, so its `icon:` is
already `{media_type, data}`, the bytes in base64; a path there is refused. A bad mark is refused `422` with the
definition's other errors, each naming the graph or the node.

A mark is part of what a mint freezes. A graph minted without one keeps none; to add or change a mark, mint the
definition again.

## Reading marks

Every graph read carries `mark` on the graph and on each node: `{emoji, icon_digest}`, one of them set, or `null`.
`GET /api/marks/graphs` lists every marked graph by `graph_id` and every marked node by `node_id`, retired and
superseded graphs included. `GET /api/marks/icons/{digest}` serves an image, with its media type, the digest as the
`ETag`, `Content-Security-Policy: default-src 'none'` and `X-Content-Type-Options: nosniff`. These reads need
`fleet:view`.
