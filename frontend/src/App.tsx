import type { ReactNode } from "react";
import { Navigate, Route, Routes, useLocation } from "react-router";

import { useLoggedIn } from "./lib/useLoggedIn";
import EventPage from "./pages/EventPage";
import EventsPage from "./pages/EventsPage";
import GuestPage from "./pages/GuestPage";
import HomePage from "./pages/HomePage";
import LoginPage from "./pages/LoginPage";
import NotFoundPage from "./pages/NotFoundPage";

/** Organizer pages: send visitors who aren't logged in to the login page. */
function AdminOnly({ children }: { children: ReactNode }) {
  const loggedIn = useLoggedIn();
  const location = useLocation();
  if (!loggedIn) return <Navigate to="/login" replace state={{ from: location.pathname }} />;
  return children;
}

export default function App() {
  return (
    <Routes>
      <Route path="/" element={<HomePage />} />
      <Route path="/login" element={<LoginPage />} />
      <Route path="/events" element={<AdminOnly><EventsPage /></AdminOnly>} />
      <Route path="/events/:eventId" element={<AdminOnly><EventPage /></AdminOnly>} />
      {/* The link attendees get: https://<site>/e/<share code> */}
      <Route path="/e/:shareCode" element={<GuestPage />} />
      <Route path="*" element={<NotFoundPage />} />
    </Routes>
  );
}
