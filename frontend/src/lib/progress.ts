/**
 * Live photo counts from the API's Server-Sent Events stream.
 *
 * The browser's built-in EventSource can't send an Authorization header, so we use
 * fetch-event-source, which reads the same stream with fetch(). It reconnects by
 * itself if the connection drops, and pauses while the tab is hidden.
 */
import { fetchEventSource } from "@microsoft/fetch-event-source";

import { API_URL, authFetch, type Schemas } from "../api/client";

class StopWatching extends Error {}

export function watchProgress(
  eventId: string,
  onProgress: (progress: Schemas["EventProgress"]) => void,
): () => void {
  const controller = new AbortController();
  fetchEventSource(`${API_URL}/api/v1/events/${eventId}/progress/stream`, {
    signal: controller.signal,
    fetch: (input, init) => authFetch(new Request(input, init)),
    async onopen(response) {
      if (!response.ok) throw new StopWatching(`stream answered ${response.status}`);
    },
    onmessage(message) {
      if (message.event === "progress") onProgress(JSON.parse(message.data));
    },
    onerror(error) {
      if (error instanceof StopWatching) throw error; // e.g. logged out: don't retry
      return 5000; // network trouble: try again in 5 s
    },
  }).catch(() => {});
  return () => controller.abort();
}
