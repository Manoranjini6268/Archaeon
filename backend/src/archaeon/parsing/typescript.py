"""TypeScript, TSX and JavaScript symbol, import and reference extraction with Tree-sitter.

JavaScript (including JSX) is parsed with the TSX grammar, which accepts plain JavaScript.
CommonJS ``require`` calls at module level are recorded as imports.
"""

from __future__ import annotations

import tree_sitter_typescript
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

_TS = Language(tree_sitter_typescript.language_typescript())
_TSX = Language(tree_sitter_typescript.language_tsx())
_COMMENTS = frozenset({"comment"})

_FUNCTION_DECLS = {"function_declaration", "generator_function_declaration"}
_CLASS_DECLS = {"class_declaration", "abstract_class_declaration"}
_TYPE_DECLS = {"interface_declaration": "interface", "type_alias_declaration": "type"}
_FUNCTION_VALUES = {"arrow_function", "function_expression", "function"}
_VARIABLE_DECLS = {"lexical_declaration", "variable_declaration"}
_FIELD_DECLS = {"public_field_definition", "field_definition"}
# router.get("/path", ...) and friends (Express, Fastify, Koa router, Hono).
_ROUTE_VERBS = frozenset(
    {"get", "post", "put", "patch", "delete", "del", "options", "head", "all", "use"}
)


def _dotted(node: Node | None, source: bytes) -> str | None:
    if node is None:
        return None
    if node.type in ("identifier", "this", "type_identifier", "property_identifier"):
        return text(node, source)
    if node.type == "member_expression":
        obj = _dotted(node.child_by_field_name("object"), source)
        prop = node.child_by_field_name("property")
        if obj is None or prop is None:
            return None
        return f"{obj}.{text(prop, source)}"
    return None


def _string_value(node: Node | None, source: bytes) -> str:
    if node is None:
        return ""
    return "".join(text(c, source) for c in node.named_children if c.type == "string_fragment")


class TypeScriptExtractor:
    def __init__(self, source: bytes, tsx: bool):
        self.source = source
        self.tsx = tsx
        self.result = ParseResult()
        # Nodes that become symbols because of where they sit, keyed by _key(node):
        # anonymous default exports, and functions in module-level object literals
        # (mapped to the object's name, "" when members are named on their own).
        self._defaults: set[tuple[int, int, str]] = set()
        self._members: dict[tuple[int, int, str], str] = {}
        # Names that are only local variables, so calls through them are not
        # dependencies: per function symbol, and plain module-level variables.
        self._locals: dict[str, set[str]] = {}
        self._module_vars: set[str] = set()
        # Module-level variables made by calling something (express(), Router(), new Hono()):
        # the objects routes are registered on.
        self._routers: set[str] = set()
        self._route_names: dict[str, int] = {}

    def run(self) -> ParseResult:
        tree = Parser(_TSX if self.tsx else _TS).parse(self.source)
        root = tree.root_node
        self.result.error_count = count_errors(root)
        self._visit(root, scope=None, class_scope=None, in_function=False)
        self._drop_local_refs()
        return self.result

    def _drop_local_refs(self) -> None:
        """Remove calls through parameters and local variables (setX(), e.preventDefault())."""
        keep_global = {s.local_name.split(".")[0] for s in self.result.symbols}
        keep_global |= {i.alias or i.name for i in self.result.imports if i.alias or i.name}
        module_locals = self._module_vars - keep_global
        refs = []
        for ref in self.result.refs:
            head = ref.target.split(".")[0]
            if ref.scope is not None and head in self._locals.get(ref.scope, ()):
                continue
            if head in module_locals:
                continue
            refs.append(ref)
        self.result.refs = refs

    def _visit(self, node: Node, scope: str | None, class_scope: str | None, in_function: bool):
        stack: list[tuple[Node, Node, str | None, str | None, bool]] = [
            (c, c, scope, class_scope, in_function) for c in reversed(node.children)
        ]
        while stack:
            current, outer, cur_scope, cur_class, cur_fn = stack.pop()
            ctype = current.type
            if ctype == "export_statement":
                decl = current.child_by_field_name("declaration")
                for child in current.children:
                    if child.type == "decorator":
                        self._decorator(child, cur_scope)
                if decl is not None:
                    stack.append((decl, current, cur_scope, cur_class, cur_fn))
                    continue
                value = current.child_by_field_name("value")
                if value is not None and cur_scope is None and not cur_fn:
                    if value.type in _FUNCTION_VALUES or value.type == "class":
                        # export default function () {...} / () => ... / class extends X {}
                        self._defaults.add(_key(value))
                        stack.append((value, current, cur_scope, cur_class, cur_fn))
                        continue
                    if value.type == "object":
                        self._register_members(value, "default")
            if ctype == "import_statement":
                self._import(current, cur_scope)
                continue
            if ctype in _VARIABLE_DECLS and cur_scope is None and not cur_fn:
                self._require(current)
                self._note_module_vars(current)
                self._note_routers(current)
                declarators = [c for c in current.named_children if c.type == "variable_declarator"]
                if len(declarators) == 1:
                    value = declarators[0].child_by_field_name("value")
                    target = declarators[0].child_by_field_name("name")
                    if (
                        value is not None
                        and value.type == "object"
                        and target is not None
                        and target.type == "identifier"
                    ):
                        self._register_members(value, text(target, self.source))
            if ctype == "expression_statement" and cur_scope is None and not cur_fn:
                expr = current.named_children[0] if current.named_children else None
                if expr is not None and expr.type == "assignment_expression":
                    value = expr.child_by_field_name("right")
                    left = _dotted(expr.child_by_field_name("left"), self.source)
                    if value is not None and value.type == "object" and left == "module.exports":
                        self._register_members(value, "")
            if ctype == "decorator" and current.parent is not None:
                self._decorator(current, cur_scope)
                continue
            children = self._maybe_symbol(current, outer, cur_scope, cur_class, cur_fn)
            if children is not None:
                stack.extend(reversed(children))
                continue
            if ctype in ("call_expression", "new_expression"):
                field = "function" if ctype == "call_expression" else "constructor"
                target = _dotted(current.child_by_field_name(field), self.source)
                if target:
                    self._ref(cur_scope, target, "call", current)
                # Functions passed by name, e.g. router.get("/", getHotels) or app.use(auth).
                args = current.child_by_field_name("arguments")
                for arg in args.named_children if args is not None else ():
                    if arg.type == "identifier":
                        self._ref(cur_scope, text(arg, self.source), "uses", arg)
                    elif cur_scope in self._route_names:
                        # app.use("/api/auth", require("./routes/auth"))
                        self._inline_require(arg, cur_scope)
            elif ctype in ("jsx_opening_element", "jsx_self_closing_element"):
                # <Card /> or <Auth.Provider>: components start with a capital letter.
                target = _dotted(current.child_by_field_name("name"), self.source)
                if target and target[0].isupper():
                    self._ref(cur_scope, target, "call", current)
            stack.extend((c, c, cur_scope, cur_class, cur_fn) for c in reversed(current.children))

    def _maybe_symbol(
        self,
        node: Node,
        outer: Node,
        scope: str | None,
        class_scope: str | None,
        in_function: bool,
    ) -> list[tuple[Node, Node, str | None, str | None, bool]] | None:
        ctype = node.type
        kind: str | None = None
        name_node: Node | None = None
        body: Node | None = None
        header_node = node
        assigned: tuple[str, str | None] | None = None  # (local name, parent) for obj.x = fn
        fixed_name: str | None = None  # a name that does not come from name_node
        if in_function:
            return None
        key = _key(node)
        if key in self._defaults:
            kind = "class" if ctype == "class" else "function"
            name_node = node.child_by_field_name("name")
            if name_node is None:
                fixed_name, name_node = "default", node
        elif key in self._members:
            prefix = self._members[key]
            key_node = node.child_by_field_name("name" if ctype == "method_definition" else "key")
            value = node if ctype == "method_definition" else node.child_by_field_name("value")
            member = _property_name(key_node, self.source)
            if (
                member is not None
                and value is not None
                and (ctype == "method_definition" or value.type in _FUNCTION_VALUES)
            ):
                kind, name_node, header_node = "function", key_node, value
                fixed_name = member
                if prefix:
                    assigned = (f"{prefix}.{member}", None)
        elif ctype in _FUNCTION_DECLS:
            kind, name_node, body = "function", node.child_by_field_name("name"), None
        elif ctype in _CLASS_DECLS:
            kind, name_node = "class", node.child_by_field_name("name")
        elif ctype == "method_definition" and class_scope is not None:
            kind, name_node = "method", node.child_by_field_name("name")
        elif ctype in _FIELD_DECLS and class_scope is not None:
            # handleClick = (e) => { ... } inside a class body
            value = node.child_by_field_name("value")
            if value is not None and value.type in _FUNCTION_VALUES:
                kind, name_node = "method", node.child_by_field_name("name")
                header_node = value
        elif ctype in _TYPE_DECLS:
            kind, name_node = _TYPE_DECLS[ctype], node.child_by_field_name("name")
        elif ctype in _VARIABLE_DECLS and scope is None:
            declarators = [c for c in node.named_children if c.type == "variable_declarator"]
            if len(declarators) == 1:
                value = declarators[0].child_by_field_name("value")
                if value is not None and value.type in _FUNCTION_VALUES:
                    kind, name_node = "function", declarators[0].child_by_field_name("name")
                    header_node = value
        elif ctype == "expression_statement" and scope is None:
            expr = node.named_children[0] if node.named_children else None
            route = self._route(expr) if _top_level(node) else None
            if route is not None:
                return self._route_symbol(node, route)
            if expr is not None and expr.type == "assignment_expression":
                left = expr.child_by_field_name("left")
                value = expr.child_by_field_name("right")
                assigned = _assigned_function(_dotted(left, self.source))
                if assigned is not None and value is not None and value.type in _FUNCTION_VALUES:
                    kind = "method" if assigned[1] else "function"
                    name_node = left.child_by_field_name("property")
                    header_node = value
                elif (
                    _dotted(left, self.source) == "module.exports"
                    and value is not None
                    and value.type in _FUNCTION_VALUES
                ):
                    # module.exports = function handler() {...}; anonymous ones are the
                    # module's default export, as with export default.
                    kind, name_node, header_node = (
                        "function",
                        value.child_by_field_name("name"),
                        value,
                    )
                    if name_node is None:
                        fixed_name, name_node = "default", value
                    assigned = None
                else:
                    assigned = None
        if kind is None or name_node is None:
            return None
        body = header_node.child_by_field_name("body")
        name = fixed_name if fixed_name is not None else text(name_node, self.source)
        local = f"{scope}.{name}" if scope else name
        if assigned is not None:
            local, scope = assigned
        header_end = body.start_byte if body is not None else node.end_byte
        signature = squash(self.source[outer.start_byte : header_end].decode("utf-8", "replace"))
        span = self.source[outer.start_byte : outer.end_byte]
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
                signature=signature.rstrip("{ ").rstrip(),
                docstring=None,
                body_hash=sha1(span),
                shape_hash=shape_hash(tokens, name),
                tokens=tokens,
                has_error=outer.has_error,
            )
        )
        if kind in ("function", "method"):
            self._locals[local] = _bound_names(header_node, self.source)
        if kind == "class":
            for heritage in node.named_children:
                if heritage.type != "class_heritage":
                    continue
                for clause in heritage.named_children:
                    if clause.type == "extends_clause":
                        target = _dotted(clause.child_by_field_name("value"), self.source)
                        if target:
                            self._ref(local, target, "inherits", clause)
            for child in node.children:
                if child.type == "decorator":
                    self._decorator(child, scope)
        if kind in ("interface", "type"):
            return []
        if body is None:
            return []
        is_class = kind == "class"
        # An arrow function's body can be a bare expression (() => <Card />, () => f(x));
        # visit that expression itself, not only its children.
        inner = body.children if body.type in ("statement_block", "class_body") else [body]
        return [(c, c, local, local if is_class else class_scope, not is_class) for c in inner]

    def _note_routers(self, node: Node) -> None:
        if not _top_level(node):
            return  # var app = express() inside a describe() callback is not the module's
        for decl in node.named_children:
            if decl.type != "variable_declarator":
                continue
            target = decl.child_by_field_name("name")
            value = decl.child_by_field_name("value")
            while value is not None and value.type == "await_expression":
                value = value.named_children[0] if value.named_children else None
            if (
                target is not None
                and target.type == "identifier"
                and value is not None
                and value.type in ("call_expression", "new_expression")
                and _required_module(value, self.source) is None
            ):
                self._routers.add(text(target, self.source))

    def _route(self, expr: Node | None) -> tuple[list[str], str, Node | None] | None:
        """(verbs, path, inline handler) for a module-level route registration, else None.

        Matches ``router.get("/p", ...handlers)`` and
        ``router.route("/p").get(...).post(...)`` where ``router`` was made by a call at
        module level, so ``axios.get(url)`` and ``app.get("port")`` are not routes.
        """
        verbs: list[str] = []
        handler: Node | None = None
        node = expr
        while node is not None and node.type == "call_expression":
            fn = node.child_by_field_name("function")
            args = node.child_by_field_name("arguments")
            if fn is None or fn.type != "member_expression" or args is None:
                return None
            method = text(fn.child_by_field_name("property"), self.source)
            receiver = fn.child_by_field_name("object")
            values = args.named_children
            inline = [a for a in values if a.type in _FUNCTION_VALUES]
            if inline and handler is None:
                handler = inline[-1]
            if method == "route" and verbs:
                path = _route_path(values[0] if len(values) == 1 else None, self.source)
                if path is None or not self._is_router(receiver):
                    return None
                return list(reversed(verbs)), path, handler
            if method not in _ROUTE_VERBS:
                return None
            if receiver is not None and receiver.type == "call_expression":
                if not values:  # chained .get(handler) after .route("/p")
                    return None
                verbs.append(method)
                node = receiver
                continue
            path = _route_path(values[0] if values else None, self.source)
            if verbs or path is None or len(values) < 2 or not self._is_router(receiver):
                return None
            return [method], path, handler
        return None

    def _inline_require(self, node: Node, scope: str) -> None:
        module = _required_module(node, self.source)
        if module is None:
            return
        # A name no code can use, bound to the module like const x = require(...).
        alias = f"require#{len(self.result.imports)}"
        line = node.start_point[0] + 1
        self.result.imports.append(ImportDef(module, 0, None, alias, line, None))
        self._ref(scope, alias, "uses", node)

    def _is_router(self, node: Node | None) -> bool:
        return (
            node is not None
            and node.type == "identifier"
            and text(node, self.source) in (self._routers)
        )

    def _route_symbol(
        self, node: Node, route: tuple[list[str], str, Node | None]
    ) -> list[tuple[Node, Node, str | None, str | None, bool]]:
        verbs, path, handler = route
        name = f"{'|'.join(v.upper() for v in verbs)} {path}"
        seen = self._route_names.get(name, 0) + 1
        self._route_names[name] = seen
        if seen > 1:  # the same route registered again in this file
            name = f"{name} ({seen})"
        body = handler.child_by_field_name("body") if handler is not None else None
        header_end = body.start_byte if body is not None else node.end_byte
        signature = squash(self.source[node.start_byte : header_end].decode("utf-8", "replace"))
        span = self.source[node.start_byte : node.end_byte]
        tokens = leaf_tokens(node, self.source, _COMMENTS)
        self.result.symbols.append(
            SymbolDef(
                local_name=name,
                name=name,
                kind="route",
                parent_name=None,
                start_line=node.start_point[0] + 1,
                end_line=node.end_point[0] + 1,
                start_byte=node.start_byte,
                end_byte=node.end_byte,
                signature=signature.rstrip("{ ").rstrip(),
                docstring=None,
                body_hash=sha1(span),
                shape_hash=shape_hash(tokens, name),
                tokens=tokens,
                has_error=node.has_error,
            )
        )
        # Handler parameters (req, res, next) and their locals are not dependencies;
        # middleware and handlers passed by name are.
        self._locals[name] = _bound_names(node, self.source)
        return [(c, c, name, None, True) for c in node.children]

    def _note_module_vars(self, node: Node) -> None:
        """Module-level variables holding plain values (router, api client, schema)."""
        for decl in node.named_children:
            if decl.type != "variable_declarator":
                continue
            value = decl.child_by_field_name("value")
            if value is not None and (
                value.type in _FUNCTION_VALUES
                or value.type == "object"
                or _required_module(value, self.source) is not None
            ):
                continue
            _pattern_names(decl.child_by_field_name("name"), self.source, self._module_vars)

    def _register_members(self, obj: Node, prefix: str) -> None:
        """Mark the function members of a module-level object literal as symbols."""
        for member in obj.named_children:
            if member.type in ("pair", "method_definition"):
                self._members[_key(member)] = prefix

    def _decorator(self, node: Node, scope: str | None) -> None:
        for expr in node.named_children:
            target_node = (
                expr.child_by_field_name("function") if expr.type == "call_expression" else expr
            )
            target = _dotted(target_node, self.source)
            if target:
                self._ref(scope, target, "decorates", expr)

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
        module = _string_value(node.child_by_field_name("source"), self.source)
        line = node.start_point[0] + 1
        clause = next((c for c in node.named_children if c.type == "import_clause"), None)
        if clause is None:
            self.result.imports.append(ImportDef(module, 0, None, None, line, scope))
            return
        for part in clause.named_children:
            if part.type == "identifier":
                self.result.imports.append(
                    ImportDef(module, 0, "default", text(part, self.source), line, scope)
                )
            elif part.type == "namespace_import":
                ident = next((c for c in part.named_children if c.type == "identifier"), None)
                self.result.imports.append(
                    ImportDef(module, 0, None, text(ident, self.source) or None, line, scope)
                )
            elif part.type == "named_imports":
                for spec in part.named_children:
                    if spec.type != "import_specifier":
                        continue
                    name = text(spec.child_by_field_name("name"), self.source)
                    alias = text(spec.child_by_field_name("alias"), self.source) or None
                    self.result.imports.append(ImportDef(module, 0, name, alias, line, scope))

    def _require(self, node: Node) -> None:
        """``const x = require("m")`` and ``const { a, b: c } = require("m")``."""
        line = node.start_point[0] + 1
        for decl in node.named_children:
            if decl.type != "variable_declarator":
                continue
            module = _required_module(decl.child_by_field_name("value"), self.source)
            if module is None:
                continue
            target = decl.child_by_field_name("name")
            if target is None:
                continue
            if target.type == "identifier":
                self.result.imports.append(
                    ImportDef(module, 0, None, text(target, self.source), line, None)
                )
            elif target.type == "object_pattern":
                for prop in target.named_children:
                    if prop.type == "shorthand_property_identifier_pattern":
                        name = text(prop, self.source)
                        self.result.imports.append(ImportDef(module, 0, name, None, line, None))
                    elif prop.type == "pair_pattern":
                        key = prop.child_by_field_name("key")
                        value = prop.child_by_field_name("value")
                        if key is None or value is None or value.type != "identifier":
                            continue
                        name, alias = text(key, self.source), text(value, self.source)
                        self.result.imports.append(
                            ImportDef(module, 0, name, alias if alias != name else None, line, None)
                        )


_BINDING_FIELDS = {
    "variable_declarator": "name",
    "catch_clause": "parameter",
    "for_in_statement": "left",
    "arrow_function": "parameter",
    "function_declaration": "name",
    "generator_function_declaration": "name",
    "class_declaration": "name",
}


def _bound_names(fn: Node, source: bytes) -> set[str]:
    """Every parameter and local name bound anywhere inside a function (not its own name)."""
    names: set[str] = set()
    stack = list(fn.children)
    while stack:
        node = stack.pop()
        if node.type == "formal_parameters":
            for param in node.named_children:
                _pattern_names(param, source, names)
        field = _BINDING_FIELDS.get(node.type)
        if field is not None:
            _pattern_names(node.child_by_field_name(field), source, names)
        stack.extend(node.children)
    return names


def _pattern_names(node: Node | None, source: bytes, out: set[str]) -> None:
    """Names bound by a parameter or destructuring pattern."""
    if node is None:
        return
    ntype = node.type
    if ntype in ("identifier", "shorthand_property_identifier_pattern"):
        out.add(text(node, source))
    elif ntype in ("required_parameter", "optional_parameter"):
        _pattern_names(node.child_by_field_name("pattern"), source, out)
    elif ntype in ("assignment_pattern", "object_assignment_pattern"):
        _pattern_names(node.child_by_field_name("left"), source, out)
    elif ntype == "pair_pattern":
        _pattern_names(node.child_by_field_name("value"), source, out)
    elif ntype in ("object_pattern", "array_pattern", "rest_pattern"):
        for child in node.named_children:
            _pattern_names(child, source, out)


def _key(node: Node) -> tuple[int, int, str]:
    return (node.start_byte, node.end_byte, node.type)


def _property_name(node: Node | None, source: bytes) -> str | None:
    """Name of an object key: get, "get", but not computed keys like [name]."""
    if node is None:
        return None
    if node.type in ("property_identifier", "identifier"):
        return text(node, source)
    if node.type == "string":
        return _string_value(node, source) or None
    return None


def _assigned_function(target: str | None) -> tuple[str, str | None] | None:
    """Symbol name and parent for a module-level ``target = function``, or None.

    exports.f / module.exports.f -> f; Foo.prototype.m -> Foo.m (a method of Foo);
    app.use / res.send -> app.use (an object's function, as Express defines its API).
    """
    if target is None or "." not in target:
        return None
    parts = target.split(".")
    if parts[0] == "exports" and len(parts) == 2:
        return parts[1], None
    if parts[:2] == ["module", "exports"]:
        return (parts[2], None) if len(parts) == 3 else None
    if parts[0] in ("this", "module", "exports", "window", "globalThis"):
        return None
    if len(parts) == 3 and parts[1] == "prototype":
        return f"{parts[0]}.{parts[2]}", parts[0]
    if "prototype" in parts or len(parts) > 3:
        return None
    return target, None


def _top_level(node: Node) -> bool:
    """A statement of the file itself, not of a callback (describe(..., () => {...}))."""
    parent = node.parent
    if parent is not None and parent.type == "export_statement":
        parent = parent.parent
    return parent is None or parent.type == "program"


def _route_path(node: Node | None, source: bytes) -> str | None:
    """A route's path when it is a literal string ("/hotels/:id"), else None."""
    if node is None:
        return None
    if node.type == "template_string" and not any(
        c.type == "template_substitution" for c in node.named_children
    ):
        value = text(node, source)[1:-1]
    elif node.type == "string":
        value = _string_value(node, source)
    else:
        return None
    return value if value.startswith("/") or value == "*" else None


def _required_module(node: Node | None, source: bytes) -> str | None:
    """The module named by a plain ``require("m")`` call, else None."""
    if node is None or node.type != "call_expression":
        return None
    fn = node.child_by_field_name("function")
    if fn is None or fn.type != "identifier" or text(fn, source) != "require":
        return None
    args = node.child_by_field_name("arguments")
    strings = [c for c in args.named_children if c.type == "string"] if args else []
    if len(strings) != 1 or len(args.named_children) != 1:
        return None
    return _string_value(strings[0], source) or None


def parse_javascript(source: bytes) -> ParseResult:
    return TypeScriptExtractor(source, tsx=True).run()


def parse_typescript(source: bytes, tsx: bool = False) -> ParseResult:
    return TypeScriptExtractor(source, tsx).run()
