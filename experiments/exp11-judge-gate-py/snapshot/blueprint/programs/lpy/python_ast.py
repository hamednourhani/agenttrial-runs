"""Static-analysis ``python_ast`` Metrics collector using stdlib ``ast`` and ``radon``."""

from __future__ import annotations

import ast
from collections import Counter
from pathlib import Path
from typing import Any

from radon.complexity import cc_visit
from radon.metrics import mi_visit

from lpy.types import MetricsResult

PYTHON_AST_CONFIG_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "additionalProperties": False,
    "required": ["type"],
    "properties": {
        "type": {"const": "python_ast"},
        "package_root": {"type": ["string", "null"]},
        "thresholds": {"type": "object"},
    },
}

_EXCLUDED_DIR_NAMES = frozenset({".git", "__pycache__", ".pytest_cache"})
_DUP_WINDOW_LINES = 6


def _module_name_for_path(root: Path, py_file: Path) -> str:
    rel = py_file.relative_to(root)
    parts = list(rel.parts)
    if parts[-1] == "__init__.py":
        parts = parts[:-1]
    else:
        parts[-1] = parts[-1].removesuffix(".py")
    return ".".join(parts)


def _extract_internal_imports(
    module_name: str,
    is_package_init: bool,
    tree: ast.AST,
    known_modules: set[str],
) -> set[str]:
    imports: set[str] = set()
    package_parts = module_name.split(".") if is_package_init else module_name.split(".")[:-1]

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                name = alias.name
                if name in known_modules:
                    imports.add(name)
                else:
                    # Match longest known parent package/module prefix.
                    parts = name.split(".")
                    for idx in range(len(parts) - 1, 0, -1):
                        prefix = ".".join(parts[:idx])
                        if prefix in known_modules:
                            imports.add(prefix)
                            break
        elif isinstance(node, ast.ImportFrom):
            base = ""
            if node.level > 0:
                trim = node.level - 1
                anchor = package_parts[: len(package_parts) - trim] if trim else package_parts
                base = ".".join(p for p in anchor if p)
                if node.module:
                    base = f"{base}.{node.module}" if base else node.module
            elif node.module:
                base = node.module

            if base and base in known_modules:
                imports.add(base)
            for alias in node.names:
                if alias.name == "*":
                    continue
                candidate = f"{base}.{alias.name}" if base else alias.name
                if candidate in known_modules:
                    imports.add(candidate)

    imports.discard(module_name)
    return imports


def _count_circular_imports(graph: dict[str, set[str]]) -> int:
    """Count strongly connected components of size >= 2 (Tarjan's algorithm)."""
    index_counter = 0
    indices: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    on_stack: set[str] = set()
    stack: list[str] = []
    cycles = 0

    def _strongconnect(node: str) -> None:
        nonlocal index_counter, cycles
        indices[node] = index_counter
        lowlink[node] = index_counter
        index_counter += 1
        stack.append(node)
        on_stack.add(node)

        for dep in sorted(graph.get(node, ())):
            if dep not in indices:
                _strongconnect(dep)
                lowlink[node] = min(lowlink[node], lowlink[dep])
            elif dep in on_stack:
                lowlink[node] = min(lowlink[node], indices[dep])

        if lowlink[node] == indices[node]:
            component: list[str] = []
            while True:
                w = stack.pop()
                on_stack.remove(w)
                component.append(w)
                if w == node:
                    break
            if len(component) >= 2:
                cycles += 1

    for node in sorted(graph.keys()):
        if node not in indices:
            _strongconnect(node)
    return cycles


def _normalize_lines_for_dup(source: str) -> list[str]:
    normalized: list[str] = []
    for raw_line in source.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        collapsed = " ".join(stripped.split())
        normalized.append(collapsed)
    return normalized


def _compute_duplication_ratio(sources: list[str]) -> float:
    all_windows: list[tuple[str, ...]] = []
    for source in sources:
        lines = _normalize_lines_for_dup(source)
        if len(lines) < _DUP_WINDOW_LINES:
            continue
        for idx in range(len(lines) - _DUP_WINDOW_LINES + 1):
            all_windows.append(tuple(lines[idx : idx + _DUP_WINDOW_LINES]))
    if not all_windows:
        return 0.0
    counts = Counter(all_windows)
    duplicated = sum(1 for window in all_windows if counts[window] > 1)
    return round(duplicated / len(all_windows), 6)


def _node_span(node: ast.FunctionDef | ast.AsyncFunctionDef) -> int:
    end = node.end_lineno if node.end_lineno is not None else node.lineno
    return max(1, end - node.lineno + 1)


class PythonAstMetrics:
    """Collect Python AST size, ``radon`` CC/MI, coupling, and 6-line duplication metrics."""

    def __init__(self, config: dict[str, Any] | None = None) -> None:
        self._defaults = dict(config) if config is not None else {}

    def collect(
        self,
        workspace_path: Path,
        base_commit: str | None,
        config: Any,
    ) -> MetricsResult:
        """Analyze Python files in ``workspace_path`` (never raises)."""
        _ = base_commit
        merged = {**self._defaults, **(dict(config) if isinstance(config, dict) else {})}
        package_root_raw = merged.get("package_root")
        thresholds = merged.get("thresholds")

        if not workspace_path.is_dir():
            return MetricsResult(
                collector="python_ast",
                available=False,
                error=f"workspace directory not found: {workspace_path.name}",
            )

        ws_resolved = workspace_path.resolve()
        if isinstance(package_root_raw, str) and package_root_raw:
            rel_candidate = Path(package_root_raw)
            if rel_candidate.is_absolute():
                return MetricsResult(
                    collector="python_ast",
                    available=False,
                    error=f"absolute package_root not allowed: {package_root_raw!r}",
                )
            scan_root = (ws_resolved / rel_candidate).resolve()
            if not scan_root.is_relative_to(ws_resolved):
                return MetricsResult(
                    collector="python_ast",
                    available=False,
                    error=f"package_root escapes workspace: {package_root_raw!r}",
                )
        else:
            scan_root = ws_resolved

        if not scan_root.is_dir():
            return MetricsResult(
                collector="python_ast",
                available=False,
                error="scan directory not found",
            )

        py_files = [
            p
            for p in sorted(scan_root.rglob("*.py"))
            if p.is_file()
            and not any(part in _EXCLUDED_DIR_NAMES for part in p.relative_to(scan_root).parts)
        ]

        if not py_files:
            return MetricsResult(
                collector="python_ast",
                available=False,
                error="no Python files found",
            )

        parsed: list[tuple[Path, str, str, ast.AST]] = []
        module_locs: list[int] = []
        function_locs: list[int] = []
        cc_values: list[int] = []
        mi_values: list[float] = []
        sources: list[str] = []

        for py_file in py_files:
            rel_display = py_file.relative_to(ws_resolved).as_posix()
            try:
                source = py_file.read_text(encoding="utf-8")
                tree = ast.parse(source, filename=rel_display)
            except (OSError, UnicodeDecodeError, SyntaxError) as exc:
                return MetricsResult(
                    collector="python_ast",
                    available=False,
                    error=f"failed to parse {rel_display}: {exc}",
                )
            mod_name = _module_name_for_path(ws_resolved, py_file)
            parsed.append((py_file, mod_name, source, tree))
            sources.append(source)
            module_locs.append(len(source.splitlines()))

            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    function_locs.append(_node_span(node))

            for block in cc_visit(source):
                cc_values.append(int(block.complexity))
            mi_values.append(float(mi_visit(source, multi=True)))

        known_modules = {mod_name for _p, mod_name, _s, _t in parsed if mod_name}
        fan_out_graph: dict[str, set[str]] = {name: set() for name in known_modules}
        fan_in_counts: dict[str, int] = dict.fromkeys(known_modules, 0)

        for py_file, mod_name, _source, tree in parsed:
            if not mod_name:
                continue
            deps = _extract_internal_imports(
                mod_name,
                py_file.name == "__init__.py",
                tree,
                known_modules,
            )
            fan_out_graph[mod_name] = deps
            for dep in deps:
                fan_in_counts[dep] = fan_in_counts.get(dep, 0) + 1

        fan_outs = [len(deps) for deps in fan_out_graph.values()]
        fan_ins = list(fan_in_counts.values())
        circular_imports = _count_circular_imports(fan_out_graph)

        module_count = len(parsed)
        total_loc = sum(module_locs)
        func_count = len(function_locs)
        values: dict[str, Any] = {
            "module_count": module_count,
            "total_loc": total_loc,
            "avg_module_loc": round(total_loc / module_count, 2),
            "max_module_loc": max(module_locs),
            "function_count": func_count,
            "avg_function_loc": round(sum(function_locs) / func_count, 2) if func_count else 0.0,
            "max_function_loc": max(function_locs) if func_count else 0,
            "max_cc": max(cc_values) if cc_values else 0,
            "avg_cc": round(sum(cc_values) / len(cc_values), 2) if cc_values else 0.0,
            "functions_over_cc_10": sum(1 for v in cc_values if v > 10),
            "mi_avg": round(sum(mi_values) / len(mi_values), 2),
            "mi_min": round(min(mi_values), 2),
            "max_fan_in": max(fan_ins) if fan_ins else 0,
            "avg_fan_in": round(sum(fan_ins) / len(fan_ins), 2) if fan_ins else 0.0,
            "max_fan_out": max(fan_outs) if fan_outs else 0,
            "avg_fan_out": round(sum(fan_outs) / len(fan_outs), 2) if fan_outs else 0.0,
            "circular_imports": circular_imports,
            "duplication_ratio": _compute_duplication_ratio(sources),
        }
        if isinstance(thresholds, dict):
            values["thresholds"] = dict(thresholds)

        return MetricsResult(
            collector="python_ast",
            available=True,
            values=values,
            error=None,
        )
