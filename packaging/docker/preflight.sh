#!/bin/sh
# Run before every `docker compose up` of this deployment. Compose interpolates
# the image, site address and port variables before any container starts, each
# under its Winter name first and its deprecated Blizzard name second
# (compose.yaml), so the daemon never sees them and cannot refuse a pair that
# disagrees. This does: it resolves each pair from the shell environment and the
# env file the way Compose does, and exits non-zero naming the two variables and
# where each was set — never a value — when both resolve to different values.
#
#   packaging/docker/preflight.sh [--env-file PATH]
#
# The env file defaults to the `.env` beside compose.yaml, the one Compose reads
# for `-f packaging/docker/compose.yaml`; pass the same `--env-file` you pass
# Compose. A variable set in the shell overrides the file, and an empty value
# counts as unset, the way Compose's `${VAR:-default}` reads it.
set -eu

env_file="$(dirname "$0")/.env"
while [ "$#" -gt 0 ]; do
    case "$1" in
        --env-file)
            [ "$#" -ge 2 ] || { echo "preflight: --env-file needs a path" >&2; exit 2; }
            env_file="$2"
            shift 2
            ;;
        --env-file=*)
            env_file="${1#--env-file=}"
            shift
            ;;
        *)
            echo "preflight: unknown argument: $1" >&2
            exit 2
            ;;
    esac
done

# The value the env file assigns to $1 (its last assignment wins), and whether it
# assigns one at all: prints the value and returns 0, or returns 1.
file_value() {
    [ -f "$env_file" ] || return 1
    _found=1
    _value=""
    while IFS= read -r _line || [ -n "$_line" ]; do
        _line="${_line#"${_line%%[![:space:]]*}"}"
        _line="${_line#export }"
        case "$_line" in
            "$1"=* | "$1"[[:space:]]*=*) ;;
            *) continue ;;
        esac
        _raw="${_line#*=}"
        _raw="${_raw#"${_raw%%[![:space:]]*}"}"
        case "$_raw" in
            \"*) _raw="${_raw#\"}"; _raw="${_raw%%\"*}" ;;
            \'*) _raw="${_raw#\'}"; _raw="${_raw%%\'*}" ;;
            *)
                case "$_raw" in
                    \#*) _raw="" ;;
                    *[[:space:]]\#*) _raw="${_raw%%[[:space:]]#*}" ;;
                esac
                _raw="${_raw%"${_raw##*[![:space:]]}"}"
                ;;
        esac
        _found=0
        _value="$_raw"
    done <"$env_file"
    [ "$_found" -eq 0 ] || return 1
    printf '%s' "$_value"
}

# Resolve $1 as Compose does: sets `resolved` to its value (empty when unset)
# and `source` to where that value came from.
resolve() {
    eval "_shell_set=\${$1+x}"
    if [ -n "$_shell_set" ]; then
        eval "resolved=\${$1}"
        source="the shell environment"
    elif resolved="$(file_value "$1")"; then
        source="$env_file"
    else
        resolved=""
        source=""
    fi
}

status=0
for pair in \
    "WH_IMAGE BLIZZARD_HUB_IMAGE" \
    "WH_SITE_ADDRESS BLIZZARD_SITE_ADDRESS" \
    "WH_HTTP_PORT BLIZZARD_HTTP_PORT" \
    "WH_HTTPS_PORT BLIZZARD_HTTPS_PORT"; do
    new="${pair% *}"
    old="${pair#* }"
    resolve "$new"
    new_value="$resolved"
    new_source="$source"
    resolve "$old"
    if [ -n "$new_value" ] && [ -n "$resolved" ] && [ "$new_value" != "$resolved" ]; then
        if [ "$new_source" = "$source" ]; then
            where="both in $source"
        else
            where="$new in $new_source, $old in $source"
        fi
        echo "preflight: $new and $old are both set and disagree ($where); set only $new" >&2
        status=1
    fi
done

# compose.yaml mounts ./winter-hub.toml. A deployment directory still holding only
# the old ./blizzard-hub.toml would have Docker create an empty directory in its
# place, so name the move instead.
deploy_dir="$(dirname "$0")"
if [ ! -e "$deploy_dir/winter-hub.toml" ] && [ -f "$deploy_dir/blizzard-hub.toml" ]; then
    echo "preflight: compose.yaml mounts ./winter-hub.toml; rename ./blizzard-hub.toml to ./winter-hub.toml" >&2
    status=1
fi
exit "$status"
