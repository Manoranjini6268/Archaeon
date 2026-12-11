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

    overview = graph.neighborhood(conn, rid, sha, None)
    imports = {(e["source"], e["target"]) for e in overview["edges"] if e["type"] == "imports"}
    assert ("m:server/controllers/booking.js", "m:server/utils/price.js") in imports
    assert ("m:client/src/App.jsx", "m:client/src/components/Card.jsx") in imports
