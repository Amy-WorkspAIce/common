/**
 * Mermaid diagrams for every app that shows Markdown (AMY-187). A fenced block whose language
 * is ``mermaid`` is drawn as a diagram; Mermaid itself is loaded only when a page has one.
 * A diagram that doesn't parse shows its source and the error instead of a blank.
 */
import { useEffect, useState } from "react";
import "./code.css";

type Mermaid = typeof import("mermaid").default;

let loading: Promise<Mermaid> | null = null;
let counter = 0;
let themeUsed = "";

function darkPage(): boolean {
  const set = document.documentElement.getAttribute("data-theme");
  if (set) return set !== "light";
  return window.matchMedia?.("(prefers-color-scheme: dark)").matches ?? false;
}

async function mermaid(): Promise<Mermaid> {
  loading ??= import("mermaid").then((m) => m.default);
  const m = await loading;
  const theme = darkPage() ? "dark" : "default";
  if (theme !== themeUsed) {
    m.initialize({ startOnLoad: false, securityLevel: "strict", theme, fontFamily: "inherit" });
    themeUsed = theme;
  }
  return m;
}

export type DiagramResult = { svg: string; error?: undefined } | { svg?: undefined; error: string };

/** Draw Mermaid source as SVG markup, or say why it can't be drawn. */
export async function renderDiagram(source: string): Promise<DiagramResult> {
  const text = source.trim();
  if (!text) return { error: "The diagram is empty." };
  try {
    const m = await mermaid();
    const { svg } = await m.render(`amy-diagram-${++counter}`, text);
    return { svg };
  } catch (e) {
    document.getElementById(`damy-diagram-${counter}`)?.remove();
    return { error: e instanceof Error ? e.message : String(e) };
  }
}

/** True for the languages drawn as diagrams. */
export function isDiagram(language: string | null | undefined): boolean {
  return (language || "").toLowerCase() === "mermaid";
}

/** Fill ``el`` with the drawn diagram, or with its source and the error. */
export async function drawInto(el: HTMLElement, source: string): Promise<void> {
  el.classList.add("amy-diagram");
  el.dataset.state = "loading";
  const result = await renderDiagram(source);
  if (!el.isConnected) return;
  if (result.svg !== undefined) {
    el.dataset.state = "ok";
    el.innerHTML = result.svg;
    return;
  }
  el.dataset.state = "error";
  el.replaceChildren();
  const note = document.createElement("div");
  note.className = "amy-diagram-error";
  note.textContent = `This diagram can't be drawn: ${result.error}`;
  const pre = document.createElement("pre");
  const code = document.createElement("code");
  code.textContent = source;
  pre.append(code);
  el.append(note, pre);
}

/** A Mermaid diagram as a React element. */
export function Diagram({ source, className }: { source: string; className?: string }) {
  const [result, setResult] = useState<DiagramResult | null>(null);
  useEffect(() => {
    let live = true;
    setResult(null);
    renderDiagram(source).then((r) => live && setResult(r));
    return () => {
      live = false;
    };
  }, [source]);
  const cls = ["amy-diagram", className].filter(Boolean).join(" ");
  if (!result) return <div className={cls} data-state="loading" aria-busy="true" />;
  if (result.svg !== undefined) {
    return <div className={cls} data-state="ok" role="img" dangerouslySetInnerHTML={{ __html: result.svg }} />;
  }
  return (
    <div className={cls} data-state="error">
      <div className="amy-diagram-error">This diagram can't be drawn: {result.error}</div>
      <pre>
        <code>{source}</code>
      </pre>
    </div>
  );
}
