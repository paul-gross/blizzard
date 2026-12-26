"""The strict YAML binding of the config codec — the only module under ``src/winter_fleet`` that imports PyYAML
(``bzh:config-codec``).

Strict is the YAML 1.2 core schema on PyYAML: booleans are ``true``/``false`` only, no timestamp, sexagesimal, or
``yes``/``no`` resolvers, a leading zero is decimal — such scalars stay strings. A duplicate key is refused."""

from __future__ import annotations

import re
from collections.abc import Hashable, Mapping
from typing import Any, cast

import yaml
from yaml.constructor import ConstructorError
from yaml.emitter import ScalarAnalysis
from yaml.nodes import MappingNode, ScalarNode

from winter_fleet.hub.documents.errors import ConfigDecodeError

_CORE_RESOLVERS: tuple[tuple[str, re.Pattern[str], list[str]], ...] = (
    ("tag:yaml.org,2002:null", re.compile(r"^(?:~|null|Null|NULL|)$"), ["~", "n", "N", ""]),
    ("tag:yaml.org,2002:merge", re.compile(r"^(?:<<)$"), ["<"]),
    ("tag:yaml.org,2002:bool", re.compile(r"^(?:true|false)$"), list("tf")),
    ("tag:yaml.org,2002:int", re.compile(r"^(?:[-+]?[0-9]+|0o[0-7]+|0x[0-9a-fA-F]+)$"), list("-+0123456789")),
    (
        "tag:yaml.org,2002:float",
        re.compile(
            r"^(?:[-+]?(?:\.[0-9]+|[0-9]+(?:\.[0-9]*)?)(?:[eE][-+]?[0-9]+)?|[-+]?\.(?:inf|Inf|INF)|\.(?:nan|NaN|NAN))$"
        ),
        list("-+0123456789."),
    ),
)


class _StrictLoader(yaml.SafeLoader):
    """``SafeLoader`` on the YAML 1.2 core schema, refusing a duplicate mapping key."""

    yaml_implicit_resolvers: dict[Any, Any] = {}  # noqa: RUF012 - replaces, never mutates, the parent's table

    def construct_mapping(self, node: MappingNode, deep: bool = False) -> dict[Hashable, Any]:
        seen: set[Hashable] = set()
        for key_node, _ in node.value:
            if key_node.tag == "tag:yaml.org,2002:merge":
                continue
            key = self.construct_object(key_node, deep=True)  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]  # PyYAML stub leaves construct_object untyped
            if isinstance(key, Hashable):
                if key in seen:
                    raise ConstructorError(None, None, f"duplicate key {key!r}", key_node.start_mark)
                seen.add(key)
        return super().construct_mapping(node, deep)

    def construct_core_int(self, node: ScalarNode) -> int:
        value = str(self.construct_scalar(node))
        if value.startswith(("0o", "0x")):
            return int(value[2:], 8 if value.startswith("0o") else 16)
        return int(value, 10)

    def construct_core_float(self, node: ScalarNode) -> float:
        value = str(self.construct_scalar(node)).lower()
        return float(value.replace(".inf", "inf").replace(".nan", "nan"))


class _StrictDumper(yaml.SafeDumper):
    """``SafeDumper`` that asks the same core-schema resolvers the loader reads with which scalars need quoting."""

    yaml_implicit_resolvers: dict[Any, Any] = {}  # noqa: RUF012 - replaces, never mutates, the parent's table

    def analyze_scalar(self, scalar: str) -> ScalarAnalysis:
        analysis = super().analyze_scalar(scalar)
        if isinstance(scalar, LiteralBlock):
            # YAML permits Markdown hard breaks and nonbreaking spaces. Exclude CR and
            # NEL from its printable alphabet: the loader normalizes both to LF.
            analysis.allow_block = (
                re.fullmatch(r"[\t\n\x20-\x7e\xa0-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]*", scalar) is not None
            )
        return analysis


for _cls in (_StrictLoader, _StrictDumper):
    for _tag, _regexp, _first in _CORE_RESOLVERS:
        _cls.add_implicit_resolver(_tag, _regexp, _first)  # pyright: ignore[reportUnknownMemberType]  # PyYAML stub leaves the resolver untyped
_StrictLoader.add_constructor("tag:yaml.org,2002:int", _StrictLoader.construct_core_int)
_StrictLoader.add_constructor("tag:yaml.org,2002:float", _StrictLoader.construct_core_float)


class LiteralBlock(str):
    """Text to emit as a literal block when YAML permits it."""


_StrictDumper.add_representer(LiteralBlock, lambda dumper, text: ScalarNode("tag:yaml.org,2002:str", text, style="|"))


class YamlCodec:
    media_types = ("application/yaml", "application/x-yaml", "text/yaml", "text/x-yaml")
    extensions = (".yaml", ".yml")

    def decode(self, data: bytes) -> dict[str, object]:
        try:
            loader = _StrictLoader(data)
            try:
                loaded = loader.get_single_data()
            finally:
                loader.dispose()  # pyright: ignore[reportUnknownMemberType]  # PyYAML stub leaves dispose untyped
        except yaml.MarkedYAMLError as exc:
            mark = exc.problem_mark
            problem = exc.problem or "invalid YAML"
            if mark is None:
                raise ConfigDecodeError(problem) from exc
            raise ConfigDecodeError(problem, line=mark.line + 1, column=mark.column + 1) from exc
        except yaml.YAMLError as exc:
            raise ConfigDecodeError(str(exc)) from exc
        except ValueError as exc:
            raise ConfigDecodeError(str(exc)) from exc
        if not isinstance(loaded, dict):
            raise ConfigDecodeError("document root must be a mapping")
        return cast("dict[str, object]", loaded)

    def encode(self, document: Mapping[str, object]) -> bytes:
        return yaml.dump(
            dict(document),
            Dumper=_StrictDumper,
            sort_keys=False,
            encoding="utf-8",
            allow_unicode=any(isinstance(value, LiteralBlock) for value in document.values()),
        )


YAML_CODEC = YamlCodec()
