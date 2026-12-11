"""Dependency graph at a revision: language-aware import resolution and typed edges.

Edges are derived from stored parse output (imports and syntactic references) and the
revision's snapshot. Anything that cannot be resolved syntactically (dynamic calls,
external packages, unknown names) becomes an explicit *unresolved* target with a
reason, never a guessed edge.
"""

from __future__ import annotations

import builtins
import posixpath
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field

from archaeon.indexing.modules import python_module
from archaeon.services.common import (
    NotFound,
    blob_permalink,
    commit_row,
    get_repo,
    resolve_revision,
    symbols_at,
)

PY_BUILTINS = frozenset(dir(builtins)) | {"super", "self", "cls"}
TS_GLOBALS = frozenset(
    [
        "console",
        "Object",
        "Array",
        "String",
        "Number",
        "Boolean",
        "Promise",
        "Math",
        "JSON",
        "Date",
        "Error",
        "Map",
        "Set",
        "WeakMap",
        "WeakSet",
        "Symbol",
        "parseInt",
        "parseFloat",
        "setTimeout",
        "clearTimeout",
        "setInterval",
        "clearInterval",
        "require",
        "fetch",
        "window",
        "document",
        "globalThis",
        "RegExp",
        "BigInt",
        "Reflect",
        "Proxy",
        "encodeURIComponent",
        "decodeURIComponent",
        "structuredClone",
        "module",
        "exports",
        "process",
        "Buffer",
        "__dirname",
        "__filename",
        "URL",
        "URLSearchParams",
        "FormData",
        "Headers",
        "Request",
        "Response",
        "AbortController",
        "Blob",
        "File",
        "FileReader",
        "TextEncoder",
        "TextDecoder",
        "Intl",
        "localStorage",
        "sessionStorage",
        "navigator",
        "location",
        "history",
        "alert",
        "confirm",
        "prompt",
        "requestAnimationFrame",
        "cancelAnimationFrame",
        "queueMicrotask",
        "atob",
        "btoa",
        "isNaN",
        "isFinite",
    ]
)
# Tried in order when an import omits the extension: ./a -> ./a.ts, ./a.js, ...
_MODULE_EXTENSIONS = (".ts", ".tsx", ".d.ts", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")
_INDEX_EXTENSIONS = (".ts", ".tsx", ".js", ".jsx")
MAX_GRAPH_NODES = 150


@dataclass(slots=True)
class Edge:
    source: str  # node id: "v:<version>" or "m:<path>"
    target: str  # node id or "u:<label>"
    type: str  # imports calls inherits decorates
    path: str
    line: int
    end_line: int
    resolved: bool
    reason: str | None = None


@dataclass
class RevisionGraph:
    revision: str
    nodes: dict[str, dict] = field(default_factory=dict)
    edges: list[Edge] = field(default_factory=list)

    def out_edges(self) -> dict[str, list[Edge]]:
        out: dict[str, list[Edge]] = defaultdict(list)
        for e in self.edges:
            out[e.source].append(e)
        return out

    def in_edges(self) -> dict[str, list[Edge]]:
        inc: dict[str, list[Edge]] = defaultdict(list)
        for e in self.edges:
            inc[e.target].append(e)
        return inc


class _Resolver:
    def __init__(self, conn: sqlite3.Connection, rid: int, sha: str):
        self.conn = conn
        self.rid = rid
        self.sha = sha
        self.repo = get_repo(conn, rid)
        tree_sha = commit_row(conn, rid, sha)["tree_sha"]
        self.files: dict[str, tuple[str, str]] = {}  # path -> (blob, language)
        for path, blob, lang in conn.execute(
            """
            SELECT p.path, se.blob_sha, b.language FROM snapshot_entries se
            JOIN paths p ON p.id = se.path_id JOIN blobs b ON b.sha = se.blob_sha
            WHERE se.repository_id = ? AND se.tree_sha = ? AND b.language IS NOT NULL
            """,
            (rid, tree_sha),
        ):
            self.files[path] = (blob, lang)
        self.symbols: dict[str, dict[str, sqlite3.Row]] = defaultdict(dict)
        for row in symbols_at(conn, rid, sha):
            self.symbols[row["path"]][row["local_name"]] = row
        # Python modules: exact name and every dotted suffix (for src-layout repos).
        self.py_modules: dict[str, str] = {}
        py_suffix: dict[str, list[str]] = defaultdict(list)
        self.ts_paths: set[str] = set()
        for path, (_, lang) in self.files.items():
            if lang == "python":
                mod = python_module(path)
                self.py_modules[mod] = path
                parts = mod.split(".")
                for i in range(1, len(parts)):
                    py_suffix[".".join(parts[i:])].append(path)
            else:
                self.ts_paths.add(path)
        self.py_suffix = {k: v[0] for k, v in py_suffix.items() if len(v) == 1}

    # -- module resolution -------------------------------------------------------------

    def py_module_path(self, module: str) -> str | None:
        return self.py_modules.get(module) or self.py_suffix.get(module)

    def py_resolve_import(self, importer: str, module: str, level: int) -> str:
        """Absolute dotted module name for an import as written in ``importer``."""
        if level == 0:
            return module
        base = python_module(importer).split(".")
        is_package = importer.endswith("__init__.py")
        if not is_package:
            base = base[:-1]
        if level > 1:
            base = base[: len(base) - (level - 1)] if level - 1 <= len(base) else []
        return ".".join([*base, module] if module else base)

    def ts_module_path(self, importer: str, spec: str) -> str | None:
        if not spec.startswith("."):
            return None
        target = posixpath.normpath(posixpath.join(posixpath.dirname(importer), spec))
        for cand in (
            target,
            *(target + ext for ext in _MODULE_EXTENSIONS),
            *(f"{target}/index{ext}" for ext in _INDEX_EXTENSIONS),
        ):
            if cand in self.ts_paths:
                return cand
        return None

    # -- bindings ----------------------------------------------------------------------

    def bindings(
        self, path: str, blob: str, lang: str
    ) -> dict[str, tuple[str | None, str | None, str]]:
        """name -> (module path or None, symbol name within module or None, module label)."""
        out: dict[str, tuple[str | None, str | None, str]] = {}
        for imp in self.conn.execute(
            "SELECT module, level, name, alias FROM blob_imports WHERE blob_sha = ? AND scope IS NULL",
            (blob,),
        ):
            module, level, name, alias = imp
            if lang == "python":
                absolute = self.py_resolve_import(path, module, level)
                if name is None:
                    # import a.b.c  -> binds "a" ; import a.b as x -> binds "x"
                    if alias:
                        out[alias] = (self.py_module_path(absolute), None, absolute)
                    else:
                        head = absolute.split(".")[0]
                        out[head] = (self.py_module_path(head), None, head)
                        out[absolute] = (self.py_module_path(absolute), None, absolute)
                elif name == "*":
                    mod_path = self.py_module_path(absolute)
                    if mod_path:
                        for local in self.symbols.get(mod_path, {}):
                            if "." not in local:
                                out.setdefault(local, (mod_path, local, absolute))
                else:
                    sub = f"{absolute}.{name}" if absolute else name
                    sub_path = self.py_module_path(sub)
                    if sub_path:  # from pkg import module
                        out[alias or name] = (sub_path, None, sub)
                    else:
                        out[alias or name] = (self.py_module_path(absolute), name, absolute)
            else:
                mod_path = self.ts_module_path(path, module)
                if name is None and alias:
                    out[alias] = (mod_path, None, module)
                elif name:
                    out[alias or name] = (mod_path, name, module)
        return out

    def module_edges(self, path: str, blob: str, lang: str) -> list[Edge]:
        edges = []
        for module, level, name, line in self.conn.execute(
            "SELECT module, level, name, line FROM blob_imports WHERE blob_sha = ?", (blob,)
        ):
            if lang == "python":
                absolute = self.py_resolve_import(path, module, level)
                target = None
                if name and name != "*":
                    target = self.py_module_path(f"{absolute}.{name}" if absolute else name)
                target = target or self.py_module_path(absolute)
                label = absolute or "." * level
            else:
                target = self.ts_module_path(path, module)
                label = module
            if target:
                edges.append(Edge(f"m:{path}", f"m:{target}", "imports", path, line, line, True))
            else:
                reason = (
                    "external module"
                    if not module.startswith(".") and level == 0
                    else "module not found"
                )
                edges.append(
                    Edge(f"m:{path}", f"u:{label}", "imports", path, line, line, False, reason)
                )
        return edges

    # -- references -------------------------------------------------------------------

    def resolve_ref(
        self,
        path: str,
        lang: str,
        scope: str | None,
        target: str,
        binds: dict[str, tuple[str | None, str | None, str]],
    ) -> tuple[str | None, str | None]:
        """Return (node id, unresolved reason)."""
        parts = target.split(".")
        head = parts[0]
        local_syms = self.symbols.get(path, {})
        if head in ("self", "this", "cls") and scope:
            cls = scope.split(".")[0]
            if cls in local_syms and local_syms[cls]["kind"] == "class" and len(parts) > 1:
                cand = f"{cls}.{parts[1]}"
                if cand in local_syms:
                    return f"v:{local_syms[cand]['version_id']}", None
            return None, "dynamic attribute on instance"
        for i in range(len(parts), 0, -1):
            cand = ".".join(parts[:i])
            if cand in local_syms:
                return f"v:{local_syms[cand]['version_id']}", None
        bind = binds.get(head)
        if bind is None and len(parts) > 1:
            bind = binds.get(".".join(parts[:2]))
            if bind is not None:
                parts = [".".join(parts[:2]), *parts[2:]]
        if bind is None:
            if (lang == "python" and head in PY_BUILTINS) or (
                lang != "python" and head in TS_GLOBALS
            ):
                return None, "builtin"
            return None, "unknown name"
        mod_path, sym_name, label = bind
        if mod_path is None:
            return None, f"external: {label}"
        remaining = parts[1:]
        # Bound to the whole module (require, namespace or an unmatched default import):
        # a member that is not a symbol still depends on that module, e.g. Hotel.find
        # on a Mongoose model or axios.get on a configured instance.
        whole_module = sym_name is None
        if sym_name == "default":
            sym_name = self.default_export(mod_path, head)
            whole_module = sym_name is None
        if sym_name:
            remaining = [sym_name, *remaining]
        target_syms = self.symbols.get(mod_path, {})
        for i in range(len(remaining), 0, -1):
            cand = ".".join(remaining[:i])
            if cand in target_syms:
                return f"v:{target_syms[cand]['version_id']}", None
        if not remaining:
            if lang != "python" and sym_name is None and "default" in target_syms:
                # const handler = require("./handler"); handler(req, res)
                return f"v:{target_syms['default']['version_id']}", None
            return f"m:{mod_path}", None
        if whole_module and lang != "python":
            return f"m:{mod_path}", None
        return None, f"not found in {mod_path}"

    def default_export(self, mod_path: str, local: str) -> str | None:
        """Best guess at the symbol a default import binds to.

        An anonymous default export is the symbol "default". Otherwise prefer a top-level
        symbol named like the importing binding or the file (Card.jsx -> Card), else the
        file's only one.
        """
        syms = self.symbols.get(mod_path, {})
        if "default" in syms:
            return "default"
        stem = posixpath.basename(mod_path).split(".")[0]
        if stem == "index":
            stem = posixpath.basename(posixpath.dirname(mod_path))
        for cand in (local, stem):
            if cand in syms:
                return cand
        # A route registration (GET /hotels) is never what a module exports.
        top = [name for name, sym in syms.items() if "." not in name and sym["kind"] != "route"]
        return top[0] if len(top) == 1 else None


_GRAPH_CACHE: dict[tuple[str, int, str], RevisionGraph] = {}


def build_graph(conn: sqlite3.Connection, rid: int, sha: str) -> RevisionGraph:
    db_name = conn.execute("PRAGMA database_list").fetchone()[2]
    key = (db_name, rid, sha)
    cached = _GRAPH_CACHE.get(key)
    if cached is not None:
        return cached
    r = _Resolver(conn, rid, sha)
    graph = RevisionGraph(revision=sha)
    for path, by_local in r.symbols.items():
        for local, row in by_local.items():
            graph.nodes[f"v:{row['version_id']}"] = {
                "id": f"v:{row['version_id']}",
                "type": "symbol",
                "kind": row["kind"],
                "label": local,
                "qualified_name": row["qualified_name"],
                "path": path,
                "version_id": row["version_id"],
                "span": {"start_line": row["start_line"], "end_line": row["end_line"]},
            }
    for path in r.files:
        graph.nodes[f"m:{path}"] = {
            "id": f"m:{path}",
            "type": "module",
            "label": path,
            "path": path,
        }
    for path, (blob, lang) in r.files.items():
        binds = r.bindings(path, blob, lang)
        graph.edges.extend(r.module_edges(path, blob, lang))
        local_syms = r.symbols.get(path, {})
        for scope, target, kind, line, end_line in conn.execute(
            "SELECT scope, target, kind, line, end_line FROM blob_refs WHERE blob_sha = ?", (blob,)
        ):
            source = (
                f"v:{local_syms[scope]['version_id']}"
                if scope and scope in local_syms
                else f"m:{path}"
            )
            node, reason = r.resolve_ref(path, lang, scope, target, binds)
            if reason == "builtin" or (node is None and kind == "uses"):
                # A value passed as an argument is only worth an edge when it is a
                # known function or module; local variables would just add noise.
                continue
            if node is None:
                graph.edges.append(
                    Edge(
                        source,
                        f"u:{target}",
                        "calls" if kind == "call" else kind,
                        path,
                        line,
                        end_line,
                        False,
                        reason,
                    )
                )
            elif node != source:
                graph.edges.append(
                    Edge(
                        source,
                        node,
                        "calls" if kind == "call" else kind,
                        path,
                        line,
                        end_line,
                        True,
                    )
                )
    if len(_GRAPH_CACHE) > 16:
        _GRAPH_CACHE.pop(next(iter(_GRAPH_CACHE)))
    _GRAPH_CACHE[key] = graph
    return graph


def neighborhood(
    conn: sqlite3.Connection,
    rid: int,
    rev: str | None,
    root: str | None,
    depth: int = 1,
    include_unresolved: bool = True,
    max_nodes: int = MAX_GRAPH_NODES,
) -> dict:
    """Bounded BFS around ``root`` ("v:<id>", "m:<path>", a version id or a path)."""
    repo = get_repo(conn, rid)
    sha = resolve_revision(conn, rid, rev)
    graph = build_graph(conn, rid, sha)
    depth = max(0, min(depth, 4))
    max_nodes = max(10, min(max_nodes, 500))
    if root is None:
        # Module-level overview: the most connected modules.
        degree: dict[str, int] = defaultdict(int)
        for e in graph.edges:
            if e.type == "imports" and e.resolved:
                degree[e.source] += 1
                degree[e.target] += 1
        selected = {n for n, _ in sorted(degree.items(), key=lambda x: -x[1])[:max_nodes]}
        if not selected:
            selected = {n for n in graph.nodes if n.startswith("m:")}
            selected = set(sorted(selected)[:max_nodes])
        edges = [
            e
            for e in graph.edges
            if e.type == "imports" and e.source in selected and e.target in selected
        ]
        truncated = len(degree) > max_nodes
    else:
        if root.isdigit():
            root = f"v:{root}"
        elif not root.startswith(("v:", "m:")):
            root = f"m:{root}"
        if root not in graph.nodes:
            raise NotFound(f"{root} is not present at {sha[:12]}")
        out_e, in_e = graph.out_edges(), graph.in_edges()
        selected = {root}
        frontier = [root]
        truncated = False
        edges_set: dict[int, Edge] = {}
        for _ in range(depth):
            nxt = []
            for node in frontier:
                for e in out_e.get(node, []) + in_e.get(node, []):
                    if not e.resolved and not include_unresolved:
                        continue
                    other = e.target if e.source == node else e.source
                    if other not in selected:
                        if len(selected) >= max_nodes:
                            truncated = True
                            continue
                        selected.add(other)
                        if not other.startswith("u:"):
                            nxt.append(other)
                    edges_set[id(e)] = e
            frontier = nxt
        edges = [e for e in edges_set.values() if e.source in selected and e.target in selected]
    nodes = []
    for n in selected:
        if n.startswith("u:"):
            nodes.append({"id": n, "type": "unresolved", "label": n[2:]})
        else:
            nodes.append(graph.nodes[n])
    return {
        "revision": sha,
        "root": root,
        "truncated": truncated,
        "nodes": nodes,
        "edges": [
            {
                "source": e.source,
                "target": e.target,
                "type": e.type,
                "resolved": e.resolved,
                "reason": e.reason,
                "evidence": {
                    "path": e.path,
                    "start_line": e.line,
                    "end_line": e.end_line,
                    "permalink": blob_permalink(repo, sha, e.path, e.line, e.end_line),
                },
            }
            for e in edges
        ],
    }


def edge_keys(conn: sqlite3.Connection, rid: int, sha: str) -> set[tuple[str, str, str]]:
    """(source label, target label, type) for comparing graphs across revisions."""
    graph = build_graph(conn, rid, sha)

    def label(node: str) -> str:
        if node.startswith("u:"):
            return "?" + node[2:]
        info = graph.nodes[node]
        return info.get("qualified_name") or info["path"]

    return {(label(e.source), label(e.target), e.type) for e in graph.edges}
