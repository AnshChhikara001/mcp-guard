/** The Agent's recorded replies, drawn from their markdown. */
import { Fragment } from "react";

const bold = (text: string) =>
  text.split("**").map((part, i) => (i % 2 ? <b key={i}>{part}</b> : <Fragment key={i}>{part}</Fragment>));
const cellsOf = (line: string) => line.split("|").slice(1, -1).map((cell) => cell.trim());

/** Only the markdown the recorded replies use: paragraphs, **bold** and tables. */
export function Markdown({ text }: { text: string }) {
  return text.split(/\n\n+/).map((block, i) => {
    if (!block.startsWith("|")) return <p key={i} className="m-0 mb-2 whitespace-pre-line last:mb-0">{bold(block)}</p>;
    const [head = "", , ...rows] = block.split("\n"); // the second line is the table's rule
    return (
      <table key={i} className="mb-2 w-full border-collapse text-left text-xs">
        <thead>
          <tr className="border-b border-grid">
            {cellsOf(head).map((cell, c) => <th key={c} className="py-1 pr-3 font-semibold whitespace-nowrap">{cell}</th>)}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, r) => (
            <tr key={r} className="border-b border-grid">
              {cellsOf(row).map((cell, c) => <td key={c} className="py-1 pr-3 whitespace-nowrap">{cell}</td>)}
            </tr>
          ))}
        </tbody>
      </table>
    );
  });
}
