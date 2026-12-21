import { useQueryClient } from "@tanstack/react-query";
import { FolderUp, ImageUp } from "lucide-react";
import { useRef, useState, type DragEvent } from "react";

import { cx } from "../lib/cx";
import { uploadPhotos, type UploadProgress } from "../lib/upload";
import { Card, ErrorText } from "./ui";

export function UploadPanel({ eventId, disabled }: { eventId: string; disabled: boolean }) {
  const queryClient = useQueryClient();
  const [progress, setProgress] = useState<UploadProgress | null>(null);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [dragging, setDragging] = useState(false);
  const filesInput = useRef<HTMLInputElement>(null);
  const folderInput = useRef<HTMLInputElement>(null);

  async function start(files: File[]) {
    if (files.length === 0 || running) return;
    setRunning(true);
    setError(null);
    try {
      await uploadPhotos(eventId, files, setProgress);
    } catch (e) {
      setError(e);
    } finally {
      setRunning(false);
      queryClient.invalidateQueries({ queryKey: ["photos", eventId] });
      queryClient.invalidateQueries({ queryKey: ["progress", eventId] });
    }
  }

  function onDrop(event: DragEvent) {
    event.preventDefault();
    setDragging(false);
    if (!disabled) start(Array.from(event.dataTransfer.files));
  }

  const done = progress ? progress.uploaded + progress.duplicates + progress.skipped + progress.failed : 0;

  return (
    <Card title="Upload photos">
      <div
        onDragOver={(e) => { e.preventDefault(); setDragging(true); }}
        onDragLeave={() => setDragging(false)}
        onDrop={onDrop}
        className={cx(
          "flex flex-col items-center gap-3 rounded-xl border-2 border-dashed px-4 py-8 text-center",
          dragging ? "border-primary bg-primary/5" : "border-line",
        )}
      >
        <ImageUp className="size-8 text-primary" aria-hidden />
        <p className="text-sm text-muted">Drop photos here (JPEG, PNG, WebP, HEIC; up to 25 MB each)</p>
        <div className="flex flex-wrap justify-center gap-2">
          <button className="rounded-lg bg-primary px-3 py-2 text-sm font-medium text-white hover:bg-primary-hover disabled:opacity-50"
            disabled={disabled || running} onClick={() => filesInput.current?.click()}>
            Choose photos
          </button>
          <button className="inline-flex items-center gap-1.5 rounded-lg border border-line bg-field px-3 py-2 text-sm hover:bg-field-hover disabled:opacity-50"
            disabled={disabled || running} onClick={() => folderInput.current?.click()}>
            <FolderUp className="size-4" aria-hidden /> Choose a folder
          </button>
        </div>
        <input ref={filesInput} type="file" multiple accept="image/*,.heic,.heif" hidden
          onChange={(e) => { start(Array.from(e.target.files ?? [])); e.target.value = ""; }} />
        {/* webkitdirectory picks a whole folder (all browsers support it despite the name). */}
        <input ref={folderInput} type="file" multiple hidden
          {...{ webkitdirectory: "" }}
          onChange={(e) => { start(Array.from(e.target.files ?? [])); e.target.value = ""; }} />
      </div>
      {disabled && <p className="mt-3 text-sm text-muted">This event is archived; no new photos can be added.</p>}

      {progress && (
        <div className="mt-4 space-y-2 text-sm">
          <div className="h-2 overflow-hidden rounded-full bg-field">
            <div className="h-full bg-primary transition-all"
              style={{ width: `${progress.total ? (done / progress.total) * 100 : 0}%` }} />
          </div>
          <p className="text-muted">
            {running ? "Uploading… " : "Done. "}
            {progress.uploaded} uploaded
            {progress.duplicates > 0 && `, ${progress.duplicates} already in this event`}
            {progress.skipped > 0 && `, ${progress.skipped} not photos`}
            {progress.failed > 0 && `, ${progress.failed} failed`}
            {` (of ${progress.total})`}
          </p>
        </div>
      )}
      <div className="mt-3"><ErrorText error={error} /></div>
    </Card>
  );
}
