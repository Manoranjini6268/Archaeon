from __future__ import annotations

from archaeon.parsing import parse

PY = b'''"""Module doc."""
import os.path as osp
from . import sibling
from ..pkg.mod import thing as other, helper
from x import *


@register("auth")
class Validator(Base, mixins.Logging):
    """Validates things."""

    def check(self, token: str, *, strict: bool = False) -> bool:
        # a comment that should not affect the shape
        value = helper(token)
        return self.normalize(value) and osp.exists(value)

    def normalize(self, v):
        def inner():
            return deep_call()
        return v.strip()


def top(a, b=compute_default()):
    return Validator().check(a)
'''


def by_name(result):
    return {s.local_name: s for s in result.symbols}


def test_python_symbols():
    result = parse("python", PY)
    assert result is not None and result.status == "ok"
    syms = by_name(result)
    assert set(syms) == {"Validator", "Validator.check", "Validator.normalize", "top"}
    assert syms["Validator"].kind == "class"
    assert syms["Validator"].docstring == "Validates things."
    assert syms["Validator"].start_line == 8  # decorator line included in span
    assert syms["Validator.check"].kind == "method"
    assert syms["Validator.check"].parent_name == "Validator"
    assert (
        syms["Validator.check"].signature
        == "def check(self, token: str, *, strict: bool = False) -> bool"
    )
    assert syms["top"].kind == "function"


def test_python_imports():
    result = parse("python", PY)
    imports = {(i.module, i.level, i.name, i.alias) for i in result.imports}
    assert ("os.path", 0, None, "osp") in imports
    assert ("", 1, "sibling", None) in imports
    assert ("pkg.mod", 2, "thing", "other") in imports
    assert ("pkg.mod", 2, "helper", None) in imports
    assert ("x", 0, "*", None) in imports


def test_python_refs():
    result = parse("python", PY)
    refs = {(r.scope, r.target, r.kind) for r in result.refs}
    assert (None, "register", "decorates") in refs
    assert ("Validator", "Base", "inherits") in refs
    assert ("Validator", "mixins.Logging", "inherits") in refs
    assert ("Validator.check", "helper", "call") in refs
    assert ("Validator.check", "self.normalize", "call") in refs
    assert ("Validator.check", "osp.exists", "call") in refs
    # nested function calls are attributed to the enclosing indexed symbol
    assert ("Validator.normalize", "deep_call", "call") in refs
    # default argument evaluated at module scope
    assert (None, "compute_default", "call") in refs
    assert ("top", "Validator", "call") in refs


def test_shape_hash_ignores_comments_whitespace_and_own_name():
    a = parse("python", b"def f(x):\n    # note\n    return x + 1\n").symbols[0]
    b = parse("python", b"def g(x):\n\n    return   x + 1\n").symbols[0]
    c = parse("python", b"def g(x):\n    return x + 2\n").symbols[0]
    assert a.shape_hash == b.shape_hash
    assert a.body_hash != b.body_hash
    assert a.shape_hash != c.shape_hash


def test_syntax_errors_are_retained():
    result = parse("python", b"def ok():\n    pass\n\ndef broken(:\n    pass\n")
    assert result.error_count > 0
    assert result.status == "partial"
    names = {s.local_name for s in result.symbols}
    assert "ok" in names


TS = b"""import def0, { a as b, c } from "./x";
import * as ns from "lib";
@Dec()
export class K extends Base implements I {
  m(a: number): string { return ns.f(a); }
}
export function g<T>(x: T): T { return h(x); }
export const arrow = async (y: string) => { k(); };
interface I { z: number }
"""


def test_typescript_extraction():
    result = parse("typescript", TS)
    syms = by_name(result)
    assert set(syms) == {"K", "K.m", "g", "arrow", "I"}
    assert syms["K.m"].kind == "method"
    assert syms["arrow"].kind == "function"
    assert syms["I"].kind == "interface"
    imports = {(i.module, i.name, i.alias) for i in result.imports}
    assert ("./x", "default", "def0") in imports
    assert ("./x", "a", "b") in imports
    assert ("lib", None, "ns") in imports
    refs = {(r.scope, r.target, r.kind) for r in result.refs}
    assert ("K.m", "ns.f", "call") in refs
    assert ("K", "Base", "inherits") in refs
    assert ("g", "h", "call") in refs
    assert ("arrow", "k", "call") in refs
    assert any(r.kind == "decorates" and r.target == "Dec" for r in result.refs)


JS = b"""
const express = require("express");
const { Router, json: parseJson } = require("express");
const User = require("./models/User");
import React, { useState } from "react";
var legacy = function (a) { return a + 1; };
const Home = () => { const [x, setX] = useState(0); return <div onClick={() => setX(x + 1)}>{x}</div>; };
class Room extends Base { book(n) { return save(n); } }
async function getRooms(req, res) { res.json(await Room.find()); }
module.exports = { getRooms };
"""


def test_javascript_extraction():
    result = parse("javascript", JS)
    assert result.error_count == 0
    syms = by_name(result)
    assert set(syms) == {"legacy", "Home", "Room", "Room.book", "getRooms"}
    assert syms["Home"].kind == "function"
    assert syms["Room.book"].kind == "method"
    imports = {(i.module, i.name, i.alias) for i in result.imports}
    assert ("express", None, "express") in imports
    assert ("express", "Router", None) in imports
    assert ("express", "json", "parseJson") in imports
    assert ("./models/User", None, "User") in imports
    assert ("react", "default", "React") in imports
    refs = {(r.scope, r.target, r.kind) for r in result.refs}
    assert ("Room", "Base", "inherits") in refs
    assert ("Room.book", "save", "call") in refs
    assert ("Home", "useState", "call") in refs


def test_require_inside_a_function_is_not_an_import():
    result = parse("javascript", b"function f() { const x = require('./x'); return x; }")
    assert result.imports == []


def test_commonjs_exported_functions_are_symbols():
    src = b"""
exports.getHotels = async (req, res) => { res.json(await Hotel.find()); };
module.exports.protect = function (req, res, next) { next(); };
exports.limit = 5;
schema.methods.match = async function (p) { return compare(p); };
"""
    result = parse("javascript", src)
    syms = by_name(result)
    assert set(syms) == {"getHotels", "protect", "schema.methods.match"}
    assert syms["getHotels"].kind == "function"
    refs = {(r.scope, r.target) for r in result.refs}
    assert ("getHotels", "Hotel.find") in refs


def test_jsx_components_are_references():
    src = b"""
const Page = () => (
  <Layout>
    <Ctx.Provider value={1}><Card title="x" /></Ctx.Provider>
    <div><span /></div>
  </Layout>
);
"""
    result = parse("javascript", src)
    targets = {(r.scope, r.target) for r in result.refs}
    assert {("Page", "Layout"), ("Page", "Card"), ("Page", "Ctx.Provider")} <= targets
    assert not any(t in ("div", "span") for _, t in targets)


def test_expression_bodied_arrow_functions_keep_their_references():
    result = parse("javascript", b"const App = () => <Card />;\nconst run = () => go(1);\n")
    refs = {(r.scope, r.target) for r in result.refs}
    assert {("App", "Card"), ("run", "go")} <= refs


def test_functions_assigned_to_objects_and_prototypes():
    src = b"""
var app = exports = module.exports = {};
app.use = function use(fn) { return this.lazyrouter(fn); };
res.send = async (body) => { finish(body); };
View.prototype.lookup = function lookup(name) { return resolve(name); };
module.exports = function handler(req, res) { send(res); };
a.b.c.d = function () {};
this.x = function () {};
app.settings = {};
"""
    result = parse("javascript", src)
    syms = by_name(result)
    assert set(syms) == {"app.use", "res.send", "View.lookup", "handler"}
    assert syms["app.use"].kind == "function" and syms["app.use"].name == "use"
    assert syms["View.lookup"].kind == "method" and syms["View.lookup"].parent_name == "View"
    refs = {(r.scope, r.target) for r in result.refs}
    assert ("res.send", "finish") in refs and ("View.lookup", "resolve") in refs
    assert ("handler", "send") in refs


def test_arrow_function_class_fields_are_methods():
    src = b"class A extends Component { state = {}; handle = (e) => { go(e); }; render() {} }"
    for language in ("javascript", "typescript"):
        syms = by_name(parse(language, src))
        assert set(syms) == {"A", "A.handle", "A.render"}, language
        assert syms["A.handle"].kind == "method"


def test_anonymous_default_exports_are_named_default():
    cases = {
        b"export default function () { a(); }": ("default", "function"),
        b"export default () => <A />;": ("default", "function"),
        b"export default class extends B { render() {} }": ("default", "class"),
        b"module.exports = (req, res) => send(res);": ("default", "function"),
        b"export default function Named() {}": ("Named", "function"),
    }
    for src, (name, kind) in cases.items():
        syms = by_name(parse("javascript", src))
        assert name in syms and syms[name].kind == kind, src
    syms = by_name(parse("javascript", b"export default class extends B { render() {} }"))
    assert "default.render" in syms


def test_functions_in_module_level_objects_are_symbols():
    src = b"""
const api = { get(x) { return f(x); }, post: function (y) {}, put: (z) => 3, n: 1,
  [dynamic]: () => 1, "with-dash": () => 2, nested: { deep() {} } };
module.exports = { create() {}, remove: async () => {} };
export default { data() { return load(); } };
function outer() { const local = { m() {} }; }
let a = 1, b = { skipped() {} };
"""
    syms = by_name(parse("javascript", src))
    assert set(syms) == {
        "api.get",
        "api.post",
        "api.put",
        "api.with-dash",
        "create",
        "remove",
        "default.data",
        "outer",
    }
    assert syms["api.get"].name == "get" and syms["api.get"].kind == "function"
    refs = {(r.scope, r.target) for r in parse("javascript", src).refs}
    assert ("api.get", "f") in refs and ("default.data", "load") in refs


def test_calls_through_parameters_and_local_variables_are_not_references():
    src = b"""
import { useState } from "react";
const express = require("express");
const Hotel = require("../models/Hotel");
const router = express.Router();
const api = { list() { return fetchAll(); } };
const SearchBar = ({ onSearch, config: { cb } }, [first]) => {
  const [data, setData] = useState({});
  const submit = (e) => { e.preventDefault(); onSearch(data); cb(); first(); helper(data); };
  try { run(); } catch (err) { err.log(); }
  api.list(); setData({});
  return <Card onClick={submit} />;
};
function fact(n) { return n ? fact(n - 1) : 1; }
exports.getHotels = async (req, res) => { res.json(await Hotel.find()); };
router.get("/", exports.getHotels);
"""
    refs = {(r.scope, r.target) for r in parse("javascript", src).refs}
    assert {
        ("SearchBar", "useState"),
        ("SearchBar", "helper"),
        ("SearchBar", "run"),
        ("SearchBar", "api.list"),
        ("SearchBar", "Card"),
        ("fact", "fact"),
        ("getHotels", "Hotel.find"),
        (None, "express.Router"),
        ("api.list", "fetchAll"),
    } <= refs
    targets = {t for _, t in refs}
    for local in ("e.preventDefault", "onSearch", "cb", "first", "setData", "err.log"):
        assert local not in targets, local
    assert "res.json" not in targets and "router.get" not in targets


def test_typescript_parameters_are_local_too():
    src = b"function f(this: X, a?: Cb, { b }: T = {}) { a(); b(); g(); }"
    refs = {r.target for r in parse("typescript", src).refs}
    assert refs == {"g"}


def test_javascript_route_registrations_are_symbols():
    src = b"""
const express = require("express");
const axios = require("axios");
const { getHotels, createHotel } = require("./controllers/hotel");
const { protect } = require("./middleware/auth");
const app = express();
const router = express.Router();
app.use(express.json());
app.get("port");
app.use("/api/hotels", router);
router.get("/", getHotels);
router.post(`/`, protect, createHotel);
router.get("/:id", async (req, res) => {
  const hotel = await Hotel.findById(req.params.id);
  res.json(hotel);
});
router.route("/x").get(getHotels).delete(protect, (req, res) => res.send("ok"));
axios.get("/api/hotels", config);
router.get("/", getHotels);
function setup(api) { api.get("/inner", getHotels); }
describe("app", () => {
  const app = express();
  app.get("/in-a-test", getHotels);
});
"""
    result = parse("javascript", src)
    routes = {s.local_name: s for s in result.symbols if s.kind == "route"}
    assert list(routes) == [
        "USE /api/hotels",
        "GET /",
        "POST /",
        "GET /:id",
        "GET|DELETE /x",
        "GET / (2)",
    ]
    assert routes["GET /:id"].signature == 'router.get("/:id", async (req, res) =>'
    assert (routes["GET /:id"].start_line, routes["GET /:id"].end_line) == (13, 16)
    refs = {(r.scope, r.kind, r.target) for r in result.refs}
    assert ("POST /", "uses", "protect") in refs
    assert ("POST /", "uses", "createHotel") in refs
    assert ("GET /:id", "call", "Hotel.findById") in refs
    assert ("GET|DELETE /x", "uses", "getHotels") in refs
    # Handler parameters and the router itself are not dependencies.
    assert not any(t.startswith(("req.", "res.", "router.")) for _, _, t in refs)
    assert "setup" in {s.local_name for s in result.symbols}
