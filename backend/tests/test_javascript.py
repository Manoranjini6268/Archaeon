from __future__ import annotations

from archaeon.indexing.ingest import IndexOptions, index_repository
from archaeon.services import graph, history
from archaeon.storage import connect


def test_javascript_repository_symbols_and_imports(repo_builder, tmp_path):
    rb = repo_builder
    rb.write(
        "server/utils/price.js",
        "function total(n) { return n * 2; }\nmodule.exports = { total };\n",
    )
    rb.write(
        "server/controllers/booking.js",
        'const { total } = require("../utils/price");\n'
        "async function book(req, res) { res.json({ cost: total(req.body.nights) }); }\n"
        "module.exports = { book };\n",
    )
    rb.write(
        "client/src/components/Card.jsx", "export default function Card() { return <div />; }\n"
    )
    rb.write(
        "client/src/App.jsx",
        'import Card from "./components/Card";\nconst App = () => <Card />;\nexport default App;\n',
    )
    rb.write(
        "server/routes/bookings.js",
        'const express = require("express");\n'
        'const { book } = require("../controllers/booking");\n'
        "const router = express.Router();\n"
        'router.post("/", limit, book);\n'
        "module.exports = router;\n",
    )
    rb.write("client/src/pages/About.jsx", "export default () => <Card />;\n")
    rb.write(
        "client/src/api.js",
        'export const api = { list() { return fetch("/x"); }, save: (d) => post(d) };\n',
    )
    rb.write(
        "client/src/Router.jsx",
        'import About from "./pages/About";\nimport { api } from "./api";\n'
        "export function Router() { api.list(); return <About />; }\n",
    )
    rb.write("server/middleware/log.js", "module.exports = (req, res, next) => next();\n")
    rb.write(
        "server/app.js",
        'const log = require("./middleware/log");\nfunction start(app) { app.use(log); }\n',
    )
    rb.write(
        "server/models/Hotel.js",
        'const mongoose = require("mongoose");\n'
        'module.exports = mongoose.model("Hotel", new mongoose.Schema({}));\n',
    )
    rb.write(
        "server/controllers/hotel.js",
        'const Hotel = require("../models/Hotel");\n'
        "exports.list = async (req, res) => { res.json(await Hotel.find()); };\n",
    )
    rb.write(
        "server/routes/hotels.js",
        'const express = require("express");\n'
        'const { list } = require("../controllers/hotel");\n'
        'const Hotel = require("../models/Hotel");\n'
        "const router = express.Router();\n"
        'router.get("/", list);\n'
        'router.get("/:id", async (req, res) => {\n'
        "  res.json(await Hotel.findById(req.params.id));\n"
        "});\n"
        "module.exports = router;\n",
    )
    rb.write(
        "server/index.js",
        'const express = require("express");\n'
        'const hotels = require("./routes/hotels");\n'
        "const app = express();\n"
        "app.use(express.json());\n"
        'app.use("/api/hotels", hotels);\n'
        'app.use("/api/bookings", require("./routes/bookings"));\n'
        'app.get("port");\n',
    )
    rb.write(
        "client/src/routes.js",
        'import hotels from "../../server/routes/hotels";\nexport function mount() { return hotels; }\n',
    )
    rb.write("client/dist/app.min.js", "function ignored(){}\n")
    sha = rb.commit("Add booking app")

    conn = connect(tmp_path / "js.sqlite3")
    stats = index_repository(conn, rb.path, IndexOptions(max_commits=None))
    rid = stats.repository_id
    symbols = {s["qualified_name"]: s for s in history.list_symbols(conn, rid, sha)["symbols"]}
    assert {
        "server/utils/price:total",
        "server/controllers/booking:book",
        "client/src/components/Card:Card",
        "client/src/App:App",
    } <= set(symbols)
    assert not any("ignored" in q for q in symbols)

    book = symbols["server/controllers/booking:book"]
    g = graph.neighborhood(conn, rid, sha, str(book["version_id"]), depth=1)
    targets = {n["id"]: n for n in g["nodes"]}
    calls = [e for e in g["edges"] if e["type"] == "calls" and e["resolved"]]
    assert any(
        targets[e["target"]].get("qualified_name") == "server/utils/price:total" for e in calls
    ), g["edges"]

    app = symbols["client/src/App:App"]
    g = graph.neighborhood(conn, rid, sha, str(app["version_id"]), depth=1)
    names = {n["id"]: n.get("qualified_name") for n in g["nodes"]}
    rendered = [e for e in g["edges"] if e["type"] == "calls" and e["resolved"]]
    assert any(names[e["target"]] == "client/src/components/Card:Card" for e in rendered)

    # The route passes the controller by name; the unknown "limit" adds no edge.
    g = graph.neighborhood(conn, rid, sha, str(book["version_id"]), depth=1)
    users = [
        e
        for e in g["edges"]
        if e["type"] == "uses" and e["target"].endswith(str(book["version_id"]))
    ]
    assert [e["evidence"]["path"] for e in users] == ["server/routes/bookings.js"], g["edges"]
    full = graph.neighborhood(conn, rid, sha, None)
    assert not any(e["target"] == "u:limit" for e in full["edges"])

    def linked(qname):
        g = graph.neighborhood(conn, rid, sha, str(symbols[qname]["version_id"]), depth=1)
        names = {n["id"]: n.get("qualified_name") for n in g["nodes"]}
        return {(e["type"], names.get(e["target"])) for e in g["edges"] if e["resolved"]}

    assert {"client/src/pages/About:default", "client/src/api:api.list"} <= set(symbols)
    router = linked("client/src/Router:Router")
    assert ("calls", "client/src/pages/About:default") in router
    assert ("calls", "client/src/api:api.list") in router
    assert ("uses", "server/middleware/log:default") in linked("server/app:start")

    # Members of a required module that are not symbols still link to the module;
    # parameters such as res add no edge.
    list_id = str(symbols["server/controllers/hotel:list"]["version_id"])
    g = graph.neighborhood(conn, rid, sha, list_id, depth=1)
    calls = {(e["target"], e["resolved"]) for e in g["edges"] if e["type"] == "calls"}
    assert ("m:server/models/Hotel.js", True) in calls, g["edges"]
    assert not any("res.json" in e["target"] for e in g["edges"])

    overview = graph.neighborhood(conn, rid, sha, None)
    imports = {(e["source"], e["target"]) for e in overview["edges"] if e["type"] == "imports"}
    assert ("m:server/controllers/booking.js", "m:server/utils/price.js") in imports
    assert ("m:client/src/App.jsx", "m:client/src/components/Card.jsx") in imports

    # Route registrations are symbols whose dependencies are their handlers.
    routes = {q: s["kind"] for q, s in symbols.items() if s["kind"] == "route"}
    assert routes == {
        "server/routes/bookings:POST /": "route",
        "server/routes/hotels:GET /": "route",
        "server/routes/hotels:GET /:id": "route",
        "server:USE /api/hotels": "route",
        "server:USE /api/bookings": "route",
    }, routes
    assert ("uses", "server/controllers/booking:book") in linked("server/routes/bookings:POST /")
    assert ("uses", "server/controllers/hotel:list") in linked("server/routes/hotels:GET /")
    g = graph.neighborhood(
        conn, rid, sha, str(symbols["server/routes/hotels:GET /:id"]["version_id"]), depth=1
    )
    targets = {(e["type"], e["target"]) for e in g["edges"] if e["resolved"]}
    assert ("calls", "m:server/models/Hotel.js") in targets, g["edges"]
    assert not any("res.json" in e["target"] or "req." in e["target"] for e in g["edges"])
    g = graph.neighborhood(
        conn, rid, sha, str(symbols["server:USE /api/hotels"]["version_id"]), depth=1
    )
    assert ("uses", "m:server/routes/hotels.js") in {
        (e["type"], e["target"]) for e in g["edges"] if e["resolved"]
    }, g["edges"]
    # A default import of a routes file is the module, not one of its routes.
    g = graph.neighborhood(
        conn, rid, sha, str(symbols["client/src/routes:mount"]["version_id"]), depth=1
    )
    assert not any(
        str(symbols["server/routes/hotels:GET /"]["version_id"]) in e["target"] for e in g["edges"]
    )
    g = graph.neighborhood(
        conn, rid, sha, str(symbols["server:USE /api/bookings"]["version_id"]), depth=1
    )
    assert ("uses", "m:server/routes/bookings.js") in {
        (e["type"], e["target"]) for e in g["edges"] if e["resolved"]
    }, g["edges"]
