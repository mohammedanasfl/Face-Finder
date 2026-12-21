import { useMutation } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Navigate, useLocation, useNavigate } from "react-router";

import { api, auth, call } from "../api/client";
import { Button, ErrorText, Field, Logo } from "../components/ui";
import { useLoggedIn } from "../lib/useLoggedIn";

export default function LoginPage() {
  const navigate = useNavigate();
  const location = useLocation();
  const loggedIn = useLoggedIn();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const goTo = (location.state as { from?: string } | null)?.from ?? "/events";

  const login = useMutation({
    // OAuth2's password flow sends a form (not JSON), with the email as "username".
    mutationFn: () =>
      call(
        api.POST("/api/v1/auth/token", {
          body: { username: email, password, grant_type: "password", scope: "" },
          bodySerializer: (body) => new URLSearchParams(body as Record<string, string>),
          headers: { "Content-Type": "application/x-www-form-urlencoded" },
        }),
      ),
    onSuccess: (tokens) => {
      auth.setTokens(tokens);
      navigate(goTo, { replace: true });
    },
  });

  if (loggedIn && !login.isPending) return <Navigate to={goTo} replace />;

  function submit(event: FormEvent) {
    event.preventDefault();
    login.mutate();
  }

  return (
    <div className="flex min-h-screen items-center justify-center px-4">
      <form onSubmit={submit} className="w-full max-w-sm space-y-5 rounded-2xl border border-line bg-card p-8">
        <Logo />
        <div>
          <h1 className="text-xl font-semibold">Organizer login</h1>
          <p className="mt-1 text-sm text-muted">
            Guests don't need an account: they use the event link.
          </p>
        </div>
        <Field label="Email" type="email" autoComplete="email" required value={email}
          onChange={(e) => setEmail(e.target.value)} />
        <Field label="Password" type="password" autoComplete="current-password" required value={password}
          onChange={(e) => setPassword(e.target.value)} />
        <ErrorText error={login.error} />
        <Button type="submit" busy={login.isPending} className="w-full">Log in</Button>
      </form>
    </div>
  );
}
