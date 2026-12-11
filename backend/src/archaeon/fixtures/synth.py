"""Synthetic Git history with labeled ground truth for evaluating Archaeon.

The generator builds a small Python package through scripted commits (edits, renames,
moves, file renames, splits, merges, deletions, a branch merge and deliberately
ambiguous clones) and records every non-identical symbol transition as a label, plus
historical questions with expected evidence commits and dependency edges at HEAD.

Usage: ``python -m archaeon.fixtures.synth OUT_DIR [--scale N --commits K]``.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import shutil
import stat
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

PKG = "shop"


def rmtree(path: Path) -> None:
    """Remove a directory, including Git's read-only object files on Windows."""

    def _retry(func, target, _exc):
        os.chmod(target, stat.S_IWRITE)
        func(target)

    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=_retry)
    else:
        shutil.rmtree(path, onerror=_retry)


_ENV = {
    "GIT_AUTHOR_NAME": "Fixture Bot",
    "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
    "GIT_COMMITTER_NAME": "Fixture Bot",
    "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
    "GIT_CONFIG_NOSYSTEM": "1",
}

REASONS = [
    "negative quantities produced refunds larger than the original order",
    "the payment provider rejects amounts with more than two decimals",
    "a customer report showed duplicate rows in the nightly export",
    "it is required by the new tax regulation for invoices",
    "the previous rounding caused off-by-one cent errors",
    "empty carts crashed the checkout page",
    "stale tokens allowed sessions to outlive a password reset",
    "large catalogs made the old loop quadratic",
]


@dataclass
class Func:
    name: str
    params: list[str]
    body: list[str]
    calls: list[tuple[str, str]] = field(default_factory=list)  # (module, function)

    def render(self, module: str) -> str:
        lines = [f"def {self.name}({', '.join(self.params)}):"]
        for target_module, target in self.calls:
            alias = target if target_module == module else target
            lines.append(f"    _{target} = {alias}({self.params[0] if self.params else 1})")
        lines += [f"    {b}" for b in self.body]
        return "\n".join(lines) + "\n"


class Generator:
    def __init__(self, out: Path, seed: int = 7):
        self.out = out
        self.rng = random.Random(seed)  # noqa: S311 - deterministic fixture data
        self.modules: dict[str, list[Func]] = {}
        self.labels: list[dict] = []
        self.questions: list[dict] = []
        self.commits: list[str] = []
        self.tick = 0
        self.counter = 0

    # -- git --------------------------------------------------------------------------

    def git(self, *args: str) -> str:
        self.tick += 1
        env = {**os.environ, **_ENV}
        stamp = f"2025-01-{1 + self.tick // 1440 % 28:02d}T{self.tick // 60 % 24:02d}:{self.tick % 60:02d}:00+00:00"
        env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = stamp
        proc = subprocess.run(
            ["git", "-C", str(self.out), *args], capture_output=True, env=env, check=True
        )
        return proc.stdout.decode()

    def path(self, module: str) -> str:
        return f"{PKG}/{module}.py"

    def write_all(self) -> None:
        pkg = self.out / PKG
        pkg.mkdir(parents=True, exist_ok=True)
        (pkg / "__init__.py").write_text("", encoding="utf-8", newline="\n")
        for module, funcs in self.modules.items():
            imports = sorted({(m, t) for f in funcs for m, t in f.calls if m != module})
            header = "".join(f"from {PKG}.{m} import {t}\n" for m, t in imports)
            if module in ("report", "reporting"):
                header = "import json\n" + header
            text = (
                header + ("\n\n" if header else "") + "\n\n".join(f.render(module) for f in funcs)
            )
            (pkg / f"{module}.py").write_text(text, encoding="utf-8", newline="\n")

    def commit(self, message: str) -> int:
        self.write_all()
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", message)
        self.commits.append(self.git("rev-parse", "HEAD").strip())
        return len(self.commits) - 1

    # -- content helpers --------------------------------------------------------------

    def body(self, size: int) -> list[str]:
        self.counter += 1
        n = self.counter
        lines = []
        for i in range(size):
            a, b = self.rng.randint(2, 97), self.rng.randint(2, 97)
            op = self.rng.choice(["+", "-", "*", "//", "%"])
            lines.append(f"step_{n}_{i} = ({a} {op} {b}) + len(str({a * b}))")
        lines.append("return " + " + ".join(f"step_{n}_{i}" for i in range(size)))
        return lines

    def new_func(self, name: str, size: int = 8, params: list[str] | None = None) -> Func:
        return Func(name=name, params=params or ["value"], body=self.body(size))

    def find(self, module: str, name: str) -> Func:
        return next(f for f in self.modules[module] if f.name == name)

    def label(
        self,
        commit: int,
        kind: str,
        frm: tuple[str, str] | None,
        to: tuple[str, str] | None,
        expect_high: bool = True,
        note: str = "",
    ) -> None:
        self.labels.append(
            {
                "commit": commit,
                "kind": kind,
                "from": {"path": self.path(frm[0]), "name": frm[1]} if frm else None,
                "to": {"path": self.path(to[0]), "name": to[1]} if to else None,
                "expect_high_confidence": expect_high,
                "note": note,
            }
        )

    def question(
        self, commit: int, text: str, documented: bool, keywords: list[str], at_head: bool = False
    ) -> None:
        """A question whose answer is commit ``commit``; asked at that commit or at HEAD."""
        self.questions.append(
            {
                "commit": commit,
                "question": text,
                "documented": documented,
                "keywords": keywords,
                "at_head": at_head,
            }
        )

    # -- scenario ---------------------------------------------------------------------

    def build(self) -> dict:
        if self.out.exists():
            rmtree(self.out)
        self.out.mkdir(parents=True)
        self.git("init", "-q", "-b", "main")
        self.git("config", "core.autocrlf", "false")

        names = {
            "cart": ["add_item", "remove_item", "cart_total", "apply_coupon", "merge_carts"],
            "pricing": ["base_price", "tax_for", "round_money", "discount_rate", "currency_rate"],
            "auth": [
                "check_token",
                "hash_password",
                "issue_session",
                "revoke_session",
                "token_age",
            ],
            "inventory": ["stock_level", "reserve_stock", "release_stock"],
            "util": ["clamp", "chunked", "slugify", "parse_sku", "format_money", "normalize_code"],
            "report": ["daily_sales", "export_rows", "top_products"],
        }
        for module, fnames in names.items():
            self.modules[module] = [self.new_func(n, 8 + i % 3) for i, n in enumerate(fnames)]
        # Call structure used for dependency evaluation.
        self.find("cart", "cart_total").calls = [("pricing", "base_price"), ("pricing", "tax_for")]
        self.find("pricing", "tax_for").calls = [("pricing", "round_money")]
        self.find("report", "daily_sales").calls = [
            ("util", "format_money"),
            ("cart", "cart_total"),
        ]
        self.find("report", "export_rows").calls = [("util", "clamp")]
        self.find("auth", "issue_session").calls = [("auth", "check_token")]
        self.find("report", "top_products").body.insert(0, "payload = json.dumps(value)")
        self.commit("Initial shop package")

        # 1. Body modifications, half with documented reasons.
        targets = [
            ("cart", "add_item"),
            ("cart", "apply_coupon"),
            ("pricing", "discount_rate"),
            ("auth", "hash_password"),
            ("auth", "token_age"),
            ("util", "chunked"),
            ("util", "parse_sku"),
            ("pricing", "currency_rate"),
            ("cart", "remove_item"),
            ("auth", "revoke_session"),
        ]
        for i, (module, name) in enumerate(targets):
            f = self.find(module, name)
            f.body.insert(1, f"guard_{i} = max(0, {i + 3}) if value else {i}")
            documented = i % 3 != 2
            if documented:
                reason = REASONS[i % len(REASONS)]
                msg = f"Guard {name} inputs\n\nAdd an input guard to {name} because {reason}."
                kw = reason.split()[:3]
            else:
                msg = f"Update {name}"
                kw = []
            c = self.commit(msg)
            self.label(c, "modified", (module, name), (module, name))
            self.question(c, f"Why was {name} changed to add a guard?", documented, kw)

        # 2. Renames within a file (body unchanged).
        for module, old, new in [
            ("util", "slugify", "make_slug"),
            ("auth", "revoke_session", "end_session"),
            ("inventory", "reserve_stock", "hold_stock"),
            ("cart", "merge_carts", "combine_carts"),
            ("pricing", "currency_rate", "fx_rate"),
        ]:
            f = self.find(module, old)
            f.name = new
            c = self.commit(
                f"Rename {old} to {new}\n\nThe old name was misleading; renamed to match the domain glossary."
            )
            self.label(c, "renamed", (module, old), (module, new))
            self.question(c, f"Why was {old} renamed to {new}?", True, ["glossary"])

        # 3. Moves across files (body unchanged).
        for src, name, dst in [
            ("util", "parse_sku", "inventory"),
            ("cart", "remove_item", "inventory"),
            ("auth", "token_age", "util"),
            ("pricing", "discount_rate", "cart"),
            ("util", "chunked", "report"),
        ]:
            f = self.find(src, name)
            self.modules[src].remove(f)
            self.modules[dst].append(f)
            c = self.commit(f"Move {name} into {dst}")
            self.label(c, "moved", (src, name), (dst, name))
            self.question(c, f"Why was {name} moved to {dst}?", False, [])

        # 4. Move with a small modification.
        for src, name, dst in [
            ("auth", "hash_password", "util"),
            ("cart", "apply_coupon", "pricing"),
            ("inventory", "release_stock", "cart"),
        ]:
            f = self.find(src, name)
            self.modules[src].remove(f)
            f.body[-1] = f.body[-1] + " + 1"
            self.modules[dst].append(f)
            c = self.commit(
                f"Relocate {name} to {dst} and adjust result\n\nDone to fix an off-by-one reported in support."
            )
            self.label(c, "moved", (src, name), (dst, name))
            self.question(c, f"Why did {name} move to {dst}?", True, ["off-by-one"])

        # 5. Rename with a small modification (same file).
        for module, old, new in [
            ("util", "normalize_code", "canonical_code"),
            ("cart", "add_item", "put_item"),
        ]:
            f = self.find(module, old)
            f.name = new
            f.body.insert(0, "value = value or 0")
            c = self.commit(f"Rename {old} to {new} and default empty input")
            self.label(
                c,
                "renamed",
                (module, old),
                (module, new),
                expect_high=False,
                note="rename plus body change: medium confidence is acceptable",
            )
            self.question(c, f"Why was {old} renamed to {new}?", False, [])

        # 6. File rename without content change (report has no inbound imports).
        report_funcs = [f.name for f in self.modules["report"]]
        self.git("mv", self.path("report"), self.path("reporting"))
        self.modules["reporting"] = self.modules.pop("report")
        self.write_all()
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "Rename report module to reporting")
        self.commits.append(self.git("rev-parse", "HEAD").strip())
        c = len(self.commits) - 1
        for name in report_funcs:
            self.label(c, "file_renamed", ("report", name), ("reporting", name))

        # 7. Splits: one function becomes two halves.
        for module, name in [("auth", "end_session"), ("cart", "combine_carts")]:
            f = self.find(module, name)
            f.body = self.body(16)
            c = self.commit(f"Expand {name}")
            self.label(
                c,
                "modified",
                (module, name),
                (module, name),
                expect_high=True,
                note="body rewritten before split (still same name)",
            )
            half = len(f.body) // 2
            a = Func(f"{name}_prepare", list(f.params), f.body[:half] + ["return 0"])
            b = Func(f"{name}_finish", list(f.params), f.body[half:-1] + ["return 0"])
            idx = self.modules[module].index(f)
            self.modules[module][idx : idx + 1] = [a, b]
            c = self.commit(f"Split {name} into prepare and finish steps")
            self.label(c, "split", (module, name), (module, a.name), expect_high=False)
            self.label(c, "split", (module, name), (module, b.name), expect_high=False)
            self.question(c, f"Why was {name} split?", False, [])

        # 8. Merges: two functions become one.
        for module, n1, n2, new in [
            ("pricing", "fx_rate", "apply_coupon", "price_adjustments"),
            ("inventory", "stock_level", "hold_stock", "stock_summary"),
        ]:
            f1, f2 = self.find(module, n1), self.find(module, n2)
            merged = Func(new, ["value"], f1.body[:-1] + f2.body[:-1] + ["return 0"])
            idx = self.modules[module].index(f1)
            self.modules[module].remove(f1)
            self.modules[module].remove(f2)
            self.modules[module].insert(idx, merged)
            c = self.commit(f"Merge {n1} and {n2} into {new}")
            self.label(c, "merged", (module, n1), (module, new), expect_high=False)
            self.label(c, "merged", (module, n2), (module, new), expect_high=False)
            self.question(c, f"Why were {n1} and {n2} merged?", False, [])

        # 9. Branch with a merge commit.
        self.git("checkout", "-q", "-b", "feature/limits")
        f = self.find("util", "clamp")
        f.body.insert(0, "limit = 1000")
        c_branch = self.commit("Cap clamp at 1000\n\nPrevents overflow in the pricing grid.")
        self.label(c_branch, "modified", ("util", "clamp"), ("util", "clamp"))
        self.question(c_branch, "Why was clamp capped?", True, ["overflow"])
        # Asked again at HEAD, after the merge commit also touched clamp.
        self.question(c_branch, "Why was clamp capped?", True, ["overflow"], at_head=True)
        self.git("checkout", "-q", "main")
        clamp_state = list(f.body)
        f.body.pop(0)  # main does not have the branch change yet
        g = self.find("auth", "check_token")
        g.body.insert(0, "now = 0")
        c_main = self.commit(
            "Check token expiry against injected clock\n\nSo that tests can control time."
        )
        self.label(c_main, "modified", ("auth", "check_token"), ("auth", "check_token"))
        self.question(c_main, "Why does check_token use an injected clock?", True, ["clock"])
        self.git("merge", "-q", "--no-ff", "feature/limits", "-m", "Merge branch 'feature/limits'")
        self.commits.append(self.git("rev-parse", "HEAD").strip())
        c_merge = len(self.commits) - 1
        f.body = clamp_state
        self.label(
            c_merge,
            "modified",
            ("util", "clamp"),
            ("util", "clamp"),
            note="relative to first parent",
        )
        self.label(
            c_merge,
            "modified",
            ("auth", "check_token"),
            ("auth", "check_token"),
            note="relative to second parent",
        )

        # 10. Deleted file: lineage must end, not jump elsewhere.
        deleted = [fn.name for fn in self.modules["inventory"]]
        self.git("rm", "-q", self.path("inventory"))
        self.modules.pop("inventory")
        self.write_all()
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "Drop inventory module")
        self.commits.append(self.git("rev-parse", "HEAD").strip())
        c = len(self.commits) - 1
        for name in deleted:
            self.label(c, "deleted", ("inventory", name), None, expect_high=False)

        # 11. Ambiguous clones: two identical bodies replaced by one copy elsewhere.
        shared = self.body(9)
        self.modules["util"].append(Func("legacy_a", ["value"], list(shared)))
        self.modules["util"].append(Func("legacy_b", ["value"], list(shared)))
        self.commit("Add legacy helpers")
        self.modules["util"] = [
            fn for fn in self.modules["util"] if fn.name not in ("legacy_a", "legacy_b")
        ]
        self.modules["cart"].append(Func("legacy", ["value"], list(shared)))
        c = self.commit("Consolidate legacy helpers")
        self.label(c, "ambiguous", ("util", "legacy_a"), ("cart", "legacy"), expect_high=False)
        self.label(c, "ambiguous", ("util", "legacy_b"), ("cart", "legacy"), expect_high=False)

        # Undocumented-motivation questions about stable functions.
        self.question(0, "Why does tax_for call round_money?", False, [])

        dependency_truth = sorted(
            {
                (f"{PKG}.{module}.{fn.name}", f"{PKG}.{tm}.{t}")
                for module, funcs in self.modules.items()
                for fn in funcs
                for tm, t in fn.calls
            }
        )
        shas = self.commits
        return {
            "schema": "archaeon.fixture/v1",
            "commits": shas,
            "labels": [lab | {"commit_sha": shas[lab["commit"]]} for lab in self.labels],
            "questions": [
                q
                | {
                    "commit_sha": shas[q["commit"]],
                    "revision_sha": shas[-1] if q["at_head"] else shas[q["commit"]],
                }
                for q in self.questions
            ],
            "dependency_truth": [list(p) for p in dependency_truth],
        }


def generate(out: str | Path, seed: int = 7) -> dict:
    out = Path(out).resolve()
    gen = Generator(out, seed)
    truth = gen.build()
    (out.parent / f"{out.name}.labels.json").write_text(
        json.dumps(truth, indent=2), encoding="utf-8"
    )
    return truth


def generate_scaled(
    out: str | Path, modules: int = 100, funcs: int = 40, commits: int = 500, seed: int = 11
) -> dict:
    """A larger random history for performance benchmarks (no labels)."""
    out = Path(out).resolve()
    gen = Generator(out, seed)
    if out.exists():
        rmtree(out)
    out.mkdir(parents=True)
    gen.git("init", "-q", "-b", "main")
    gen.git("config", "core.autocrlf", "false")
    for m in range(modules):
        gen.modules[f"mod{m:03d}"] = [gen.new_func(f"f{m:03d}_{i:02d}", 10) for i in range(funcs)]
    gen.commit("Initial scaled package")
    for i in range(commits - 1):
        module = gen.rng.choice(list(gen.modules))
        f = gen.rng.choice(gen.modules[module])
        op = gen.rng.random()
        if op < 0.75:
            f.body.insert(0, f"tweak_{i} = {i}")
            msg = f"Tweak {f.name}"
        elif op < 0.9:
            dst = gen.rng.choice(list(gen.modules))
            if dst != module:
                gen.modules[module].remove(f)
                gen.modules[dst].append(f)
            msg = f"Move {f.name} to {dst}"
        else:
            f.name = f"{f.name}_r{i}"
            msg = f"Rename to {f.name}"
        gen.commit(msg)
    loc = sum(
        len((out / PKG / f"{m}.py").read_text(encoding="utf-8").splitlines()) for m in gen.modules
    )
    return {"commits": len(gen.commits), "modules": modules, "loc": loc}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out")
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument(
        "--scaled", action="store_true", help="generate an unlabeled benchmark repo"
    )
    parser.add_argument("--modules", type=int, default=100)
    parser.add_argument("--funcs", type=int, default=40)
    parser.add_argument("--commits", type=int, default=500)
    args = parser.parse_args()
    if args.scaled:
        info = generate_scaled(args.out, args.modules, args.funcs, args.commits)
        print(json.dumps(info))
    else:
        truth = generate(args.out, args.seed)
        print(
            f"{len(truth['commits'])} commits, {len(truth['labels'])} labels, "
            f"{len(truth['questions'])} questions -> {args.out}"
        )


if __name__ == "__main__":
    main()
