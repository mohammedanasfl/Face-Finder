import { Link } from "react-router";

export default function NotFoundPage() {
  return (
    <div className="flex min-h-screen flex-col items-center justify-center gap-3 px-4 text-center">
      <h1 className="text-2xl font-semibold">Page not found</h1>
      <p className="text-muted">The link may be mistyped, or the event's link was changed.</p>
      <Link to="/" className="text-primary hover:underline">Go to the home page</Link>
    </div>
  );
}
