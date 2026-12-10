"""Python symbol, import and reference extraction with Tree-sitter."""

from __future__ import annotations

import tree_sitter_python
from tree_sitter import Language, Node, Parser

from archaeon.parsing.base import (
    ImportDef,
    ParseResult,
    RefDef,
    SymbolDef,
    count_errors,
    leaf_tokens,
    sha1,
    shape_hash,
    squash,
    text,
)

_LANGUAGE = Language(tree_sitter_python.language())
_COMMENTS = frozenset({"comment"})
_DEFINITIONS = {"function_definition", "class_definition"}


def _dotted(node: Node | None, source: bytes) -> str | None:
    """Return ``a.b.c`` for identifier/attribute chains, else ``None``."""
    if node is None:
        return None
    if node.type == "identifier":
        return text(node, source)
    if node.type == "attribute":
        obj = _dotted(node.child_by_field_name("object"), source)
        attr = node.child_by_field_name("attribute")
        if obj is None or attr is None:
            return None
        return f"{obj}.{text(attr, source)}"
    return None


def _docstring(body: Node | None, source: bytes) -> str | None:
    if body is None or body.named_child_count == 0:
        return None
    first = body.named_children[0]
    if first.type == "expression_statement" and first.named_child_count == 1:
        string = first.named_children[0]
        if string.type == "string":
            parts = [text(c, source) for c in string.named_children if c.type == "string_content"]
            doc = "".join(parts).strip()
            return squash(doc, 1000) if doc else None
    return None


class PythonExtractor:
    def __init__(self, source: bytes):
        self.source = source
        self.result = ParseResult()

    def run(self) -> ParseResult:
        parser = Parser(_LANGUAGE)
        tree = parser.parse(self.source)
        root = tree.root_node
        self.result.error_count = count_errors(root)
        self._visit_block(root, scope=None, class_scope=None, in_function=False)
        return self.result

    # A scope is the local name of the innermost indexed symbol.
    def _visit_block(
        self, node: Node, scope: str | None, class_scope: str | None, in_function: bool
    ) -> None:
        stack: list[tuple[Node, str | None, str | None, bool]] = [
            (c, scope, class_scope, in_function) for c in reversed(node.children)
        ]
        while stack:
            current, cur_scope, cur_class, cur_in_fn = stack.pop()
            ctype = current.type
            if ctype == "decorated_definition":
                definition = current.child_by_field_name("definition")
                for dec in current.children:
                    if dec.type == "decorator":
                        self._decorator(dec, cur_scope)
                if definition is not None:
                    pushed = self._definition(definition, current, cur_scope, cur_class, cur_in_fn)
                    if pushed is not None:
                        stack.extend(reversed(pushed))
                continue
            if ctype in _DEFINITIONS:
                pushed = self._definition(current, current, cur_scope, cur_class, cur_in_fn)
                if pushed is not None:
                    stack.extend(reversed(pushed))
                continue
            if ctype == "import_statement":
                self._import(current, cur_scope)
                continue
            if ctype == "import_from_statement":
                self._import_from(current, cur_scope)
                continue
            if ctype == "call":
                self._call(current, cur_scope)
            stack.extend((c, cur_scope, cur_class, cur_in_fn) for c in reversed(current.children))

    def _definition(
        self,
        node: Node,
        outer: Node,
        scope: str | None,
        class_scope: str | None,
        in_function: bool,
    ) -> list[tuple[Node, str | None, str | None, bool]] | None:
        name_node = node.child_by_field_name("name")
        body = node.child_by_field_name("body")
        if name_node is None:
            return None
        name = text(name_node, self.source)
        is_class = node.type == "class_definition"

        if in_function:
            # Nested functions/classes inside a function body belong to the enclosing
            # symbol; we do not index them separately.
            return [(c, scope, class_scope, True) for c in node.children]

        if is_class:
            kind = "class"
        elif class_scope is not None and scope == class_scope:
            kind = "method"
        else:
            kind = "function"
        local = f"{scope}.{name}" if scope else name

        colon = next((c for c in node.children if c.type == ":"), None)
        if colon is not None:
            header_end = colon.start_byte
        else:
            header_end = body.start_byte if body is not None else node.end_byte
        signature = squash(self.source[node.start_byte : header_end].decode("utf-8", "replace"))
        signature = signature.rstrip(":").rstrip()
        span_bytes = self.source[outer.start_byte : outer.end_byte]
        tokens = leaf_tokens(outer, self.source, _COMMENTS)
        self.result.symbols.append(
            SymbolDef(
                local_name=local,
                name=name,
                kind=kind,
                parent_name=scope,
                start_line=outer.start_point[0] + 1,
                end_line=outer.end_point[0] + 1,
                start_byte=outer.start_byte,
                end_byte=outer.end_byte,
                signature=signature,
                docstring=_docstring(body, self.source),
                body_hash=sha1(span_bytes),
                shape_hash=shape_hash(tokens, name),
                tokens=tokens,
                has_error=outer.has_error,
            )
        )

        if is_class:
            supers = node.child_by_field_name("superclasses")
            if supers is not None:
                for arg in supers.named_children:
                    target = _dotted(arg, self.source)
                    if target:
                        self._ref(local, target, "inherits", arg)
        children: list[tuple[Node, str | None, str | None, bool]] = []
        if body is not None:
            for child in body.children:
                children.append((child, local, local if is_class else class_scope, not is_class))
        # Default values and annotations are evaluated in the enclosing scope.
        params = node.child_by_field_name("parameters")
        if params is not None:
            children.append((params, scope, class_scope, in_function))
        return children

    def _decorator(self, node: Node, scope: str | None) -> None:
        for expr in node.named_children:
            target_node = expr.child_by_field_name("function") if expr.type == "call" else expr
            target = _dotted(target_node, self.source)
            if target:
                self._ref(scope, target, "decorates", expr)
            if expr.type == "call":
                args = expr.child_by_field_name("arguments")
                if args is not None:
                    self._visit_block(args, scope, None, scope is not None)

    def _call(self, node: Node, scope: str | None) -> None:
        target = _dotted(node.child_by_field_name("function"), self.source)
        if target:
            self._ref(scope, target, "call", node)

    def _ref(self, scope: str | None, target: str, kind: str, node: Node) -> None:
        self.result.refs.append(
            RefDef(
                scope=scope,
                target=target,
                kind=kind,
                line=node.start_point[0] + 1,
                start_col=node.start_point[1],
                end_line=node.end_point[0] + 1,
                end_col=node.end_point[1],
            )
        )

    def _import(self, node: Node, scope: str | None) -> None:
        for child in node.named_children:
            if child.type == "dotted_name":
                module, alias = text(child, self.source), None
            elif child.type == "aliased_import":
                module = text(child.child_by_field_name("name"), self.source)
                alias = text(child.child_by_field_name("alias"), self.source) or None
            else:
                continue
            self.result.imports.append(
                ImportDef(module, 0, None, alias, node.start_point[0] + 1, scope)
            )

    def _import_from(self, node: Node, scope: str | None) -> None:
        module_node = node.child_by_field_name("module_name")
        level = 0
        module = ""
        if module_node is not None:
            if module_node.type == "relative_import":
                for part in module_node.children:
                    if part.type == "import_prefix":
                        level = text(part, self.source).count(".")
                    elif part.type == "dotted_name":
                        module = text(part, self.source)
            else:
                module = text(module_node, self.source)
        line = node.start_point[0] + 1
        names = node.children_by_field_name("name")
        if any(c.type == "wildcard_import" for c in node.children):
            self.result.imports.append(ImportDef(module, level, "*", None, line, scope))
        for child in names:
            if child.type == "dotted_name":
                name, alias = text(child, self.source), None
            elif child.type == "aliased_import":
                name = text(child.child_by_field_name("name"), self.source)
                alias = text(child.child_by_field_name("alias"), self.source) or None
            else:
                continue
            self.result.imports.append(ImportDef(module, level, name, alias, line, scope))


def parse_python(source: bytes) -> ParseResult:
    return PythonExtractor(source).run()
