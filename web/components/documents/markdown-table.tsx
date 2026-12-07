import { parseMarkdownTable } from "@/lib/documents";

/** Renders a Markdown table produced by the backend (first row = header). */
export function MarkdownTable({ markdown }: { markdown: string }) {
  const [header, ...rows] = parseMarkdownTable(markdown);
  if (!header) return null;
  return (
    <div className="overflow-x-auto rounded-lg border">
      <table className="w-full text-xs">
        <thead className="bg-muted">
          <tr>
            {header.map((cell, i) => (
              <th key={i} className="px-2 py-1.5 text-left font-medium">
                {cell}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, r) => (
            <tr key={r} className="border-t">
              {row.map((cell, c) => (
                <td key={c} className="px-2 py-1.5 align-top">
                  {cell}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
