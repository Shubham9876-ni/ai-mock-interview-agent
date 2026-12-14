import { zodResolver } from "@hookform/resolvers/zod";
import { useForm } from "react-hook-form";
import { Link, Navigate, useLocation, useNavigate } from "react-router-dom";
import { z } from "zod";
import { AuthFrame } from "../components/forms/AuthFrame";
import { Alert, Button, FieldError } from "../components/common/ui";
import { useAuth } from "../context/AuthContext";
import { getErrorMessage } from "../utils/errors";
import { useState } from "react";

const schema = z.object({ email: z.string().email("Enter a valid email address"), password: z.string().min(1, "Enter your password") });
type FormValues = z.infer<typeof schema>;

export default function Login() {
  const { user, loading: authLoading, signIn } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const [error, setError] = useState("");
  const { register, handleSubmit, formState: { errors, isSubmitting } } = useForm<FormValues>({ resolver: zodResolver(schema) });
  if (!authLoading && user) return <Navigate to="/dashboard" replace />;

  const onSubmit = handleSubmit(async (values) => {
    setError("");
    try {
      await signIn(values.email, values.password);
      const destination = (location.state as { from?: string } | null)?.from ?? "/dashboard";
      navigate(destination, { replace: true });
    } catch (reason) { setError(getErrorMessage(reason, "We couldn't sign you in.")); }
  });

  return <AuthFrame title="Welcome back" subtitle="Sign in to pick up where your preparation left off." footer={<>New to MockMate? <Link to="/register" className="font-semibold text-teal-800 hover:text-teal-950">Create an account</Link></>}>
    <form onSubmit={onSubmit} className="space-y-5" noValidate>
      {error && <Alert>{error}</Alert>}
      <label className="block"><span className="mb-2 block text-sm font-semibold text-slate-700">Email address</span><input autoComplete="email" type="email" {...register("email")} className="form-input" placeholder="you@example.com" aria-invalid={Boolean(errors.email)} />{errors.email && <FieldError>{errors.email.message}</FieldError>}</label>
      <label className="block"><span className="mb-2 block text-sm font-semibold text-slate-700">Password</span><input autoComplete="current-password" type="password" {...register("password")} className="form-input" placeholder="Your password" aria-invalid={Boolean(errors.password)} />{errors.password && <FieldError>{errors.password.message}</FieldError>}</label>
      <Button type="submit" busy={isSubmitting} className="w-full">Sign in</Button>
      <p className="text-center text-xs leading-5 text-slate-400">Your session token is held in this tab and cleared when you log out or close the tab.</p>
    </form>
  </AuthFrame>;
}
