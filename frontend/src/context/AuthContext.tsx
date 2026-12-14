/* oxlint-disable react/only-export-components */
import { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import * as authApi from "../api/auth";
import { TOKEN_STORAGE_KEY } from "../api/client";
import type { UserProfile } from "../types/api";

interface AuthContextValue {
  user: UserProfile | null;
  loading: boolean;
  signIn: (email: string, password: string) => Promise<void>;
  signUp: (name: string, email: string, password: string) => Promise<void>;
  signOut: () => void;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [user, setUser] = useState<UserProfile | null>(null);
  const [loading, setLoading] = useState(() => Boolean(sessionStorage.getItem(TOKEN_STORAGE_KEY)));

  const clearSession = useCallback(() => {
    sessionStorage.removeItem(TOKEN_STORAGE_KEY);
    setUser(null);
  }, []);

  useEffect(() => {
    const onExpired = () => setUser(null);
    window.addEventListener("mockcoach:session-expired", onExpired);
    const token = sessionStorage.getItem(TOKEN_STORAGE_KEY);
    if (token) {
      authApi.getCurrentUser().then(setUser).catch(clearSession).finally(() => setLoading(false));
    }
    return () => window.removeEventListener("mockcoach:session-expired", onExpired);
  }, [clearSession]);

  const signIn = useCallback(async (email: string, password: string) => {
    const token = await authApi.login({ email, password });
    sessionStorage.setItem(TOKEN_STORAGE_KEY, token.access_token);
    try {
      setUser(await authApi.getCurrentUser());
    } catch (error) {
      clearSession();
      throw error;
    }
  }, [clearSession]);

  const signUp = useCallback(async (name: string, email: string, password: string) => {
    await authApi.register({ name, email, password });
    await signIn(email, password);
  }, [signIn]);

  const value = useMemo(() => ({ user, loading, signIn, signUp, signOut: clearSession }), [user, loading, signIn, signUp, clearSession]);
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const value = useContext(AuthContext);
  if (!value) throw new Error("useAuth must be used inside AuthProvider");
  return value;
}
