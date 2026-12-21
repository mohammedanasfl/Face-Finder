/** Small building blocks used by every page. */
import { LoaderCircle } from "lucide-react";
import type { ButtonHTMLAttributes, InputHTMLAttributes, ReactNode } from "react";
import { Link } from "react-router";

import { api, auth } from "../api/client";
import { cx } from "../lib/cx";

type ButtonProps = ButtonHTMLAttributes<HTMLButtonElement> & {
  variant?: "primary" | "secondary" | "danger";
  busy?: boolean;
};

export function Button({ variant = "primary", busy, disabled, children, className, ...rest }: ButtonProps) {
  return (
    <button
      disabled={disabled || busy}
      className={cx(
        "inline-flex items-center justify-center gap-2 rounded-lg px-4 py-2.5 text-sm font-medium",
        "transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary",
        "disabled:cursor-not-allowed disabled:opacity-50",
        variant === "primary" && "bg-primary text-white hover:bg-primary-hover",
        variant === "secondary" && "border border-line bg-field text-ink hover:bg-field-hover",
        variant === "danger" && "border border-red-500/30 text-red-300 hover:bg-red-500/10",
        className,
      )}
      {...rest}
    >
      {busy && <LoaderCircle className="size-4 animate-spin" aria-hidden />}
      {children}
    </button>
  );
}

export function Field({ label, ...input }: InputHTMLAttributes<HTMLInputElement> & { label: string }) {
  return (
    <label className="flex flex-col gap-2 text-sm">
      <span className="font-medium text-muted">{label}</span>
      <input
        className="rounded-lg border border-line bg-field px-3.5 py-2.5 text-ink outline-none placeholder:text-muted/60 focus:border-primary"
        {...input}
      />
    </label>
  );
}

export function Card({ title, actions, children, className }: {
  title?: ReactNode;
  actions?: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  return (
    <section className={cx("rounded-2xl border border-line bg-card p-5 sm:p-6", className)}>
      {(title || actions) && (
        <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
          {title && <h2 className="text-base font-semibold">{title}</h2>}
          {actions}
        </div>
      )}
      {children}
    </section>
  );
}

export function ErrorText({ error }: { error: unknown }) {
  if (!error) return null;
  const message = error instanceof Error ? error.message : String(error);
  return (
    <p role="alert" className="rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-2 text-sm text-red-200">
      {message}
    </p>
  );
}

export function Spinner({ label = "Loading" }: { label?: string }) {
  return (
    <div className="flex items-center justify-center gap-2 py-10 text-sm text-muted">
      <LoaderCircle className="size-5 animate-spin" aria-hidden /> {label}…
    </div>
  );
}

const STATUS_STYLES: Record<string, string> = {
  draft: "bg-slate-500/15 text-slate-300",
  published: "bg-emerald-500/15 text-emerald-300",
  archived: "bg-amber-500/15 text-amber-300",
  awaiting_upload: "bg-slate-500/15 text-slate-300",
  queued: "bg-sky-500/15 text-sky-300",
  processing: "bg-violet-500/15 text-violet-300",
  running: "bg-violet-500/15 text-violet-300",
  indexed: "bg-emerald-500/15 text-emerald-300",
  completed: "bg-emerald-500/15 text-emerald-300",
  failed: "bg-red-500/15 text-red-300",
};

export function StatusBadge({ status }: { status: string }) {
  return (
    <span className={cx("rounded-full px-2.5 py-0.5 text-xs font-medium", STATUS_STYLES[status])}>
      {status.replace("_", " ")}
    </span>
  );
}

export function Logo() {
  return (
    <Link to="/" className="flex items-center gap-2 font-semibold">
      <img src="/facefind-logo.svg" alt="" className="size-7" />
      FaceFind
    </Link>
  );
}

/** The bar at the top of organizer pages. */
export function AdminHeader() {
  return (
    <header className="border-b border-line">
      <div className="mx-auto flex max-w-6xl items-center justify-between px-4 py-4">
        <Logo />
        <nav className="flex items-center gap-4 text-sm">
          <Link to="/events" className="text-muted hover:text-ink">Events</Link>
          <button
            className="text-muted hover:text-ink"
            onClick={async () => {
              const refreshToken = auth.refreshToken();
              auth.clear();
              if (refreshToken) {
                // End the login on the server too, so the refresh token stops working.
                await api.POST("/api/v1/auth/logout", { body: { refresh_token: refreshToken } });
              }
            }}
          >
            Log out
          </button>
        </nav>
      </div>
    </header>
  );
}
