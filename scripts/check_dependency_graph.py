"""Fail the build if a workspace package imports a layer above itself.

The gateway is a runtime interceptor, so the tempting shortcut is for it to
import ``veristack.mcp`` directly. That would create ``unified <-> gateway`` and
make the proxy impossible to reason about (or to deploy on its own). This script
pins the intended direction instead:

    L0  core-data / core-analysis / core-certify / enterprise-hooks
    L1  veristack-gateway        (may import L0 only)
    L2  veristack-console        (may import L1 + L0)
    L3  unified (``veristack``)  (may import L0-L2)

Downward imports are always allowed, same-layer imports are allowed, upward
imports are a hard error. Run ``uv run python scripts/check_dependency_graph.py``;
``make depgraph`` is wired into ``make check``.
"""

from __future__ import annotations

import ast
import sys
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
PACKAGES_ROOT = REPO_ROOT / "packages"

#: module top-level name -> (layer, owning distribution)
_MODULE_LAYERS: dict[str, tuple[int, str]] = {
    "datasentry": (0, "veristack-core-data"),
    "datasentry_core": (0, "veristack-core-data"),
    "veristack_data": (0, "veristack-core-data"),
    "veristack_analysis": (0, "veristack-analysis"),
    "veristack_certify": (0, "veristack-certify"),
    "veristack_enterprise": (0, "veristack-enterprise"),
    "veristack_gateway": (1, "veristack-gateway"),
    "veristack_console": (2, "veristack-console"),
    "veristack": (3, "veristack-unified"),
}


@dataclass(frozen=True)
class ImportEdge:
    importer_dist: str
    importer_layer: int
    module: str
    target_layer: int
    target_dist: str
    path: Path
    line: int

    def describe(self) -> str:
        return (
            f"{self.importer_dist} (L{self.importer_layer}) imports {self.target_dist} "
            f"(L{self.target_layer}) at {self.path.relative_to(REPO_ROOT)}:{self.line}"
        )


def _distribution_of(path: Path) -> str:
    relative = path.relative_to(PACKAGES_ROOT).parts[0]
    return relative


def _imported_top_level(node: ast.AST) -> list[str]:
    if isinstance(node, ast.Import):
        return [alias.name.split(".")[0] for alias in node.names]
    if isinstance(node, ast.ImportFrom):
        if node.level:  # relative import stays inside its own package
            return []
        return [(node.module or "").split(".")[0]]
    return []


def collect_edges() -> list[ImportEdge]:
    edges: list[ImportEdge] = []
    for path in sorted(PACKAGES_ROOT.glob("*/src/**/*.py")):
        if "__pycache__" in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        dist = _distribution_of(path)
        importer_module = next(
            (name for name in _MODULE_LAYERS if name in path.parts), None
        )
        if importer_module is None:
            continue
        importer_layer = _MODULE_LAYERS[importer_module][0]
        for node in ast.walk(tree):
            for module in _imported_top_level(node):
                target = _MODULE_LAYERS.get(module)
                if target is None:
                    continue
                edges.append(
                    ImportEdge(
                        importer_dist=dist,
                        importer_layer=importer_layer,
                        module=module,
                        target_layer=target[0],
                        target_dist=target[1],
                        path=path,
                        line=getattr(node, "lineno", 0),
                    )
                )
    return edges


def violations(edges: list[ImportEdge]) -> list[ImportEdge]:
    """Upward edges are violations; same-layer is fine only across L0 packages."""
    return [
        edge
        for edge in edges
        if edge.target_layer > edge.importer_layer
        or (edge.target_layer == edge.importer_layer and edge.importer_layer > 0)
    ]


def adjacency(edges: list[ImportEdge]) -> dict[str, set[str]]:
    graph: dict[str, set[str]] = {}
    for edge in edges:
        graph.setdefault(edge.importer_dist, set()).add(edge.target_dist)
    return graph


def find_cycles(graph: dict[str, set[str]]) -> list[list[str]]:
    """Return one concrete cycle per strongly connected component, if any."""
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    counter = 0
    cycles: list[list[str]] = []

    def strongconnect(node: str) -> None:
        nonlocal counter
        index[node] = low[node] = counter
        counter += 1
        stack.append(node)
        on_stack.add(node)
        for neighbour in sorted(graph.get(node, ())):
            if neighbour not in index:
                strongconnect(neighbour)
                low[node] = min(low[node], low[neighbour])
            elif neighbour in on_stack:
                low[node] = min(low[node], index[neighbour])
        if low[node] == index[node]:
            component: list[str] = []
            while True:
                member = stack.pop()
                on_stack.discard(member)
                component.append(member)
                if member == node:
                    break
            if len(component) > 1:
                cycles.append(sorted(component))

    for node in sorted(graph):
        if node not in index:
            strongconnect(node)
    return cycles


def main() -> int:
    edges = collect_edges()
    graph = adjacency(edges)
    cycles = find_cycles(graph)
    bad = violations(edges)
    for edge in bad:
        print(f"UPWARD IMPORT: {edge.describe()}", file=sys.stderr)
    for cycle in cycles:
        print(f"CYCLE: {' -> '.join(cycle)}", file=sys.stderr)
    print(
        f"dependency graph: {len({edge.importer_dist for edge in edges})} packages, "
        f"{len(edges)} internal imports, {len(bad)} upward, {len(cycles)} cycles"
    )
    return 1 if bad or cycles else 0


if __name__ == "__main__":
    raise SystemExit(main())
