import React from "react";

const SAFE_URL_RE = /^https?:\/\//i;

/** Render inline markdown: `code`, [label](https://...), **bold**, and *italic*. */
function renderInline(line: string): React.ReactNode[] {
  const nodes: React.ReactNode[] = [];
  const regex = /(`([^`]+?)`|\[([^\]]+)\]\(([^)\s]+)\)|\*\*(.+?)\*\*|\*(.+?)\*)/g;
  let last = 0;
  let match: RegExpExecArray | null;

  while ((match = regex.exec(line)) !== null) {
    if (match.index > last) nodes.push(line.slice(last, match.index));
    if (match[2] !== undefined) {
      nodes.push(
        <code
          key={match.index}
          className="rounded bg-white/10 px-1 py-0.5 font-mono text-[0.82em] text-brand-accent"
        >
          {match[2]}
        </code>
      );
    } else if (match[3] !== undefined && match[4] !== undefined) {
      const label = match[3];
      const url = match[4];
      if (SAFE_URL_RE.test(url)) {
        nodes.push(
          <a
            key={match.index}
            href={url}
            target="_blank"
            rel="noopener noreferrer"
            className="text-brand-accent underline hover:brightness-110"
          >
            {label}
          </a>
        );
      } else {
        nodes.push(label);
      }
    } else if (match[5] !== undefined) {
      nodes.push(<strong key={match.index}>{match[5]}</strong>);
    } else if (match[6] !== undefined) {
      nodes.push(<em key={match.index}>{match[6]}</em>);
    }
    last = regex.lastIndex;
  }
  if (last < line.length) nodes.push(line.slice(last));
  return nodes;
}

export function FormatAi({ text }: { text: string }) {
  if (!text) return null;
  const lines = text.split("\n");
  const elements: React.ReactNode[] = [];
  let ulItems: React.ReactNode[] = [];
  let olItems: React.ReactNode[] = [];
  let listKey = 0;
  let inCodeBlock = false;
  let codeLines: string[] = [];

  const flushLists = () => {
    if (ulItems.length > 0) {
      elements.push(
        <ul key={`ul-${listKey}`} className="ml-4 list-disc space-y-0.5">
          {ulItems}
        </ul>
      );
      ulItems = [];
      listKey++;
    }
    if (olItems.length > 0) {
      elements.push(
        <ol key={`ol-${listKey}`} className="ml-4 list-decimal space-y-0.5">
          {olItems}
        </ol>
      );
      olItems = [];
      listKey++;
    }
  };

  lines.forEach((line, i) => {
    if (line.trimStart().startsWith("```")) {
      flushLists();
      if (!inCodeBlock) {
        inCodeBlock = true;
        codeLines = [];
      } else {
        elements.push(
          <pre
            key={`pre-${i}`}
            className="my-2 overflow-x-auto rounded-brand-sm border border-brand-border bg-black/40 p-3 font-mono text-xs text-brand-text-bright"
          >
            <code>{codeLines.join("\n")}</code>
          </pre>
        );
        inCodeBlock = false;
        codeLines = [];
      }
      return;
    }

    if (inCodeBlock) {
      codeLines.push(line);
      return;
    }

    if (line.startsWith("- ") || line.startsWith("* ")) {
      if (olItems.length > 0) flushLists();
      ulItems.push(<li key={i}>{renderInline(line.slice(2))}</li>);
      return;
    }

    const orderedMatch = line.match(/^\d+\.\s+(.*)$/);
    if (orderedMatch) {
      if (ulItems.length > 0) flushLists();
      olItems.push(<li key={i}>{renderInline(orderedMatch[1])}</li>);
      return;
    }

    flushLists();
    if (line.startsWith("### ")) {
      elements.push(
        <h3 key={i} className="text-[0.9rem] font-semibold text-brand-text-bright mt-3 mb-1">
          {renderInline(line.slice(4))}
        </h3>
      );
    } else if (line.startsWith("## ")) {
      elements.push(
        <h2 key={i} className="text-[0.95rem] font-semibold text-brand-text-bright mt-3 mb-1">
          {renderInline(line.slice(3))}
        </h2>
      );
    } else if (line.startsWith("# ")) {
      elements.push(
        <h1 key={i} className="text-[1rem] font-semibold text-brand-text-bright mt-3 mb-1">
          {renderInline(line.slice(2))}
        </h1>
      );
    } else {
      elements.push(
        <p key={i} className="my-1.5">
          {line ? renderInline(line) : <br />}
        </p>
      );
    }
  });

  if (inCodeBlock && codeLines.length > 0) {
    elements.push(
      <pre
        key="pre-eof"
        className="my-2 overflow-x-auto rounded-brand-sm border border-brand-border bg-black/40 p-3 font-mono text-xs text-brand-text-bright"
      >
        <code>{codeLines.join("\n")}</code>
      </pre>
    );
  }
  flushLists();
  return <>{elements}</>;
}
