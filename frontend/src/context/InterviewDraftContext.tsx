/* oxlint-disable react/only-export-components */
import { createContext, useContext, useMemo, useState } from "react";
import type { GeneratedQuestion, InterviewPreparationResponse, ResumeIngestion } from "../types/api";

export interface InterviewDraft {
  interviewId: string;
  resume: ResumeIngestion;
  jobDescriptionText: string;
  preparation: InterviewPreparationResponse;
  questions: GeneratedQuestion[];
}

interface InterviewDraftContextValue {
  drafts: Record<string, InterviewDraft>;
  saveDraft: (draft: InterviewDraft) => void;
  clearDrafts: () => void;
}

const InterviewDraftContext = createContext<InterviewDraftContextValue | null>(null);

export function InterviewDraftProvider({ children }: { children: React.ReactNode }) {
  const [drafts, setDrafts] = useState<Record<string, InterviewDraft>>({});
  const value = useMemo(() => ({
    drafts,
    saveDraft: (draft: InterviewDraft) => setDrafts((current) => ({ ...current, [draft.interviewId]: draft })),
    clearDrafts: () => setDrafts({}),
  }), [drafts]);
  return <InterviewDraftContext.Provider value={value}>{children}</InterviewDraftContext.Provider>;
}

export function useInterviewDrafts(): InterviewDraftContextValue {
  const value = useContext(InterviewDraftContext);
  if (!value) throw new Error("useInterviewDrafts must be used inside InterviewDraftProvider");
  return value;
}
