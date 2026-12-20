"""Build a daemon's config contract document from its registry.

The document lists every key the daemon reads from its toml file — path, type, whether it is required, its default,
whether it is deprecated and what replaces it, its lifetime, and the variable that supplies it — and every durable path
under its runtime root, each sorted by path so a drift check over the committed output is stable. A path lists its
writer verbs and enforced octal mode; ``env`` renders the token env file, or ``None`` when the daemon declares none."""

from __future__ import annotations

from typing import Any

from winter_fleet.foundation.config_keys import ConfigRegistry, EnvFile


def document_from_registry(registry: ConfigRegistry) -> dict[str, Any]:
    return {
        "daemon": registry.name,
        "keys": [
            {
                "path": key.path,
                "type": key.type,
                "required": key.required,
                "default": key.default,
                "deprecated": key.deprecated,
                "replaced_by": key.replaced_by,
                "lifetime": None if key.lifetime is None else key.lifetime.value,
                "env": key.env,
            }
            for key in sorted(registry.keys, key=lambda key: key.path)
        ],
        "paths": [
            {
                "path": entry.path,
                "holds": entry.holds,
                "written_by": sorted(entry.written_by),
                "mode": _octal(entry.mode),
            }
            for entry in sorted(registry.paths, key=lambda e: e.path)
        ],
        "env": _env(registry.env),
    }


def _octal(mode: int | None) -> str | None:
    return None if mode is None else f"{mode:04o}"


def _env(env: EnvFile | None) -> dict[str, Any] | None:
    if env is None:
        return None
    return {
        "file": env.file,
        "mode": _octal(env.mode),
        "atomic": env.atomic,
        "variables": [
            {
                "name": variable.name,
                "holds": variable.holds,
                "deprecated": variable.deprecated,
                "replaced_by": variable.replaced_by,
                "name_rule": None
                if variable.name_rule is None
                else {
                    "prefix": variable.name_rule.prefix,
                    "upper_case": variable.name_rule.upper_case,
                    "replace_pattern": variable.name_rule.replace_pattern,
                    "replacement": variable.name_rule.replacement,
                },
            }
            for variable in sorted(env.variables, key=lambda v: v.name)
        ],
    }
