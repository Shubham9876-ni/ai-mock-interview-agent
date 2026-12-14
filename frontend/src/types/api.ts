export interface UserProfile {
  id: string;
  name: string;
  email: string;
  created_at: string;
}

export interface TokenResponse {
  access_token: string;
  token_type: string;
  expires_in: number;
}

export interface ResumeChunk {
  section_name: string;
  chunk_text: string;
  source_document: string;
  chunk_index: number;
}

export interface ResumeIngestion {
  source_document: string;
  raw_text: string;
  sections: Record<string, string>;
  chunks: ResumeChunk[];
}

export interface CandidateProfile {
  candidate_name: string | null;
  skills: string[];
  projects: string[];
  education: string[];
  experience: string[];
  target_role: string | null;
}

export interface JobDescription {
  raw_text: string;
  job_title: string | null;
  required_skills: string[];
  preferred_skills: string[];
  responsibilities: string[];
  qualifications: string[];
}

export interface ResumeUploadResponse {
  document_id: string | null;
  original_filename: string;
  file_type: string;
  resume: ResumeIngestion;
}

export interface InterviewPreparationResponse {
  resume: ResumeIngestion;
  job_description: JobDescription;
  candidate_profile: CandidateProfile;
  ingestion_summary: string;
  interview_id: string | null;
}

export type InterviewStatus = "created" | "in_progress" | "completed" | "cancelled";

export interface Interview {
  id: string;
  user_id: string;
  document_id: string | null;
  job_description: string;
  target_role: string | null;
  status: InterviewStatus;
  started_at: string | null;
  completed_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface GeneratedQuestion {
  question_id: string;
  question_text: string;
  category: string;
  difficulty: "easy" | "medium" | "hard";
  source_sections: string[];
  supporting_resume_evidence: string[];
  related_jd_requirement: string | null;
  generation_reason: string;
  expected_answer_focus: string;
  evidence_type: string;
}

export interface PersistedQuestion {
  id: string;
  question_text: string;
  category: string;
  difficulty: string;
  supporting_evidence: string[];
  question_order: number;
}

export interface InterviewQuestionList {
  interview_id: string;
  questions: PersistedQuestion[];
}

export type LiveInterviewStage =
  | "introduction"
  | "resume_based"
  | "behavioural"
  | "technical_job_related"
  | "candidate_questions"
  | "closing";

export interface LiveInterviewState {
  interview_id: string;
  status: InterviewStatus;
  stage: LiveInterviewStage;
  current_question: {
    id: string | null;
    question_text: string;
    category: string;
    question_order: number | null;
  } | null;
  followup_count: number;
  questions_asked: number;
  total_questions: number;
  started_at: string | null;
  completed_at: string | null;
}

export interface InterviewAnswer {
  id: string;
  interview_id: string;
  question_id: string;
  answer_text: string;
  answer_stage?: string;
  answer_duration: number | null;
  created_at: string;
}

export type EvaluationCriterion =
  | "relevance"
  | "technical_accuracy"
  | "clarity_and_structure"
  | "specificity_and_examples"
  | "communication_quality";

export interface CriterionScores extends Record<EvaluationCriterion, number> {}

export interface AnswerEvaluation {
  /** Present only in legacy a9-v1 reports, where each transcript row was scored separately. */
  answer_id?: string;
  /** All chronological saved turns grouped under this original question. */
  answer_ids?: string[];
  question_id: string;
  question_text: string;
  category: string;
  answer_stage: string;
  score: number;
  criterion_scores: CriterionScores;
  feedback: string;
  explanation: string;
  strengths: string[];
  improvement_areas: string[];
  evidence_quotes: string[];
  evidence_sources?: { answer_id: string; quote: string }[];
}

export interface EvaluationInsight {
  text: string;
  answer_ids: string[];
}

export interface EvaluationCategoryScore {
  category: string;
  score: number;
  question_count?: number;
  answer_count?: number;
  criterion_scores: CriterionScores;
}

export interface InterviewSpeechAnalysis {
  word_count: { value: number; status: string };
  words_per_minute: {
    value: number | null;
    status: "estimate" | "unavailable";
    basis: string;
    timed_answer_count: number;
    timed_word_count: number;
    duration_seconds: number;
    reason: string;
  };
  filler_words: {
    count: number;
    per_100_words: number;
    terms_counted: string[];
    status: string;
    caveat: string;
  };
  long_pauses: { count: number | null; status: string; reason: string };
  speaking_patterns: { assessment: string | null; status: string; reason: string };
}

export interface InterviewEvaluation {
  id: string;
  interview_id: string;
  overall_score: number | null;
  evaluation_data: {
    rubric_version?: string;
    candidate?: { name: string | null };
    interview?: {
      id: string;
      target_role: string | null;
      status: string;
      interview_date?: string | null;
      started_at: string | null;
      completed_at: string | null;
      question_count: number;
      evaluated_question_count?: number;
      answer_count: number;
    };
    interview_summary?: string;
    category_scores?: EvaluationCategoryScore[];
    answer_evaluations?: AnswerEvaluation[];
    strength_evidence?: EvaluationInsight[];
    improvement_evidence?: EvaluationInsight[];
    recommendations?: EvaluationInsight[];
    speech_analysis?: InterviewSpeechAnalysis;
    decision_scope?: string;
  };
  strengths: string[];
  improvement_areas: string[];
  created_at: string;
}

export interface GeneratedQuestionResponse {
  candidate_profile: CandidateProfile;
  questions: GeneratedQuestion[];
  interview_id: string | null;
}

export interface ApiErrorBody {
  detail?: string | Array<{ msg?: string }>;
}
