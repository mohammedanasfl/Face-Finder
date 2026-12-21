import { Camera, Images, ShieldCheck } from "lucide-react";
import { Link } from "react-router";

import { Logo } from "../components/ui";
import { useLoggedIn } from "../lib/useLoggedIn";

const STEPS = [
  { icon: Images, title: "Organizers upload", text: "Add event photos, or import a whole Google Drive folder." },
  { icon: Camera, title: "Guests take a selfie", text: "They open the event link and upload one photo of their face." },
  { icon: ShieldCheck, title: "Private by design", text: "Selfies are never stored. Each event's photos stay in that event." },
];

export default function HomePage() {
  const loggedIn = useLoggedIn();
  return (
    <div className="mx-auto flex min-h-screen max-w-5xl flex-col px-4">
      <header className="flex items-center justify-between py-6">
        <Logo />
        <Link to={loggedIn ? "/events" : "/login"} className="text-sm text-muted hover:text-ink">
          {loggedIn ? "Your events" : "Organizer login"}
        </Link>
      </header>
      <main className="flex flex-1 flex-col justify-center gap-12 py-16">
        <div className="max-w-2xl">
          <h1 className="text-4xl font-bold tracking-tight sm:text-5xl">
            Find every event photo you're in, <span className="text-primary">from one selfie.</span>
          </h1>
          <p className="mt-4 text-lg text-muted">
            Got a link from an event? Open it to find your photos. No account needed.
          </p>
        </div>
        <ol className="grid gap-4 sm:grid-cols-3">
          {STEPS.map(({ icon: Icon, title, text }) => (
            <li key={title} className="rounded-2xl border border-line bg-card p-5">
              <Icon className="mb-3 size-6 text-primary" aria-hidden />
              <h2 className="font-semibold">{title}</h2>
              <p className="mt-1 text-sm text-muted">{text}</p>
            </li>
          ))}
        </ol>
      </main>
    </div>
  );
}
