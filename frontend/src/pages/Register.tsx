import { useState } from "react";
import { zodResolver } from "@hookform/resolvers/zod";
import { useForm } from "react-hook-form";
import { Link, Navigate, useNavigate } from "react-router-dom";
import { z } from "zod";
import { AuthFrame } from "../components/forms/AuthFrame";
import { Alert, Button, FieldError } from "../components/common/ui";
import { useAuth } from "../context/AuthContext";
import { getErrorMessage } from "../utils/errors";

const schema = z.object({
  name: z.string().trim().min(1, "Enter your name").max(200, "Name must be 200 characters or fewer"),
  email: z.string().email("Enter a valid email address"),
  password: z.string().min(8, "Use at least 8 characters").max(128, "Password must be 128 characters or fewer"),
  confirmPassword: z.string(),
}).refine((value) => value.password === value.confirmPassword, { path: ["confirmPassword"], message: "Passwords do not match" });
type FormValues = z.infer<typeof schema>;

export default function Register() {
  const { user, loading: authLoading, signUp } = useAuth();
  const navigate = useNavigate();
  const [error, setError] = useState("");
  const { register, handleSubmit, formState: { errors, isSubmitting } } = useForm<FormValues>({ resolver: zodResolver(schema) });
  if (!authLoading && user) return <Navigate to="/dashboard" replace />;
  const onSubmit = handleSubmit(async ({ name, email, password }) => {
    setError("");
    try { await signUp(name, email, password); navigate("/dashboard", { replace: true }); }
    catch (reason) { setError(getErrorMessage(reason, "We couldn't create your account.")); }
  });

  return <AuthFrame title="Create your account" subtitle="Set up your private space for focused interview practice." footer={<>Already have an account? <Link to="/login" className="font-semibold text-teal-800 hover:text-teal-950">Sign in</Link></>}>
    <form onSubmit={onSubmit} className="space-y-4" noValidate>
      {error && <Alert>{error}</Alert>}
      <label className="block"><span className="mb-2 block text-sm font-semibold text-slate-700">Full name</span><input autoComplete="name" {...register("name")} className="form-input" placeholder="Your name" aria-invalid={Boolean(errors.name)} />{errors.name && <FieldError>{errors.name.message}</FieldError>}</label>
      <label className="block"><span className="mb-2 block text-sm font-semibold text-slate-700">Email address</span><input autoComplete="email" type="email" {...register("email")} className="form-input" placeholder="you@example.com" aria-invalid={Boolean(errors.email)} />{errors.email && <FieldError>{errors.email.message}</FieldError>}</label>
      <label className="block"><span className="mb-2 block text-sm font-semibold text-slate-700">Password</span><input autoComplete="new-password" type="password" {...register("password")} className="form-input" placeholder="At least 8 characters" aria-invalid={Boolean(errors.password)} />{errors.password && <FieldError>{errors.password.message}</FieldError>}</label>
      <label className="block"><span className="mb-2 block text-sm font-semibold text-slate-700">Confirm password</span><input autoComplete="new-password" type="password" {...register("confirmPassword")} className="form-input" placeholder="Type it once more" aria-invalid={Boolean(errors.confirmPassword)} />{errors.confirmPassword && <FieldError>{errors.confirmPassword.message}</FieldError>}</label>
      <Button type="submit" busy={isSubmitting} className="w-full">Create account</Button>
      <p className="pt-1 text-center text-xs leading-5 text-slate-400">Account creation is followed by the backend login endpoint to establish your session.</p>
    </form>
  </AuthFrame>;
}
