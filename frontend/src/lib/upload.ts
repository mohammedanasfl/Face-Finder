/**
 * Uploading photos, the same 3 steps as the backend describes:
 *   1. hash each file and ask the API for upload URLs (in batches of 50);
 *   2. PUT each file straight to storage, 4 at a time;
 *   3. tell the API which uploads finished, so the worker can start.
 *
 * Step 1 sends an Idempotency-Key. If the connection drops and we retry with the
 * same key, the API returns its first answer instead of creating photos twice.
 */
import { api, call } from "../api/client";

const BATCH_SIZE = 50;
const PARALLEL_UPLOADS = 4;
const TYPES: Record<string, "image/jpeg" | "image/png" | "image/webp" | "image/heic"> = {
  jpg: "image/jpeg",
  jpeg: "image/jpeg",
  png: "image/png",
  webp: "image/webp",
  heic: "image/heic",
  heif: "image/heic",
};

export type UploadProgress = {
  total: number;
  uploaded: number;
  duplicates: number;
  skipped: number; // not a supported image type
  failed: number;
};

export async function sha256Hex(file: Blob): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", await file.arrayBuffer());
  return Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, "0")).join("");
}

function contentType(file: File) {
  const extension = file.name.split(".").pop()?.toLowerCase() ?? "";
  return TYPES[extension];
}

/** Run `work` on every item, at most `limit` at the same time. */
async function inParallel<T>(items: T[], limit: number, work: (item: T) => Promise<void>) {
  const queue = [...items];
  const runners = Array.from({ length: Math.min(limit, queue.length) }, async () => {
    for (let item = queue.shift(); item !== undefined; item = queue.shift()) await work(item);
  });
  await Promise.all(runners);
}

/** Retry a few times on network errors (not on answers like 422). */
async function withRetries<T>(attempt: () => Promise<T>, tries = 3): Promise<T> {
  for (let n = 1; ; n++) {
    try {
      return await attempt();
    } catch (error) {
      if (n >= tries || !(error instanceof TypeError)) throw error; // TypeError = network failure
      await new Promise((resolve) => setTimeout(resolve, 1000 * n));
    }
  }
}

export async function uploadPhotos(
  eventId: string,
  files: File[],
  onProgress: (progress: UploadProgress) => void,
): Promise<UploadProgress> {
  const supported = files.filter((file) => contentType(file));
  const progress: UploadProgress = {
    total: files.length,
    uploaded: 0,
    duplicates: 0,
    skipped: files.length - supported.length,
    failed: 0,
  };
  onProgress({ ...progress });

  for (let start = 0; start < supported.length; start += BATCH_SIZE) {
    const batch = supported.slice(start, start + BATCH_SIZE);
    const byHash = new Map<string, File>();
    const described = await Promise.all(
      batch.map(async (file) => {
        const sha256 = await sha256Hex(file);
        byHash.set(sha256, file);
        return { filename: file.name, content_type: contentType(file)!, size_bytes: file.size, sha256 };
      }),
    );

    const idempotencyKey = crypto.randomUUID(); // the same key for every retry of this batch
    const intent = await withRetries(() =>
      call(
        api.POST("/api/v1/events/{event_id}/uploads", {
          params: { path: { event_id: eventId }, header: { "Idempotency-Key": idempotencyKey } },
          body: { files: described },
        }),
      ),
    );
    progress.duplicates += intent.duplicates.length;
    onProgress({ ...progress });

    const finished: string[] = [];
    await inParallel(intent.uploads, PARALLEL_UPLOADS, async (target) => {
      try {
        const response = await withRetries(() =>
          fetch(target.upload_url, {
            method: "PUT",
            body: byHash.get(target.sha256),
            headers: target.headers,
          }),
        );
        if (!response.ok) throw new Error(`storage answered ${response.status}`);
        finished.push(target.photo_id);
        progress.uploaded += 1;
      } catch {
        progress.failed += 1;
      }
      onProgress({ ...progress });
    });

    if (finished.length > 0) {
      await withRetries(() =>
        call(
          api.POST("/api/v1/events/{event_id}/uploads/complete", {
            params: { path: { event_id: eventId } },
            body: { photo_ids: finished },
          }),
        ),
      );
    }
  }
  return progress;
}
