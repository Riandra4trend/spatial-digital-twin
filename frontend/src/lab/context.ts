import { createContext, useContext } from "react";

import type { LabResponse } from "../api/lab";

/** What every part of the Lab page needs: the response, its revision and run (artifact URLs), the lightbox. */
export interface LabView {
  lab: LabResponse;
  /** Changes when the run moves on (JSON artifacts are revalidated). */
  rev: string;
  /** Run id, part of artifact URLs so a retry never shows the previous run's cached files. */
  run: string;
  openImage: (key: string) => void;
  /** Link to Admin › System (Engine room) for users who may open it, else null. */
  engineLink: string | null;
}

export const LabContext = createContext<LabView | null>(null);

export function useLabView(): LabView {
  const v = useContext(LabContext);
  if (!v) throw new Error("useLabView outside the Pipeline Lab page");
  return v;
}
