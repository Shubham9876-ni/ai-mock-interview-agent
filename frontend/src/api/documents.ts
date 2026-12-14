import { apiClient } from "./client";
import type { ResumeUploadResponse } from "../types/api";

export async function uploadResume(file: File): Promise<ResumeUploadResponse> {
  const body = new FormData();
  body.append("file", file);
  const { data } = await apiClient.post<ResumeUploadResponse>("/documents/upload", body);
  return data;
}
