import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, Copy, RefreshCw, Trash2 } from "lucide-react";
import { useEffect, useState } from "react";
import { useNavigate, useParams } from "react-router";

import { api, call, type Schemas } from "../api/client";
import { DriveImportPanel } from "../components/DriveImportPanel";
import { PhotoGrid } from "../components/PhotoGrid";
import { AdminHeader, Button, Card, ErrorText, Spinner, StatusBadge } from "../components/ui";
import { UploadPanel } from "../components/UploadPanel";
import { cx } from "../lib/cx";
import { watchProgress } from "../lib/progress";

type PhotoStatus = Schemas["PhotoStatus"];
const FILTERS: (PhotoStatus | "all")[] = ["all", "indexed", "queued", "processing", "failed", "awaiting_upload"];

export default function EventPage() {
  const { eventId = "" } = useParams();
  const navigate = useNavigate();
  const queryClient = useQueryClient();

  const event = useQuery({
    queryKey: ["event", eventId],
    queryFn: () => call(api.GET("/api/v1/events/{event_id}", { params: { path: { event_id: eventId } } })),
  });

  const update = useMutation({
    mutationFn: (body: Schemas["EventUpdate"]) =>
      call(api.PATCH("/api/v1/events/{event_id}", { params: { path: { event_id: eventId } }, body })),
    onSuccess: (saved) => {
      queryClient.setQueryData(["event", eventId], saved);
      queryClient.invalidateQueries({ queryKey: ["events"] });
    },
  });

  const remove = useMutation({
    mutationFn: () =>
      call(api.DELETE("/api/v1/events/{event_id}", { params: { path: { event_id: eventId } } })),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["events"] });
      navigate("/events");
    },
  });

  if (event.isPending) return <><AdminHeader /><Spinner /></>;
  if (event.isError) {
    return <><AdminHeader /><main className="mx-auto max-w-6xl p-4"><ErrorText error={event.error} /></main></>;
  }

  const archived = event.data.status === "archived";

  return (
    <>
      <AdminHeader />
      <main className="mx-auto max-w-6xl space-y-6 px-4 py-8">
        <div className="flex flex-wrap items-center justify-between gap-4">
          <div className="flex items-center gap-3">
            <h1 className="text-2xl font-semibold">{event.data.name}</h1>
            <StatusBadge status={event.data.status} />
          </div>
          {!archived && (
            <div className="flex flex-wrap gap-2">
              {event.data.status === "draft" ? (
                <Button busy={update.isPending} onClick={() => update.mutate({ status: "published" })}>
                  Publish: let guests search
                </Button>
              ) : (
                <Button variant="secondary" busy={update.isPending}
                  onClick={() => update.mutate({ status: "draft" })}>
                  Unpublish
                </Button>
              )}
              <Button variant="danger" busy={remove.isPending}
                onClick={() => {
                  if (confirm("Delete this event with all its photos? This can't be undone.")) remove.mutate();
                }}>
                <Trash2 className="size-4" aria-hidden /> Delete
              </Button>
            </div>
          )}
        </div>
        <ErrorText error={update.error ?? remove.error} />
        {archived && (
          <p className="rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-sm text-amber-200">
            This event is being deleted.
          </p>
        )}

        <div className="grid gap-6 lg:grid-cols-2">
          <ShareCard event={event.data} />
          <ProgressCard eventId={eventId} />
          <UploadPanel eventId={eventId} disabled={archived} />
          <DriveImportPanel eventId={eventId} disabled={archived} />
        </div>
        <PhotosCard eventId={eventId} />
      </main>
    </>
  );
}

function ShareCard({ event }: { event: Schemas["EventOut"] }) {
  const queryClient = useQueryClient();
  const [copied, setCopied] = useState(false);
  const link = `${location.origin}/e/${event.share_code}`;

  const rotate = useMutation({
    mutationFn: () =>
      call(api.POST("/api/v1/events/{event_id}/share-code", { params: { path: { event_id: event.id } } })),
    onSuccess: (saved) => queryClient.setQueryData(["event", event.id], saved),
  });

  return (
    <Card title="Guest link">
      <p className="mb-3 text-sm text-muted">
        {event.status === "published"
          ? "Share this link with your guests. They take a selfie and see their photos."
          : "Publish the event to make this link work."}
      </p>
      <div className="flex gap-2">
        <input readOnly value={link} aria-label="Guest link"
          className="min-w-0 flex-1 rounded-lg border border-line bg-field px-3 py-2 text-sm text-muted" />
        <Button variant="secondary" aria-label="Copy link"
          onClick={async () => {
            await navigator.clipboard.writeText(link);
            setCopied(true);
            setTimeout(() => setCopied(false), 1500);
          }}>
          {copied ? <Check className="size-4" /> : <Copy className="size-4" />}
        </Button>
      </div>
      <button className="mt-3 inline-flex items-center gap-1.5 text-xs text-muted hover:text-ink"
        onClick={() => {
          if (confirm("Make a new link? The current link stops working immediately.")) rotate.mutate();
        }}>
        <RefreshCw className="size-3.5" aria-hidden /> Make a new link
      </button>
      <ErrorText error={rotate.error} />
    </Card>
  );
}

function ProgressCard({ eventId }: { eventId: string }) {
  const queryClient = useQueryClient();
  const progress = useQuery({
    queryKey: ["progress", eventId],
    queryFn: () =>
      call(api.GET("/api/v1/events/{event_id}/progress", { params: { path: { event_id: eventId } } })),
  });
  const stats = useQuery({
    queryKey: ["stats", eventId],
    queryFn: () =>
      call(api.GET("/api/v1/events/{event_id}/stats", { params: { path: { event_id: eventId } } })),
  });

  // Live updates: the server pushes new counts whenever the worker finishes a photo.
  useEffect(
    () => watchProgress(eventId, (counts) => queryClient.setQueryData(["progress", eventId], counts)),
    [eventId, queryClient],
  );

  // When the counts change, refresh the photo list and stats, at most every 2 s.
  const finished = (progress.data?.indexed ?? 0) + (progress.data?.failed ?? 0);
  useEffect(() => {
    const timer = setTimeout(() => {
      queryClient.invalidateQueries({ queryKey: ["photos", eventId] });
      queryClient.invalidateQueries({ queryKey: ["stats", eventId] });
    }, 2000);
    return () => clearTimeout(timer);
  }, [finished, eventId, queryClient]);

  const counts = progress.data;
  const percent = counts?.total ? Math.round(((counts.indexed + counts.failed) / counts.total) * 100) : 0;

  return (
    <Card title="Processing">
      {!counts ? (
        <Spinner />
      ) : (
        <div className="space-y-4">
          <div>
            <div className="mb-2 flex justify-between text-sm">
              <span className="text-muted">{counts.indexed} of {counts.total} photos searchable</span>
              <span>{percent}%</span>
            </div>
            <div className="h-2 overflow-hidden rounded-full bg-field">
              <div className="h-full bg-primary transition-all" style={{ width: `${percent}%` }} />
            </div>
          </div>
          <dl className="grid grid-cols-3 gap-3 text-center text-sm">
            <Stat label="Waiting" value={counts.queued + counts.processing} />
            <Stat label="Faces found" value={stats.data?.faces ?? "–"} />
            <Stat label="Failed" value={counts.failed} />
          </dl>
        </div>
      )}
    </Card>
  );
}

function Stat({ label, value }: { label: string; value: number | string }) {
  return (
    <div className="rounded-lg bg-field px-2 py-3">
      <dt className="text-xs text-muted">{label}</dt>
      <dd className="mt-1 text-lg font-semibold">{value}</dd>
    </div>
  );
}

function PhotosCard({ eventId }: { eventId: string }) {
  const [filter, setFilter] = useState<PhotoStatus | "all">("all");
  const photos = useInfiniteQuery({
    queryKey: ["photos", eventId, filter],
    initialPageParam: undefined as string | undefined,
    queryFn: ({ pageParam }) =>
      call(
        api.GET("/api/v1/events/{event_id}/photos", {
          params: {
            path: { event_id: eventId },
            query: { cursor: pageParam, limit: 48, status: filter === "all" ? undefined : filter },
          },
        }),
      ),
    getNextPageParam: (page) => page.next_cursor ?? undefined,
  });
  const items = photos.data?.pages.flatMap((page) => page.items) ?? [];

  return (
    <Card
      title="Photos"
      actions={
        <div className="flex flex-wrap gap-1" role="tablist">
          {FILTERS.map((name) => (
            <button key={name} role="tab" aria-selected={filter === name} onClick={() => setFilter(name)}
              className={cx("rounded-full px-3 py-1 text-xs",
                filter === name ? "bg-primary text-white" : "bg-field text-muted hover:text-ink")}>
              {name.replace("_", " ")}
            </button>
          ))}
        </div>
      }
    >
      {photos.isPending ? (
        <Spinner />
      ) : photos.isError ? (
        <ErrorText error={photos.error} />
      ) : items.length === 0 ? (
        <p className="py-8 text-center text-sm text-muted">No photos here yet.</p>
      ) : (
        <PhotoGrid
          photos={items.map((photo) => ({
            id: photo.id,
            thumbnailUrl: photo.thumbnail_url,
            viewUrl: photo.view_url,
            label: photo.original_filename,
            badge: photo.status !== "indexed" && <StatusBadge status={photo.status} />,
            footer: (
              <span title={photo.last_error ?? undefined} className="block truncate">
                {photo.status === "indexed"
                  ? `${photo.face_count} face${photo.face_count === 1 ? "" : "s"}`
                  : photo.last_error ?? photo.original_filename}
              </span>
            ),
          }))}
        />
      )}
      {photos.hasNextPage && (
        <div className="mt-4 text-center">
          <Button variant="secondary" busy={photos.isFetchingNextPage} onClick={() => photos.fetchNextPage()}>
            Load more
          </Button>
        </div>
      )}
    </Card>
  );
}
