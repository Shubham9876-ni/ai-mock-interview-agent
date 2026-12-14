import { apiClient } from "./client";
import type {
  GeneratedQuestionResponse,
  InterviewAnswer,
  InterviewEvaluation,
  LiveInterviewState,
  Interview,
  InterviewPreparationResponse,
  InterviewQuestionList,
  InterviewStatus,
  ResumeIngestion,
} from "../types/api";

export async function prepareInterview(payload: {
  resume: ResumeIngestion;
  job_description: string;
  document_id: string | null;
}): Promise<InterviewPreparationResponse> {
  const { data } = await apiClient.post<InterviewPreparationResponse>("/interviews/prepare", payload);
  return data;
}

export async function generateQuestions(payload: {
  resume: ResumeIngestion;
  job_description: string;
  interview_id: string;
  max_questions?: number;
}): Promise<GeneratedQuestionResponse> {
  const { data } = await apiClient.post<GeneratedQuestionResponse>("/interviews/generate-questions", payload);
  return data;
}

export async function listInterviews(): Promise<Interview[]> {
  const { data } = await apiClient.get<Interview[]>("/interviews/");
  return data;
}

export async function getInterview(id: string): Promise<Interview> {
  const { data } = await apiClient.get<Interview>(`/interviews/${id}`);
  return data;
}

export async function getInterviewPreparation(id: string): Promise<InterviewPreparationResponse> {
  const { data } = await apiClient.get<InterviewPreparationResponse>(`/interviews/${id}/preparation`);
  return data;
}

export async function getInterviewQuestions(id: string): Promise<InterviewQuestionList> {
  const { data } = await apiClient.get<InterviewQuestionList>(`/interviews/${id}/questions`);
  return data;
}

export async function getLiveInterviewState(id: string): Promise<LiveInterviewState> {
  const { data } = await apiClient.get<LiveInterviewState>(`/interviews/${id}/live-state`);
  return data;
}

export async function nextLiveQuestion(id: string): Promise<LiveInterviewState> {
  const { data } = await apiClient.post<LiveInterviewState>(`/interviews/${id}/next-question`);
  return data;
}

export async function saveInterviewAnswer(
  id: string,
  payload: { question_id: string; answer_text: string; answer_duration?: number },
): Promise<InterviewAnswer> {
  const { data } = await apiClient.post<InterviewAnswer>(`/interviews/${id}/answers`, payload);
  return data;
}

export async function listInterviewAnswers(id: string): Promise<InterviewAnswer[]> {
  const { data } = await apiClient.get<InterviewAnswer[]>(`/interviews/${id}/answers`);
  return data;
}

export async function evaluateInterview(id: string): Promise<InterviewEvaluation> {
  const { data } = await apiClient.post<InterviewEvaluation>(`/interviews/${id}/evaluation`);
  return data;
}

export async function getInterviewEvaluation(id: string): Promise<InterviewEvaluation> {
  const { data } = await apiClient.get<InterviewEvaluation>(`/interviews/${id}/evaluation`);
  return data;
}

export async function updateInterviewStatus(id: string, status: InterviewStatus): Promise<Interview> {
  const { data } = await apiClient.patch<Interview>(`/interviews/${id}/status`, { status });
  return data;
}

export async function deleteInterview(id: string): Promise<void> {
  await apiClient.delete(`/interviews/${id}`);
}
