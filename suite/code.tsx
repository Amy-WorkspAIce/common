/**
 * Code blocks for every app that shows Markdown (AMY-187): syntax highlighting for a small set
 * of languages, and ``mermaid`` blocks drawn as diagrams. ``<CodeBlock>`` is for React
 * renderers (react-markdown); ``enhance`` upgrades HTML that is already on the page (Markdown
 * rendered to HTML, saved revisions). Both read the language from a ``language-xxx`` class, the
 * way Markdown renderers and the editors write it.
 */
import hljs from "highlight.js/lib/core";
import bash from "highlight.js/lib/languages/bash";
import css from "highlight.js/lib/languages/css";
import diff from "highlight.js/lib/languages/diff";
import go from "highlight.js/lib/languages/go";
import java from "highlight.js/lib/languages/java";
import javascript from "highlight.js/lib/languages/javascript";
import json from "highlight.js/lib/languages/json";
import markdown from "highlight.js/lib/languages/markdown";
import python from "highlight.js/lib/languages/python";
import rust from "highlight.js/lib/languages/rust";
import sql from "highlight.js/lib/languages/sql";
import typescript from "highlight.js/lib/languages/typescript";
import xml from "highlight.js/lib/languages/xml";
import yaml from "highlight.js/lib/languages/yaml";
import { useMemo } from "react";
import { Diagram, drawInto, isDiagram } from "./diagram";
import "./code.css";

/** The highlight.js grammars the suite registers, by name (for editors that bring lowlight). */
export const HIGHLIGHT_LANGUAGES: Record<string, Parameters<typeof hljs.registerLanguage>[1]> = {
  bash, css, diff, go, java, javascript, json, markdown, python, rust, sql, typescript, xml, yaml,
};
for (const [name, lang] of Object.entries(HIGHLIGHT_LANGUAGES)) hljs.registerLanguage(name, lang);

/** Other names people give those languages (``ts``, ``py``, ``sh``...), to the registered name. */
export const LANGUAGE_ALIASES: Record<string, string> = {
  sh: "bash", shell: "bash", zsh: "bash", console: "bash", js: "javascript", jsx: "javascript",
  mjs: "javascript", ts: "typescript", tsx: "typescript", py: "python", html: "xml", svg: "xml",
  yml: "yaml", md: "markdown", rs: "rust", golang: "go", patch: "diff", jsonc: "json",
};

/** The languages a code block can be marked with, for pickers: highlighted ones and diagrams. */
export const CODE_LANGUAGES = ["mermaid", ...Object.keys(HIGHLIGHT_LANGUAGES), "plaintext"];

/** The language named by a ``language-xxx`` (or ``lang-xxx``) class, or "". */
export function languageOf(className: string | null | undefined): string {
  const m = /(?:^|\s)(?:language|lang)-([\w#+.-]+)/.exec(className || "");
  return m ? m[1].toLowerCase() : "";
}

/** Highlighted HTML for ``code`` in ``language``, or null when the language isn't known. */
export function highlight(code: string, language: string): string | null {
  const name = LANGUAGE_ALIASES[language.toLowerCase()] ?? language.toLowerCase();
  if (!name || !hljs.getLanguage(name)) return null;
  return hljs.highlight(code, { language: name, ignoreIllegals: true }).value;
}

/** A fenced code block: a diagram for ``mermaid``, otherwise highlighted code. */
export function CodeBlock({ code, language }: { code: string; language?: string }) {
  const lang = (language || "").toLowerCase();
  const html = useMemo(() => (isDiagram(lang) ? null : highlight(code, lang)), [code, lang]);
  if (isDiagram(lang)) return <Diagram source={code} />;
  const cls = lang ? `hljs language-${lang}` : "hljs";
  return (
    <pre className="amy-code" data-language={lang || undefined}>
      {html === null ? <code className={cls}>{code}</code> : <code className={cls} dangerouslySetInnerHTML={{ __html: html }} />}
    </pre>
  );
}

/**
 * Upgrade every ``<pre><code class="language-xxx">`` inside ``root``: highlight known languages
 * and draw ``mermaid`` blocks. Safe to call again after the HTML changes.
 */
export function enhance(root: HTMLElement | null): void {
  if (!root) return;
  for (const code of Array.from(root.querySelectorAll<HTMLElement>("pre > code"))) {
    const pre = code.parentElement as HTMLElement;
    if (pre.dataset.enhanced) continue;
    const lang = languageOf(code.className);
    pre.dataset.enhanced = "1";
    if (lang) pre.dataset.language = lang;
    if (isDiagram(lang)) {
      const box = document.createElement("div");
      const source = code.textContent || "";
      pre.replaceWith(box);
      void drawInto(box, source);
      continue;
    }
    const html = highlight(code.textContent || "", lang);
    pre.classList.add("amy-code");
    code.classList.add("hljs");
    if (html !== null) code.innerHTML = html;
  }
}
