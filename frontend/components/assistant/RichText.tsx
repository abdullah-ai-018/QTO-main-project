import { Fragment, type ReactNode } from "react";

type Block = { kind: "p"; lines: string[] } | { kind: "ul" | "ol"; items: string[] };

/** **bold** only. Everything else stays plain text, and React escapes it, so no HTML can come through. */
function inline(text: string, key: string): ReactNode[] {
  return text.split(/(\*\*[^*\n]+\*\*)/g).map((part, i) =>
    part.length > 4 && part.startsWith("**") && part.endsWith("**")
      ? <strong key={`${key}-${i}`}>{part.slice(2, -2)}</strong>
      : <Fragment key={`${key}-${i}`}>{part}</Fragment>);
}

function toBlocks(text: string): Block[] {
  const blocks: Block[] = [];
  let current: Block | null = null;
  for (const raw of text.replace(/\r\n/g, "\n").split("\n")) {
    const line = raw.trimEnd();
    if (!line.trim()) { current = null; continue; }
    const bullet = /^\s*[-*•]\s+(.*)$/.exec(line);
    const numbered = /^\s*\d+[.)]\s+(.*)$/.exec(line);
    if (bullet || numbered) {
      const kind = bullet ? "ul" : "ol";
      const item = (bullet || numbered)![1];
      if (current && current.kind === kind) current.items.push(item);
      else { current = { kind, items: [item] }; blocks.push(current); }
    } else if (current && current.kind === "p") {
      current.lines.push(line.trim());
    } else {
      current = { kind: "p", lines: [line.trim()] };
      blocks.push(current);
    }
  }
  return blocks;
}

/** Assistant text with paragraphs, line breaks, "- " bullet lists, "1. " lists and **bold**. */
export default function RichText({ text }: { text: string }) {
  return (
    <>
      {toBlocks(text).map((block, b) => {
        if (block.kind === "p") {
          return (
            <p key={b}>
              {block.lines.map((line, i) => (
                <Fragment key={i}>{i > 0 && <br />}{inline(line, `${b}-${i}`)}</Fragment>
              ))}
            </p>
          );
        }
        const Tag = block.kind;
        return <Tag key={b}>{block.items.map((item, i) => <li key={i}>{inline(item, `${b}-${i}`)}</li>)}</Tag>;
      })}
    </>
  );
}
