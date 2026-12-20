"""The hub OpenAPI classifier (bzh:fleet-wire-additive), pure over two parsed documents.

The wire selection is the hub↔runner surface the skew window governs; ``is_any_operation`` selects the whole document,
which the HTTP API surface diffs. A finding is ``deprecated`` when the baseline marked the thing ``deprecated: true``. A
gained response enum value is additive where the baseline marks every response position reaching it open."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import replace
from typing import Any, Final, Literal, TypedDict, cast

from winter_fleet.tools.compat.violation import Violation

#: The declared surface (docs/versioning.md's hub↔runner skew row): fleet calls, plus federation.
_SURFACE_PREFIX = "/api/fleet"
_SURFACE_EXTRA_PATHS = ("/api/auth/jwks.json", "/api/auth/authorize")
#: Single operations a runner reaches on an operator path — `runner init` adding its runner, or its host.
_SURFACE_EXTRA_OPERATIONS = (("post", "/api/runners"), ("post", "/api/hosts"), ("get", "/api/me"))
_HTTP_METHODS = ("get", "post", "put", "patch", "delete")
#: The document mark an open response position carries; compat reads documents, never the code that writes them.
_OPEN_MARK: Final = "x-blizzard-open"

#: Optional OpenAPI fields the classifier reads; descriptions, examples and defaults are excluded.
Schema = TypedDict(
    "Schema",
    {
        "$ref": str,
        "type": str | list[str],
        "nullable": bool,
        "enum": list[Any],
        "properties": dict[str, "Schema"],
        "required": list[str],
        "items": "Schema",
        "additionalProperties": "Schema | bool",
        "anyOf": list["Schema"],
        "oneOf": list["Schema"],
        "allOf": list["Schema"],
        "deprecated": bool,
        "x-blizzard-open": bool,
    },
    total=False,
)
Parameter = TypedDict(
    "Parameter", {"in": str, "name": str, "schema": Schema, "required": bool, "deprecated": bool}, total=False
)


class MediaType(TypedDict, total=False):
    schema: Schema


class Body(TypedDict, total=False):
    content: dict[str, MediaType]


class Operation(TypedDict, total=False):
    requestBody: Body
    responses: dict[str, Body]
    parameters: list[Parameter]
    deprecated: bool


class Components(TypedDict, total=False):
    schemas: dict[str, Schema]


class Document(TypedDict, total=False):
    paths: dict[str, dict[str, Operation]]
    components: Components


#: A property's type shape: its type names, or for a union the shapes of its non-null members.
type Signature = tuple[Any, ...]

#: Whether the operation at (path, method) is on the surface being diffed.
type Selection = Callable[[str, str], bool]

# --- Surface + schema reachability -------------------------------------------------


def is_wire_operation(path: str, method: str) -> bool:
    return (
        path.startswith(_SURFACE_PREFIX) or path in _SURFACE_EXTRA_PATHS or (method, path) in _SURFACE_EXTRA_OPERATIONS
    )


def _surface_operations(doc: Document, select: Selection) -> list[tuple[str, str, Operation]]:
    operations: list[tuple[str, str, Operation]] = []
    for path, methods in doc.get("paths", {}).items():
        for method, op in methods.items():
            if method in _HTTP_METHODS and select(path, method):
                operations.append((path, method, op))
    return operations


def is_any_operation(path: str, method: str) -> bool:
    """The HTTP API selection: every operation in the document."""
    return True


def _violation(where: str, reason: str, base_node: Schema | Operation) -> Violation:
    """A wire finding whose ``deprecated`` is the mark the baseline carried on ``base_node``."""
    return Violation("wire", where, reason, base_node.get("deprecated") is True)


def _schema_components(doc: Document) -> dict[str, Schema]:
    return doc.get("components", {}).get("schemas", {})


def _ref_name(ref: str) -> str:
    return ref.rsplit("/", 1)[-1]


def _request_schema(op: Operation) -> Schema | None:
    body = op.get("requestBody")
    if not body:
        return None
    media = body.get("content", {}).get("application/json")
    return media.get("schema") if media else None


def _collect_reachable(
    doc: Document,
    node: Schema | None,
    role: str,
    roles: dict[str, set[str]],
    seen: set[tuple[str, str]],
    marks: dict[str, list[bool]],
) -> None:
    if node is None:
        return
    ref = node.get("$ref")
    if ref:
        name = _ref_name(ref)
        roles.setdefault(name, set()).add(role)
        if role == "response":
            marks.setdefault(name, []).append(node.get(_OPEN_MARK) is True)
        key = (name, role)
        if key in seen:
            return
        seen.add(key)
        _collect_reachable(doc, _schema_components(doc).get(name), role, roles, seen, marks)
        return
    for sub in node.get("properties", {}).values():
        _collect_reachable(doc, sub, role, roles, seen, marks)
    if "items" in node:
        _collect_reachable(doc, node["items"], role, roles, seen, marks)
    values = _nested_of(node, "additionalProperties")
    if values is not None:
        _collect_reachable(doc, values, role, roles, seen, marks)
    for key in ("anyOf", "oneOf", "allOf"):
        for sub in node.get(key, []):
            _collect_reachable(doc, sub, role, roles, seen, marks)


def reachable_schemas(doc: Mapping[str, object], select: Selection) -> dict[str, set[str]]:
    """Component schema name -> the surface roles ("request", "response") that reach it."""
    return _walk(cast(Document, doc), select)[0]


def _open_components(doc: Mapping[str, object], select: Selection) -> set[str]:
    """The components whose every response position — each ``$ref`` a response walk meets — carries the open mark."""
    return {name for name, marked in _walk(cast(Document, doc), select)[1].items() if all(marked)}


def _walk(
    doc: Document, select: Selection, skip: set[tuple[str, str, str]] | None = None
) -> tuple[dict[str, set[str]], dict[str, list[bool]]]:
    """Each reached component's roles, and the open mark of each response position that references it.

    ``seen`` is keyed by (schema, role): a schema reached by both roles must have its
    descendants walked once per role, not just whichever role's walk arrives first.
    """
    roles: dict[str, set[str]] = {}
    seen: set[tuple[str, str]] = set()
    marks: dict[str, list[bool]] = {}
    for path, method, op in _surface_operations(doc, select):
        _collect_reachable(doc, _request_schema(op), "request", roles, seen, marks)
        for param in op.get("parameters", []):
            _collect_reachable(doc, param.get("schema"), "request", roles, seen, marks)
        for code, response in op.get("responses", {}).items():
            for media, body in response.get("content", {}).items():
                if skip and (path, method, code) in skip and media == "application/json":
                    continue
                _collect_reachable(doc, body.get("schema"), "response", roles, seen, marks)
    return roles, marks


# --- Classification ------------------------------------------------------------------


def _type_signature(schema: Schema) -> Signature | None:
    if "$ref" in schema:
        return ("$ref", schema["$ref"])
    t = schema.get("type")
    if t is not None:
        if isinstance(t, list):
            return tuple(sorted(x for x in t if x != "null"))
        return (t,)
    # pydantic's `X | None` compiles to `anyOf: [...X, {type: null}]` with no top-level `type`
    # key — resolve the signature through the non-null member(s) to match a typed nullable's.
    members = schema.get("anyOf") or schema.get("oneOf")
    if not members:
        return None
    non_null = [m for m in members if m.get("type") != "null"]
    signatures = tuple(sorted(_type_signature(m) or ("unknown",) for m in non_null))
    return signatures[0] if len(signatures) == 1 else signatures


def _is_nullable(schema: Schema) -> bool:
    t = schema.get("type")
    if isinstance(t, list) and "null" in t:
        return True
    if schema.get("nullable") is True:
        return True
    return any(member.get("type") == "null" for member in (*schema.get("anyOf", []), *schema.get("oneOf", [])))


def _union_ref_names(schema: Schema) -> set[str] | None:
    members = schema.get("anyOf")
    if members is None:
        members = schema.get("oneOf")
    if members is None:
        return None
    return {_ref_name(m["$ref"]) for m in members if "$ref" in m}


def _inline_enum(schema: Schema) -> Schema | None:
    """The node carrying the inline ``enum`` of a property: itself, or its non-null ``anyOf``/``oneOf`` member."""
    if "enum" in schema:
        return schema
    for member in (*schema.get("anyOf", []), *schema.get("oneOf", [])):
        if member.get("type") != "null" and "enum" in member:
            return member
    return None


def _string_enum_target(base: Schema, head: Schema, head_schemas: dict[str, Schema]) -> Schema | None:
    """The string-enum component a ``string`` property is retyped onto, or None when the retype
    is anything else. An inline-enum base (a ``Literal``) qualifies too; its values are diffed."""
    if _type_signature(base) != ("string",):
        return None
    head_sig = _type_signature(head)
    if head_sig is None or head_sig[0] != "$ref":
        return None
    target = head_schemas.get(_ref_name(head_sig[1]), {})
    return target if target.get("type") == "string" and target.get("enum") else None


def _diff_enum_and_union(
    label: str,
    base: Schema,
    head: Schema,
    is_request: bool,
    is_response: bool,
    violations: list[Violation],
    *,
    is_open: bool = False,
) -> None:
    """``is_open``: the baseline's clients tolerate a gained value here, so a gain is additive."""
    b_enum, h_enum = base.get("enum"), head.get("enum")
    if b_enum is not None and h_enum is not None:
        gained = set(h_enum) - set(b_enum)
        lost = set(b_enum) - set(h_enum)
        if is_response and gained and not is_open:
            violations.append(_violation(label, f"response enum gained value(s) {sorted(gained)}", base))
        if is_request and lost:
            violations.append(_violation(label, f"request enum lost value(s) {sorted(lost)}", base))

    b_union, h_union = _union_ref_names(base), _union_ref_names(head)
    if b_union is not None and h_union is not None:
        gained_members = h_union - b_union
        if is_response and gained_members:
            violations.append(_violation(label, f"response union gained member(s) {sorted(gained_members)}", base))


def _nested_of(schema: Schema, key: Literal["items", "additionalProperties"]) -> Schema | None:
    nested = schema.get("items") if key == "items" else schema.get("additionalProperties")
    return nested if isinstance(nested, dict) else None


def nested_schema(schema: Schema, key: Literal["items", "additionalProperties"]) -> Schema | None:
    """The ``items`` or ``additionalProperties`` schema a property carries itself or on its
    non-null ``anyOf``/``oneOf`` member (``list[X] | None`` compiles to the latter)."""
    nested = _nested_of(schema, key)
    if nested is not None:
        return nested
    for member in (*schema.get("anyOf", []), *schema.get("oneOf", [])):
        if member.get("type") == "null":
            continue
        nested = _nested_of(member, key)
        if nested is not None:
            return nested
    return None


def _shape(node: Schema) -> str:
    """Canonicalize schema annotations and unordered union members for conservative comparison."""
    ignored = {"title", "description", "default", "examples", "example", "deprecated", _OPEN_MARK}
    value: dict[str, Any] = {k: v for k, v in node.items() if k not in ignored}
    if "properties" in node:
        value["properties"] = {k: json.loads(_shape(v)) for k, v in node["properties"].items()}
    for key in ("items", "additionalProperties"):
        nested = _nested_of(node, key)
        if nested is not None:
            value[key] = json.loads(_shape(nested))
    for key in ("anyOf", "oneOf", "allOf"):
        members = node.get(key)
        if members is not None:
            value[key] = [json.loads(s) for s in sorted(_shape(member) for member in members)]
    if "required" in node:
        value["required"] = sorted(node["required"])
    return json.dumps(value, sort_keys=True)


def _diff_inline_union(label: str, base: Schema, head: Schema, violations: list[Violation]) -> None:
    for key in ("anyOf", "oneOf"):
        old_members: list[Schema] | None = base.get(key)
        new_members: list[Schema] | None = head.get(key)
        if (
            (old_members is not None or new_members is not None)
            and any(
                "$ref" not in member and member.get("type") != "null"
                for member in (*(old_members or []), *(new_members or []))
            )
            and any(
                sum(member.get("type") != "null" for member in members) > 1
                for members in (old_members or [], new_members or [])
            )
            and (
                old_members is None
                or new_members is None
                or sorted(map(_shape, old_members)) != sorted(map(_shape, new_members))
            )
        ):
            violations.append(_violation(label, "inline response union changed", base))


def _diff_property(
    label: str,
    bp: Schema,
    hp: Schema,
    is_request: bool,
    is_response: bool,
    violations: list[Violation],
    head_schemas: dict[str, Schema] | None,
) -> None:
    """The property rules over one property, then over its array items and map values."""
    target = None if is_request else _string_enum_target(bp, hp, head_schemas or {})
    if target is not None:
        # A response-only narrowing: an older `str` parse accepts every value sent, but an older
        # closed-`Literal` parse only its own, so an inline-enum base still holds the enum-gain rule.
        if not _is_nullable(bp) and _is_nullable(hp):
            violations.append(_violation(label, "response property newly became nullable", bp))
        base_enum = _inline_enum(bp)
        if base_enum is not None:
            _diff_enum_and_union(
                label,
                {"enum": base_enum.get("enum", []), "deprecated": bp.get("deprecated") is True},
                target,
                is_request,
                is_response,
                violations,
                is_open=base_enum.get(_OPEN_MARK) is True,
            )
        return

    b_sig, h_sig = _type_signature(bp), _type_signature(hp)
    if b_sig is not None and h_sig is not None and b_sig != h_sig:
        if is_response:
            violations.append(_violation(label, "response property type changed", bp))
        if is_request:
            violations.append(_violation(label, "request property type narrowed", bp))

    # Response: newly nullable breaks an old runner's non-Optional parse; losing
    # nullability is safe — a `None`-tolerant runner still parses a never-null value.
    if is_response and not _is_nullable(bp) and _is_nullable(hp):
        violations.append(_violation(label, "response property newly became nullable", bp))
    # Request direction: a property that used to accept null and no longer does breaks a
    # runner still sending `None` for it.
    if is_request and _is_nullable(bp) and not _is_nullable(hp):
        violations.append(_violation(label, "request property dropped nullability", bp))

    _diff_enum_and_union(label, bp, hp, is_request, is_response, violations, is_open=bp.get(_OPEN_MARK) is True)

    if is_response:
        _diff_inline_union(label, bp, hp, violations)

    # A closed inline enum widened to a bare string gains values an older closed-`Literal` parse refuses.
    base_enum = _inline_enum(bp)
    if (
        is_response
        and base_enum is not None
        and base_enum.get(_OPEN_MARK) is not True
        and _inline_enum(hp) is None
        and h_sig == ("string",)
    ):
        violations.append(_violation(label, "response enum widened to a plain string", bp))

    nested_keys: tuple[tuple[Literal["items", "additionalProperties"], str], ...] = (
        ("items", "[]"),
        ("additionalProperties", "{}"),
    )
    for key, suffix in nested_keys:
        b_nested, h_nested = nested_schema(bp, key), nested_schema(hp, key)
        if b_nested is not None and h_nested is not None:
            _diff_property(label + suffix, b_nested, h_nested, is_request, is_response, violations, head_schemas)

    if "properties" in bp or "properties" in hp:
        _diff_schema(label, bp, hp, is_request, is_response, violations, head_schemas)


def _diff_schema(
    name: str,
    base: Schema,
    head: Schema,
    is_request: bool,
    is_response: bool,
    violations: list[Violation],
    head_schemas: dict[str, Schema] | None = None,
    is_open: bool = False,
) -> None:
    _diff_enum_and_union(name, base, head, is_request, is_response, violations, is_open=is_open)
    if is_response:
        _diff_inline_union(name, base, head, violations)

    base_props: dict[str, Schema] = base.get("properties", {})
    head_props: dict[str, Schema] = head.get("properties", {})
    base_required = set(base.get("required", []))
    head_required = set(head.get("required", []))
    forbid = base.get("additionalProperties") is False or head.get("additionalProperties") is False

    for prop in base_props:
        if prop in head_props:
            continue
        if is_response:
            violations.append(_violation(f"{name}.{prop}", "response property removed", base_props[prop]))
        elif is_request and forbid:
            violations.append(
                _violation(f"{name}.{prop}", "property removed from a forbid request schema", base_props[prop])
            )

    for prop in head_props:
        if prop not in base_props and is_response and forbid:
            violations.append(
                _violation(f"{name}.{prop}", "property added to a forbid schema a response reaches", base)
            )

    for prop in sorted(set(base_props) & set(head_props)):
        _diff_property(
            f"{name}.{prop}", base_props[prop], head_props[prop], is_request, is_response, violations, head_schemas
        )

    for prop in sorted(head_required - base_required):
        if is_request:
            violations.append(
                _violation(f"{name}.{prop}", "request property became required", base_props.get(prop, {}))
            )
    for prop in sorted(base_required - head_required):
        if is_response:
            violations.append(
                _violation(f"{name}.{prop}", "response property stopped being required", base_props.get(prop, {}))
            )


def _diff_paths_and_methods(base: Document, head: Document, violations: list[Violation], select: Selection) -> None:
    head_paths = head.get("paths", {})
    base_ops = _surface_operations(base, select)
    removed_paths: set[str] = set()
    for path, method, op in base_ops:
        if path not in head_paths:
            if path not in removed_paths:
                removed_paths.add(path)
                path_ops = [other for other_path, _method, other in base_ops if other_path == path]
                deprecated = all(other.get("deprecated") is True for other in path_ops)
                violations.append(Violation("wire", path, "surface path removed", deprecated))
        elif method not in head_paths[path]:
            violations.append(_violation(f"{method.upper()} {path}", "surface method removed", op))


def _parameter_schema(op: Operation) -> Schema:
    """An operation's parameters as one synthetic request object schema, one property per
    ``(in, name)`` — so the request rules apply to them unchanged."""
    properties: dict[str, Schema] = {}
    required: list[str] = []
    for param in op.get("parameters", []):
        key = f"{param.get('in')} {param.get('name')}"
        properties[key] = Schema(**param.get("schema", {}))
        if param.get("deprecated"):
            properties[key]["deprecated"] = True
        if param.get("required"):
            required.append(key)
    return {"properties": properties, "required": required}


def _diff_parameters(
    base: Document, head: Document, violations: list[Violation], head_schemas: dict[str, Schema], select: Selection
) -> None:
    head_ops = {(path, method): op for path, method, op in _surface_operations(head, select)}
    for path, method, base_op in _surface_operations(base, select):
        head_op = head_ops.get((path, method))
        if head_op is None:
            continue
        _diff_schema(
            f"{method.upper()} {path} parameter",
            _parameter_schema(base_op),
            _parameter_schema(head_op),
            is_request=True,
            is_response=False,
            violations=violations,
            head_schemas=head_schemas,
        )


def _is_refusal(code: str) -> bool:
    return len(code) == 3 and code[0] in "45" and (code[1:].isdigit() or code[1:] == "XX")


_MIGRATIONS = {
    ("post", "/api/fleet/chunks/{chunk_id}/release", "409"): (
        "ReleaseRefusal",
        "ReleaseProblem",
        "urn:blizzard:problem:release-refusal",
    ),
    ("get", "/api/fleet/identity", "401"): (
        "RunnerIdentityRefusal",
        "RunnerIdentityProblem",
        "urn:blizzard:problem:runner-identity",
    ),
    ("post", "/api/fleet/runners", "409"): (
        "RunnerVersionRefusal",
        "RunnerVersionProblem",
        "urn:blizzard:problem:runner-version",
    ),
    ("post", "/api/decisions/{decision_id}/resolutions", "409"): (
        "DecisionResolutionConflict",
        "DecisionResolutionConflict",
        "urn:blizzard:problem:decision-already-resolved",
    ),
    ("post", "/api/egress/backfill", "502"): (
        "EgressBackfillFailure",
        "EgressBackfillFailure",
        "urn:blizzard:problem:egress-backfill-failed",
    ),
    ("post", "/api/traces/replay", "502"): (
        "TraceReplayFailure",
        "TraceReplayFailure",
        "urn:blizzard:problem:trace-replay-failed",
    ),
    ("post", "/runners/{runner_id}/api/traces/replay", "502"): (
        "RunnerTraceReplayFailure",
        "RunnerTraceReplayFailure",
        "urn:blizzard:problem:trace-replay-failed",
    ),
}


def _migrations(base: Document, head: Document, select: Selection) -> dict[tuple[str, str, str], str]:
    accepted: dict[tuple[str, str, str], str] = {}
    for (method, path, code), (old_name, new_name, kind) in _MIGRATIONS.items():
        if not select(path, method):
            continue
        old = base.get("paths", {}).get(path, {}).get(method, {}).get("responses", {}).get(code, {})
        new = head.get("paths", {}).get(path, {}).get(method, {}).get("responses", {}).get(code, {})
        if "application/json" in new.get("content", {}):
            continue
        old_ref = old.get("content", {}).get("application/json", {}).get("schema", {}).get("$ref")
        new_schema = new.get("content", {}).get("application/problem+json", {}).get("schema", {})
        # The problem may sit beside the shared-dependency problems the operation also declares at this status.
        new_refs = [new_schema.get("$ref"), *(member.get("$ref") for member in new_schema.get("anyOf", []))]
        if old_ref != f"#/components/schemas/{old_name}" or f"#/components/schemas/{new_name}" not in new_refs:
            continue
        before = _schema_components(base).get(old_name, {})
        after = _schema_components(head).get(new_name, {})
        old_props, new_props = before.get("properties", {}), after.get("properties", {})
        kind_schema = cast(dict[str, Any], new_props.get("type", {}))
        if (
            before.get("type") != "object"
            or after.get("type") != "object"
            or before.get("additionalProperties", True) is not True
            or set(before) - {"type", "properties", "required", "additionalProperties", "title", "description"}
            or set(after) - {"type", "properties", "required", "additionalProperties", "title", "description"}
            or kind_schema.get("const") != kind
            or kind_schema.get("type") != "string"
            or not {"type", "title", "detail", "instance"} <= set(after.get("required", []))
            or any(new_props.get(field, {}).get("type") != "string" for field in ("title", "detail", "instance"))
            or not old_props
            or not set(before.get("required", [])) <= set(after.get("required", []))
            or not old_props.keys() <= new_props.keys()
            or any(_shape(prop) != _shape(new_props[name]) for name, prop in old_props.items())
        ):
            continue
        accepted[(path, method, code)] = old_name
    return accepted


def _diff_refusals(
    base: Document,
    head: Document,
    violations: list[Violation],
    select: Selection,
    migrations: dict[tuple[str, str, str], str],
) -> None:
    head_ops = {(path, method): op for path, method, op in _surface_operations(head, select)}
    for path, method, op in _surface_operations(base, select):
        other = head_ops.get((path, method))
        if other is None:
            continue
        for code, response in op.get("responses", {}).items():
            if not _is_refusal(code):
                continue
            label = f"{method.upper()} {path} {code}"
            newer = other.get("responses", {}).get(code)
            if newer is None:
                violations.append(_violation(label, "refusal status removed", op))
                continue
            content, new_content = response.get("content", {}), newer.get("content", {})
            for media, body in content.items():
                where = f"{label} {media}"
                new_body = new_content.get(media)
                if new_body is None:
                    if media == "application/json" and (path, method, code) in migrations:
                        continue
                    violations.append(_violation(where, "refusal media type removed", op))
                    continue
                old_schema, new_schema = body.get("schema"), new_body.get("schema")
                if old_schema is None:
                    continue
                if new_schema is None:
                    violations.append(_violation(where, "refusal schema removed", op))
                    continue
                old_variants, new_variants = _union_ref_names(old_schema), _union_ref_names(new_schema)
                if old_variants is not None and new_variants is not None:
                    lost = old_variants - new_variants
                    if lost:
                        violations.append(_violation(where, f"refusal union lost member(s) {sorted(lost)}", op))
                _diff_property(where, old_schema, new_schema, False, True, violations, _schema_components(head))
                # Components can be shared by many operations.  In addition to the global component finding,
                # report each refusal position reaching a changed component so the affected contract is actionable.
                old_roles: dict[str, set[str]] = {}
                new_roles: dict[str, set[str]] = {}
                _collect_reachable(base, old_schema, "response", old_roles, set(), {})
                _collect_reachable(head, new_schema, "response", new_roles, set(), {})
                old_components, new_components = _schema_components(base), _schema_components(head)
                for name in sorted(old_roles.keys() & new_roles.keys() & old_components.keys() & new_components.keys()):
                    positional: list[Violation] = []
                    _diff_schema(
                        f"{where} {name}",
                        old_components[name],
                        new_components[name],
                        False,
                        True,
                        positional,
                        new_components,
                    )
                    violations.extend(
                        replace(finding, component_where=finding.where[len(where) + 1 :])
                        for finding in positional
                        if finding.reason in {"response property removed", "response property type changed"}
                    )


def classify_spec_diff(
    base: Mapping[str, object],
    head: Mapping[str, object],
    select: Selection = is_wire_operation,
    surface: str = "wire",
) -> list[Violation]:
    """Every breaking change (bzh:fleet-wire-additive's declared classes) from ``base`` to
    ``head`` on the operations ``select`` keeps, reported under ``surface``. An empty list
    means the change is additive. ``deprecated`` is whether the baseline marked the removed
    or changed thing deprecated; whether a response enum is open is read from ``base`` alone."""
    base_doc, head_doc = cast(Document, base), cast(Document, head)  # the parse boundary: open JSON in, shapes out
    violations: list[Violation] = []
    _diff_paths_and_methods(base_doc, head_doc, violations, select)

    base_roles = reachable_schemas(base_doc, select)
    head_roles = reachable_schemas(head_doc, select)
    base_open = _open_components(base_doc, select)
    base_schemas = _schema_components(base_doc)
    head_schemas = _schema_components(head_doc)
    _diff_parameters(base_doc, head_doc, violations, head_schemas, select)
    migrations = _migrations(base_doc, head_doc, select)
    other_roles, _ = _walk(base_doc, select, set(migrations))
    _diff_refusals(base_doc, head_doc, violations, select, migrations)

    for name in sorted(base_roles):
        if name in migrations.values() and name not in other_roles:
            continue
        if name not in head_schemas:
            violations.append(_violation(name, "component schema deleted", base_schemas.get(name, {})))
            continue
        if name not in head_roles:
            violations.append(_violation(name, "no longer reachable from the surface", base_schemas.get(name, {})))
            continue
        role = base_roles[name] | head_roles[name]
        _diff_schema(
            name,
            base_schemas.get(name, {}),
            head_schemas[name],
            is_request="request" in role,
            is_response="response" in role,
            violations=violations,
            head_schemas=head_schemas,
            is_open=name in base_open,
        )
    return [replace(v, surface=surface) for v in violations]
