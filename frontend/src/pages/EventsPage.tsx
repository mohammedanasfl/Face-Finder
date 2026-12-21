import { useInfiniteQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { CalendarPlus, ChevronRight } from "lucide-react";
import { useState, type FormEvent } from "react";
import { Link, useNavigate } from "react-router";

import { api, call } from "../api/client";
import { AdminHeader, Button, Card, ErrorText, Field, Spinner, StatusBadge } from "../components/ui";

export default function EventsPage() {
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const [name, setName] = useState("");

  // Cursor pagination: each page tells us where the next one starts.
  const events = useInfiniteQuery({
    queryKey: ["events"],
    initialPageParam: undefined as string | undefined,
    queryFn: ({ pageParam }) =>
      call(api.GET("/api/v1/events", { params: { query: { cursor: pageParam, limit: 20 } } })),
    getNextPageParam: (page) => page.next_cursor ?? undefined,
  });

  const create = useMutation({
    mutationFn: () => call(api.POST("/api/v1/events", { body: { name } })),
    onSuccess: (event) => {
      queryClient.invalidateQueries({ queryKey: ["events"] });
      navigate(`/events/${event.id}`);
    },
  });

  function submit(e: FormEvent) {
    e.preventDefault();
    create.mutate();
  }

  const items = events.data?.pages.flatMap((page) => page.items) ?? [];

  return (
    <>
      <AdminHeader />
      <main className="mx-auto max-w-6xl space-y-6 px-4 py-8">
        <h1 className="text-2xl font-semibold">Your events</h1>
        <Card title="New event">
          <form onSubmit={submit} className="flex flex-col gap-3 sm:flex-row sm:items-end">
            <div className="flex-1">
              <Field label="Event name" placeholder="Priya & Sam's wedding" required maxLength={200}
                value={name} onChange={(e) => setName(e.target.value)} />
            </div>
            <Button type="submit" busy={create.isPending}>
              <CalendarPlus className="size-4" aria-hidden /> Create event
            </Button>
          </form>
          <div className="mt-3"><ErrorText error={create.error} /></div>
        </Card>

        {events.isPending ? (
          <Spinner />
        ) : events.isError ? (
          <ErrorText error={events.error} />
        ) : items.length === 0 ? (
          <p className="py-10 text-center text-muted">No events yet. Create your first one above.</p>
        ) : (
          <ul className="divide-y divide-line overflow-hidden rounded-2xl border border-line bg-card">
            {items.map((event) => (
              <li key={event.id}>
                <Link to={`/events/${event.id}`}
                  className="flex items-center justify-between gap-4 px-5 py-4 hover:bg-field">
                  <div>
                    <p className="font-medium">{event.name}</p>
                    <p className="text-xs text-muted">
                      Created {new Date(event.created_at).toLocaleDateString()}
                    </p>
                  </div>
                  <div className="flex items-center gap-3">
                    <StatusBadge status={event.status} />
                    <ChevronRight className="size-4 text-muted" aria-hidden />
                  </div>
                </Link>
              </li>
            ))}
          </ul>
        )}
        {events.hasNextPage && (
          <div className="text-center">
            <Button variant="secondary" busy={events.isFetchingNextPage} onClick={() => events.fetchNextPage()}>
              Load more
            </Button>
          </div>
        )}
      </main>
    </>
  );
}
