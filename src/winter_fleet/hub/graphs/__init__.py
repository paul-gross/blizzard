"""Packaged workflow graphs, and the loader that reads them.

Packaged data is one directory per graph — its own ``graph.yaml`` plus its own ``prompts/``, never shared, since two
can name the same prompt filename with different content. This module is the *loader*: the edge that decodes a
definition file through the config codec and inlines prompt, artifact and icon *file* references, outside the domain
(``bzh:domain-core``)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from winter_fleet.foundation.roles import collaborator, domain_model
from winter_fleet.foundation.untyped import as_list, as_table
from winter_fleet.hub.documents import accepted_extensions, codec_for_path
from winter_fleet.hub.documents.codec import IConfigCodec
from winter_fleet.hub.domain.graph.model import GraphDoc
from winter_fleet.hub.icon_files import icon_document

# The prompt-carrying fields whose file references are inlined at load.
_PROMPT_KEYS = ("prompt", "prompt_addendum")

# The top-level key `Inliner`'s tree walk never descends into — `artifacts:` is inlined by
# its own pass below instead, popped before the walk runs.
_TOP_LEVEL_ARTIFACTS_KEY = "artifacts"


class GraphArtifactFileMissing(ValueError):
    """A graph's ``artifacts:`` entry names a file that does not resolve — naming the
    entry and the path it failed to resolve to."""

    def __init__(self, name: str, path: Path) -> None:
        super().__init__(f"artifact `{name}`: no file at `{path}`")
        self.name = name
        self.path = path


@collaborator
@dataclass(frozen=True)
class ArtifactInliner:
    """The graph-scoped ``artifacts:`` pass: every entry is always a file reference (no
    ``is_ref`` heuristic; a typo becomes a load-time error, never a literal-content
    artifact). Runs separately from — and before mint-time validation ever sees — the
    prompt tree walk, over one directory."""

    base: Path

    def inline(self, raw: object) -> object:
        """Resolve every entry's file reference to its text; a shape that is not a mapping
        is left untouched — that malformation is ``GraphDoc.of``'s to report, not the
        loader's (``bzh:domain-core``)."""
        table = as_table(raw)
        if table is None:
            return raw
        inlined: dict[str, object] = {}
        for name, value in table.items():
            if not isinstance(value, str):
                inlined[name] = value
                continue
            path = self.base / value
            try:
                inlined[name] = path.read_text()
            except OSError as exc:
                raise GraphArtifactFileMissing(str(name), path) from exc
        return inlined


class GraphIconFileRefused(ValueError):
    """An ``icon:`` names a file that is not a ``.png`` or ``.webp``, or that does not resolve."""


@collaborator
@dataclass(frozen=True)
class IconInliner:
    """The ``icon:`` pass: a string on a graph, node or end is always a file reference, replaced by the
    file's media type and base64 bytes. Any other value is left for the hub to judge."""

    base: Path

    def inline(self, raw: dict[str, object]) -> None:
        self._inline(raw, "graph")
        for name, node in (as_table(raw.get("nodes")) or {}).items():
            if (table := as_table(node)) is not None:
                self._inline(table, f"node `{name}`")
        ends = as_table(raw.get("ends")) or {}
        for name in ("done", "stopped"):
            if (table := as_table(ends.get(name))) is not None:
                self._inline(table, f"end `{name}`")

    def _inline(self, table: dict[str, object], owner: str) -> None:
        reference = table.get("icon")
        if not isinstance(reference, str):
            return
        path = self.base / reference
        try:
            document = icon_document(path)
        except OSError as exc:
            raise GraphIconFileRefused(f"{owner}: icon: no file at `{path}`") from exc
        if document is None:
            raise GraphIconFileRefused(f"{owner}: icon `{path}`: an icon is a .png or .webp file")
        table["icon"] = document


@collaborator
@dataclass(frozen=True)
class Inliner:
    """Prompt file references resolved against one directory and substituted in place."""

    base: Path
    shell_names: frozenset[str] = frozenset()

    def inline(self, node: object, *, skip_prompt: bool = False) -> None:
        if (table := as_table(node)) is not None:
            shell = table.get("mode") == "shell"
            for key, value in table.items():
                if key == "prompt" and (shell or skip_prompt):
                    continue
                if key == "prompt_addendum" and str(table.get("to")) in self.shell_names:
                    continue
                if key in _PROMPT_KEYS and isinstance(value, str) and self.is_ref(value):
                    table[key] = (self.base / value).read_text()
                else:
                    self.inline(value, skip_prompt=shell and key == "judgement")
        elif (items := as_list(node)) is not None:
            for item in items:
                self.inline(item)

    @staticmethod
    def is_ref(value: str) -> bool:
        """A prompt value is a file reference (path), not already-inlined prose."""
        return "\n" not in value and (value.startswith("./") or value.startswith("../") or value.endswith(".md"))


@collaborator
@dataclass(frozen=True)
class GraphFile:
    """One graph definition file on disk. Every read below re-reads it; nothing is cached."""

    path: Path

    @property
    def text(self) -> str:
        """The raw definition text (the ``POST /graphs`` body, un-inlined)."""
        return self.path.read_text()

    @property
    def body(self) -> dict[str, object]:  # ast-grep-ignore: bzh:property-delegates
        """The definition mapping, every prompt, ``artifacts:`` and ``icon:`` file reference replaced by what its file
        holds, resolved relative to :attr:`path`. A missing prompt file raises :class:`FileNotFoundError`, a missing
        artifact :class:`GraphArtifactFileMissing`, and an unusable icon file :class:`GraphIconFileRefused`."""
        codec = codec_for_path(self.path)
        if codec is None:
            raise ValueError(f"{self.path}: unsupported extension; expected one of {', '.join(accepted_extensions())}")
        raw = codec.decode(self.path.read_bytes())
        # Popped before the prompt walk runs, so it never descends into `artifacts:`.
        artifacts = raw.pop(_TOP_LEVEL_ARTIFACTS_KEY, None)
        nodes = as_table(raw.get("nodes")) or {}
        shell_names = frozenset(name for name, node in nodes.items() if (as_table(node) or {}).get("mode") == "shell")
        Inliner(self.path.parent, shell_names).inline(raw)
        IconInliner(self.path.parent).inline(raw)
        if artifacts is not None:
            raw[_TOP_LEVEL_ARTIFACTS_KEY] = ArtifactInliner(self.path.parent).inline(artifacts)
        return raw

    @property
    def doc(self) -> GraphDoc:
        return GraphDoc.of(self.body)

    def inlined_yaml(self, yaml: IConfigCodec) -> str:
        """:attr:`body` re-serialized through the ``yaml`` binding, every file reference already inlined."""
        return yaml.encode(self.body).decode("utf-8")


@collaborator
@dataclass(frozen=True)
class PackagedGraphs:
    """The graph set shipped in this package — one directory per graph."""

    root: Path

    def named(self, name: str) -> GraphFile:
        return GraphFile(self.root / name / "graph.yaml")

    @property
    def default(self) -> GraphFile:
        return self.named("default")

    @property
    def paths(self) -> list[Path]:
        """Every packaged graph's ``graph.yaml``, sorted by directory name so a report over
        them reads the same way twice. A directory carrying no ``graph.yaml`` is skipped."""
        return sorted(self.root.glob("*/graph.yaml"), key=lambda path: path.parent.name)

    @property
    def files(self) -> list[GraphFile]:
        return [GraphFile(path) for path in self.paths]


PACKAGED = PackagedGraphs(Path(__file__).resolve().parent)


@domain_model
@dataclass(frozen=True)
class NamedDefinition:
    """A graph definition under one name: its document and its inlined YAML, both naming it."""

    doc: GraphDoc
    yaml: str


class PackagedDefaultGraph:
    """The packaged triage graph as an ingest mints against it, under whatever name the tenant's ``default_graph``
    setting gives it. The definition is read and inlined once per process; each name's document and YAML once per
    name."""

    def __init__(self, body: dict[str, object], codec: IConfigCodec) -> None:
        self._body = body
        self._codec = codec
        self._named: dict[str, NamedDefinition] = {}

    def named(self, name: str) -> NamedDefinition:
        """The packaged triage graph's definition with ``name`` in place of its own."""
        held = self._named.get(name)
        if held is None:
            held = renamed(self._body, name, self._codec)
            self._named[name] = held
        return held


def renamed(body: dict[str, object], name: str, codec: IConfigCodec) -> NamedDefinition:
    """``body`` — an inlined definition mapping — under ``name``, parsed and re-serialized through ``codec``."""
    named = {**body, "name": name}
    return NamedDefinition(doc=GraphDoc.of(named), yaml=codec.encode(named).decode("utf-8"))


def packaged_default_graph(graphs: PackagedGraphs, codec: IConfigCodec) -> PackagedDefaultGraph:
    """``graphs``' triage graph, read and inlined once."""
    return PackagedDefaultGraph(graphs.default.body, codec)
