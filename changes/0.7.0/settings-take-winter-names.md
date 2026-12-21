---
kind: deprecated
surfaces: [config, http-api, cli]
removes-in: "0.9"
upgrade-guide: settings-and-files-take-winter-names
---

The hub reads its environment settings as `WH_*` and a runner host as `WR_*`: `WH_DIR`, `WH_HOST`, `WH_PORT`,
`WH_DB_URL`, `WH_SECRET_KEY`, `WR_DIR`, `WR_PORT`, `WR_HOST_TOKEN`, `WR_HUB_TOKEN_<NAME>` and the rest. A fresh `init`
writes `winter-hub.toml` or `winter-host.toml`, clients keep their sessions in `winter/fleet/sessions.json`, and they
send `X-Winter-Door`. The Compose deployment reads `WH_IMAGE`, `WH_SITE_ADDRESS`, `WH_HTTP_PORT` and `WH_HTTPS_PORT`,
and `packaging/docker/preflight.sh` checks them before `docker compose up`. Every `BZ_*` setting,
`BLIZZARD_STRICT_CONFIG`, `BLIZZARD_TRACE_DEBUG`, `BLIZZARD_TRACE_SEND_CAP_MS`, the four `BLIZZARD_*` Compose variables,
`blizzard-hub.toml`, `blizzard-host.toml`, `blizzard/sessions.json` and `X-Blizzard-Door` are deprecated and still work.
A setting given under both names must hold one value, and a root holding both files must hold them identical; otherwise
the process refuses, naming the two sources.
