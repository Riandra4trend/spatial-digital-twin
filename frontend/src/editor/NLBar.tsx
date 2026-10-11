import { Check, CircleCheck, Info, Sparkles, TriangleAlert, WandSparkles, X } from "lucide-react";
import { useState } from "react";

import { api } from "../api/client";
import type { Layout } from "../api/types";
import { plural } from "../lib/format";
import { useEditor } from "../store/editor";
import { toast } from "../store/toast";

export interface NLPreview { layout: Layout; explanation: string; engine: string; newViolations: number; added: string[]; moved: string[]; removedLayout: Layout }

interface NLEditResult {
  ok: boolean;
  layout: Layout;
  explanation: string;
  engine: string;
  new_violations: unknown[];
  diff: { objects: { added: string[]; moved: { id: string }[] } };
  error?: string;
  hint?: string;
}

const ENGINE_LABEL: Record<string, string> = { gemini: "Gemini", rules: "Built-in rules" };

/**
 * Natural-language editing (DT-FR-37): a glass prompt pill. The answer is a preview drawn on the plan (added items
 * green, moved amber, removed red) that the user applies or discards; nothing changes until they apply it.
 */
export function NLBar({ optionId, onPreview }: { optionId: string; onPreview: (p: NLPreview | null) => void }) {
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [preview, setPreview] = useState<NLPreview | null>(null);
  const [miss, setMiss] = useState<{ text: string; hint?: string } | null>(null);
  const replaceLayout = useEditor((s) => s.replaceLayout);
  const run = async () => {
    const { layout, selection } = useEditor.getState();
    if (!text.trim() || !layout || busy) return;
    setBusy(true);
    setMiss(null);
    try {
      // send the current (possibly unsaved) layout so the edit applies to what the user sees
      const r = await api.post<NLEditResult>(`/options/${optionId}/nl-edit`, { text: text.trim(), selection, layout });
      if (!r.ok) {
        // answer next to the prompt, where the user is looking (the layout is unchanged)
        const why = r.error || r.explanation || "Sorry, I couldn't work out that change.";
        setMiss({ text: why.charAt(0).toUpperCase() + why.slice(1), hint: r.hint });
        return;
      }
      const p: NLPreview = {
        layout: r.layout, explanation: r.explanation, engine: r.engine, newViolations: r.new_violations.length,
        added: r.diff.objects.added, moved: r.diff.objects.moved.map((m) => m.id), removedLayout: layout,
      };
      setPreview(p);
      onPreview(p);
    } catch (e) {
      toast.error(e);
    } finally {
      setBusy(false);
    }
  };
  const accept = () => {
    if (!preview) return;
    replaceLayout(preview.layout);
    setPreview(null);
    onPreview(null);
    setText("");
    toast.success("Applied — remember to save");
  };
  const reject = () => {
    setPreview(null);
    onPreview(null);
  };

  if (preview) {
    const removed = preview.removedLayout.objects.filter((o) => !preview.layout.objects.some((n) => n.id === o.id)).length;
    return (
      <div className="ed-nl-card" role="region" aria-label="Suggested change">
        <div className="ed-nl-card-head">
          <span className="ed-nl-spark" aria-hidden="true"><Sparkles /></span>
          <b className="grow">Suggested change</b>
          <span className="chip ed-nl-engine" title="Which engine planned the change">{ENGINE_LABEL[preview.engine] ?? preview.engine}</span>
        </div>
        <p className="ed-nl-text">{preview.explanation}</p>
        <div className="ed-nl-facts">
          {preview.added.length > 0 && <span className="ed-dot" style={{ ["--c" as string]: "var(--diff-added)" }}>{preview.added.length} added</span>}
          {preview.moved.length > 0 && <span className="ed-dot" style={{ ["--c" as string]: "var(--diff-moved)" }}>{preview.moved.length} moved</span>}
          {removed > 0 && <span className="ed-dot" style={{ ["--c" as string]: "var(--diff-removed)" }}>{removed} removed</span>}
          {preview.newViolations > 0
            ? <span className="chip warn"><TriangleAlert />{plural(preview.newViolations, "new issue")}</span>
            : <span className="chip ok"><CircleCheck />No new issues</span>}
        </div>
        <div className="ed-nl-actions">
          <button type="button" className="btn primary sm" onClick={accept}><Check />Apply</button>
          <button type="button" className="btn ghost sm" onClick={reject}><X />Discard</button>
        </div>
      </div>
    );
  }
  return (
    <>
      <form className={busy ? "nlbar ed-nl busy" : "nlbar ed-nl"} onSubmit={(e) => { e.preventDefault(); run(); }}>
        <span className="ed-nl-spark" aria-hidden="true"><Sparkles /></span>
        <input value={text} onChange={(e) => { setText(e.target.value); setMiss(null); }} placeholder="Ask AI to change the layout…" aria-label="Ask AI to change the layout"
          title='For example: "add 12 round tables for 10 facing the stage with 1.5 m aisles"' enterKeyHint="send" disabled={busy} />
        <button type="submit" className="btn holo sm" disabled={busy || !text.trim()}>
          {busy ? <span className="spin" /> : <WandSparkles />}<span className="ed-nl-go">{busy ? "Thinking…" : "Preview"}</span>
        </button>
      </form>
      {miss && (
        <div className="ed-nl-miss" role="status">
          <Info className="ed-nl-miss-icon" />
          <div className="grow">
            <p>{miss.text}</p>
            {miss.hint && <p className="small muted">{miss.hint}</p>}
          </div>
          <button type="button" className="btn ghost icon sm" aria-label="Dismiss" onClick={() => setMiss(null)}><X /></button>
        </div>
      )}
    </>
  );
}
