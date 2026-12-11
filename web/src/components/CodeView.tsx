import { useEffect, useRef } from "react";
import { EditorState, RangeSetBuilder, type Extension } from "@codemirror/state";
import { Decoration, EditorView, lineNumbers, type DecorationSet } from "@codemirror/view";
import { HighlightStyle, syntaxHighlighting } from "@codemirror/language";
import { tags as t } from "@lezer/highlight";
import { python } from "@codemirror/lang-python";
import { javascript } from "@codemirror/lang-javascript";
import { MergeView } from "@codemirror/merge";

function languageFor(lang: string | null | undefined): Extension {
  if (lang === "python") return python();
  if (lang === "typescript") return javascript({ typescript: true });
  if (lang === "tsx") return javascript({ typescript: true, jsx: true });
  if (lang === "javascript") return javascript({ jsx: true });
  return [];
}

// Colours come from CSS variables so the same style works in light and dark themes.
const highlightStyle = HighlightStyle.define([
  { tag: [t.keyword, t.controlKeyword, t.definitionKeyword, t.moduleKeyword, t.operatorKeyword], color: "var(--code-keyword)" },
  { tag: [t.string, t.special(t.string), t.regexp], color: "var(--code-string)" },
  { tag: [t.number, t.bool, t.null, t.atom], color: "var(--code-number)" },
  { tag: [t.comment, t.lineComment, t.blockComment, t.docComment], color: "var(--code-comment)", fontStyle: "italic" },
  { tag: [t.function(t.definition(t.variableName)), t.definition(t.className), t.function(t.propertyName)], color: "var(--code-def)" },
  { tag: [t.typeName, t.className, t.namespace], color: "var(--code-type)" },
  { tag: [t.meta, t.annotation], color: "var(--code-meta)" },
  { tag: [t.tagName, t.attributeName], color: "var(--code-type)" },
]);

const base = (lang: string | null | undefined, numbers = true): Extension[] => [
  EditorState.readOnly.of(true),
  EditorView.editable.of(false),
  numbers ? lineNumbers() : [],
  syntaxHighlighting(highlightStyle),
  languageFor(lang),
  EditorView.theme({ "&": { backgroundColor: "var(--panel)", color: "var(--text)" }, ".cm-gutters": { backgroundColor: "var(--panel-2)", color: "var(--muted)", border: "none" } }),
];

function highlight(doc: EditorState["doc"], from: number, to: number): DecorationSet {
  const b = new RangeSetBuilder<Decoration>();
  const deco = Decoration.line({ class: "cm-symbol-span" });
  for (let n = Math.max(1, from); n <= Math.min(doc.lines, to); n++) b.add(doc.line(n).from, doc.line(n).from, deco);
  return b.finish();
}

/** Read-only CodeMirror view; highlights and scrolls to an optional line span. */
export function CodeView({ code, language, span, firstLine = 1 }: { code: string; language?: string | null; span?: { start_line: number; end_line: number } | null; firstLine?: number }) {
  const host = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!host.current) return;
    const exts = [...base(language, false), lineNumbers({ formatNumber: (n) => String(n + firstLine - 1) })];
    let state = EditorState.create({ doc: code, extensions: exts });
    if (span) {
      const deco = highlight(state.doc, span.start_line - firstLine + 1, span.end_line - firstLine + 1);
      state = EditorState.create({ doc: code, extensions: [...exts, EditorView.decorations.of(deco)] });
    }
    const view = new EditorView({ state, parent: host.current });
    if (span && span.start_line - firstLine + 1 <= state.doc.lines) {
      const line = state.doc.line(Math.max(1, span.start_line - firstLine + 1));
      view.dispatch({ effects: EditorView.scrollIntoView(line.from, { y: "start", yMargin: 40 }) });
    }
    return () => view.destroy();
  }, [code, language, span, firstLine]);
  return <div className="code-host" ref={host} />;
}

/** Side-by-side read-only diff of two code fragments. */
export function SideBySide({ a, b, language }: { a: string; b: string; language?: string | null }) {
  const host = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!host.current) return;
    const view = new MergeView({
      a: { doc: a, extensions: base(language) },
      b: { doc: b, extensions: base(language) },
      parent: host.current,
      collapseUnchanged: { margin: 3, minSize: 6 },
    });
    return () => view.destroy();
  }, [a, b, language]);
  return <div className="code-host" ref={host} style={{ minHeight: 200 }} />;
}
