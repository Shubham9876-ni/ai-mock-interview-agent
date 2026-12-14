import { lazy, Suspense } from "react";
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import { AppShell } from "./components/layout/AppShell";
import { ProtectedRoute } from "./components/layout/ProtectedRoute";
import { AuthProvider } from "./context/AuthContext";
import { InterviewDraftProvider } from "./context/InterviewDraftContext";
import { LoadingState } from "./components/common/ui";

const Dashboard = lazy(() => import("./pages/Dashboard"));
const InterviewDetails = lazy(() => import("./pages/InterviewDetails"));
const InterviewPreparation = lazy(() => import("./pages/InterviewPreparation"));
const LiveInterviewPlaceholder = lazy(() => import("./pages/LiveInterviewPlaceholder"));
const Login = lazy(() => import("./pages/Login"));
const NewInterview = lazy(() => import("./pages/NewInterview"));
const NotFound = lazy(() => import("./pages/NotFound"));
const Register = lazy(() => import("./pages/Register"));

export default function App() {
  return <BrowserRouter><AuthProvider><InterviewDraftProvider><Suspense fallback={<LoadingState label="Loading page…" />}><Routes>
    <Route path="/" element={<Navigate to="/dashboard" replace />} />
    <Route path="/login" element={<Login />} />
    <Route path="/register" element={<Register />} />
    <Route element={<ProtectedRoute />}>
      <Route element={<AppShell />}>
        <Route path="/dashboard" element={<Dashboard />} />
        <Route path="/interviews/new" element={<NewInterview />} />
        <Route path="/interviews/:interviewId/prepare" element={<InterviewPreparation />} />
        <Route path="/interviews/:interviewId" element={<InterviewDetails />} />
        <Route path="/interviews/:interviewId/live" element={<LiveInterviewPlaceholder />} />
      </Route>
    </Route>
    <Route path="*" element={<NotFound />} />
  </Routes></Suspense></InterviewDraftProvider></AuthProvider></BrowserRouter>;
}
