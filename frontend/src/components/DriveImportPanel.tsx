import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { HardDriveDownload } from "lucide-react";
import { useState, type FormEvent } from "react";

import { api, call } from "../api/client";
import { Button, Card, ErrorText, Field, StatusBadge } from "./ui";

export function DriveImportPanel({ eventId, disabled }: { eventId: string; disabled: boolean }) {
  const queryClient = useQueryClient();
  const [folder, setFolder] = useState("");
  const [jobId, setJobId] = useState<string | null>(null);

  const start = useMutation({
    mutationFn: () =>
      call(
        api.POST("/api/v1/events/{event_id}/imports/drive", {
          params: { path: { event_id: eventId }, header: { "Idempotency-Key": crypto.randomUUID() } },
          body: { folder },
        }),
      ),
    onSuccess: (job) => {
      setJobId(job.id);
      setFolder("");
    },
  });

  // Ask for the import's status every 2 seconds until it has finished.
  const job = useQuery({
    queryKey: ["import", jobId],
    enabled: jobId !== null,
    queryFn: () => call(api.GET("/api/v1/imports/{job_id}", { params: { path: { job_id: jobId! } } })),
    refetchInterval: (query) => {
      const status = query.state.data?.status;
      if (status === "completed" || status === "failed") {
        queryClient.invalidateQueries({ queryKey: ["photos", eventId] });
        return false;
      }
      return 2000;
    },
  });

  function submit(event: FormEvent) {
    event.preventDefault();
    start.mutate();
  }

  return (
    <Card title="Import from Google Drive">
      <form onSubmit={submit} className="space-y-3">
        <Field label="Folder link" placeholder="https://drive.google.com/drive/folders/…" required
          value={folder} onChange={(e) => setFolder(e.target.value)} disabled={disabled} />
        <p className="text-xs text-muted">Share the folder as "Anyone with the link can view". Subfolders are included.</p>
        <Button type="submit" variant="secondary" busy={start.isPending} disabled={disabled}>
          <HardDriveDownload className="size-4" aria-hidden /> Start import
        </Button>
      </form>
      <div className="mt-3 space-y-2">
        <ErrorText error={start.error} />
        {job.data && (
          <div className="flex flex-wrap items-center gap-2 text-sm">
            <StatusBadge status={job.data.status} />
            <span className="text-muted">
              {job.data.total_files === null
                ? "Reading the folder…"
                : `${job.data.imported_files} of ${job.data.total_files} files`}
            </span>
            {job.data.last_error && <span className="w-full text-xs text-muted">{job.data.last_error}</span>}
          </div>
        )}
      </div>
    </Card>
  );
}
