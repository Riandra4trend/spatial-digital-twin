import type { ReactNode } from "react";

const MAX_ITEMS = 60;

function Scalar({ value }: { value: unknown }) {
  if (value === null || value === undefined) return <span className="j-null">null</span>;
  if (typeof value === "string") return <span className="j-str">{`"${value}"`}</span>;
  if (typeof value === "number") return <span className="j-num">{Number.isInteger(value) ? value : Number(value.toFixed(4))}</span>;
  if (typeof value === "boolean") return <span className="j-bool">{String(value)}</span>;
  return <span>{String(value)}</span>;
}

/** Short preview of a collapsed object or array ("{ 4 keys }", "[ 36 items ]"). */
function preview(value: object): string {
  if (Array.isArray(value)) return `[ ${value.length} item${value.length === 1 ? "" : "s"} ]`;
  const n = Object.keys(value).length;
  return `{ ${n} key${n === 1 ? "" : "s"} }`;
}

function Node({ name, value, depth, open }: { name?: ReactNode; value: unknown; depth: number; open: number }) {
  const label = name !== undefined && <span className="j-key">{name}: </span>;
  if (value === null || typeof value !== "object") {
    return <div className="j-row">{label}<Scalar value={value} /></div>;
  }
  const entries: [string, unknown][] = Array.isArray(value) ? value.map((v, i) => [String(i), v]) : Object.entries(value);
  if (!entries.length) return <div className="j-row">{label}<span className="j-null">{Array.isArray(value) ? "[]" : "{}"}</span></div>;
  // short arrays of numbers stay on one line ([x, y, z] coordinates)
  if (Array.isArray(value) && value.length <= 4 && value.every((v) => typeof v === "number" || v === null)) {
    return (
      <div className="j-row">{label}[{value.map((v, i) => <span key={i}>{i > 0 && ", "}<Scalar value={v} /></span>)}]</div>
    );
  }
  return (
    <details className="j-node" open={depth < open}>
      <summary>{label}<span className="j-preview">{preview(value)}</span></summary>
      <div className="j-children">
        {entries.slice(0, MAX_ITEMS).map(([k, v]) => <Node key={k} name={k} value={v} depth={depth + 1} open={open} />)}
        {entries.length > MAX_ITEMS && <div className="j-row j-more">… {entries.length - MAX_ITEMS} more</div>}
      </div>
    </details>
  );
}

/** Collapsible, syntax-coloured JSON (the first `open` levels start expanded). */
export function JsonView({ data, open = 1 }: { data: unknown; open?: number }) {
  return <div className="j-view mono">{<Node value={data} depth={0} open={open} />}</div>;
}
