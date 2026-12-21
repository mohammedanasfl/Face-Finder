/**
 * What an attendee sees after opening the event link:
 *   1. the event's name, and a consent checkbox;
 *   2. a selfie picker;
 *   3. the photos they're in, with download buttons.
 * No account: agreeing gives a guest token for this event only (about 2 hours).
 */
import { useMutation, useQuery } from "@tanstack/react-query";
import { Camera, Download, Image as ImageIcon, RotateCcw, Search } from "lucide-react";
import { useEffect, useMemo, useState, type ChangeEvent, type FormEvent } from "react";
import { useParams } from "react-router";

import { ApiError, api, call } from "../api/client";
import { PhotoGrid } from "../components/PhotoGrid";
import { Button, Card, ErrorText, Logo, Spinner } from "../components/ui";

type GuestSession = { token: string; expiresAt: number };

const PICKER =
  "cursor-pointer items-center justify-center gap-2 rounded-lg border border-line bg-field px-4 py-2.5 text-sm hover:bg-field-hover";

function loadGuestSession(shareCode: string): GuestSession | null {
  const saved = sessionStorage.getItem(`facefind.guest.${shareCode}`);
  const session = saved ? (JSON.parse(saved) as GuestSession) : null;
  return session && session.expiresAt > Date.now() + 60_000 ? session : null;
}

export default function GuestPage() {
  const { shareCode = "" } = useParams();
  const [session, setSession] = useState(() => loadGuestSession(shareCode));
  const [agreed, setAgreed] = useState(false);
  const [selfie, setSelfie] = useState<File | null>(null);
  // A temporary local URL to preview the selfie; released when it changes.
  const preview = useMemo(() => (selfie ? URL.createObjectURL(selfie) : null), [selfie]);
  useEffect(() => () => { if (preview) URL.revokeObjectURL(preview); }, [preview]);

  const event = useQuery({
    queryKey: ["public-event", shareCode],
    queryFn: () =>
      call(api.GET("/api/v1/public/events/{share_code}", { params: { path: { share_code: shareCode } } })),
  });

  const startSession = useMutation({
    mutationFn: () =>
      call(
        api.POST("/api/v1/public/events/{share_code}/session", {
          params: { path: { share_code: shareCode } },
          body: { consent: true },
        }),
      ),
    onSuccess: (created) => {
      const saved = { token: created.guest_token, expiresAt: Date.now() + created.expires_in * 1000 };
      // sessionStorage: forgotten when the tab is closed.
      sessionStorage.setItem(`facefind.guest.${shareCode}`, JSON.stringify(saved));
      setSession(saved);
    },
  });

  const search = useMutation({
    mutationFn: (file: File) => {
      const form = new FormData();
      form.append("selfie", file);
      return call(
        api.POST("/api/v1/public/search", {
          body: { selfie: "" }, // the real body is the form below
          bodySerializer: () => form,
          headers: { Authorization: `Bearer ${session?.token}` },
        }),
      );
    },
    onError: (error) => {
      if (error instanceof ApiError && error.status === 401) {
        sessionStorage.removeItem(`facefind.guest.${shareCode}`);
        setSession(null); // the guest token expired: ask for consent again
      }
    },
  });

  function pickSelfie(e: ChangeEvent<HTMLInputElement>) {
    setSelfie(e.target.files?.[0] ?? null);
    e.target.value = ""; // so picking the same photo again still counts as a change
    search.reset();
  }

  function submitConsent(e: FormEvent) {
    e.preventDefault();
    startSession.mutate();
  }

  return (
    <div className="mx-auto min-h-screen max-w-4xl px-4 py-6">
      <header className="mb-8"><Logo /></header>

      {event.isPending ? (
        <Spinner />
      ) : event.isError ? (
        <Card>
          <h1 className="text-lg font-semibold">This link doesn't work</h1>
          <p className="mt-1 text-sm text-muted">
            The event may not be open yet, or the organizer made a new link. Ask them for the current one.
          </p>
        </Card>
      ) : (
        <main className="space-y-6">
          <div>
            <p className="text-sm text-muted">Photos from</p>
            <h1 className="text-3xl font-bold">{event.data.name}</h1>
            <p className="mt-1 text-sm text-muted">{event.data.searchable_photos} photos</p>
          </div>

          {!session ? (
            <Card title="Find your photos">
              <form onSubmit={submitConsent} className="space-y-4">
                <label className="flex items-start gap-3 text-sm">
                  <input type="checkbox" className="mt-1 size-4 accent-primary" checked={agreed}
                    onChange={(e) => setAgreed(e.target.checked)} />
                  <span>
                    I agree that FaceFind compares a selfie I upload with the faces in this event's photos.
                    My selfie is only used for this search and is not stored.
                  </span>
                </label>
                <ErrorText error={startSession.error} />
                <Button type="submit" disabled={!agreed} busy={startSession.isPending}>Continue</Button>
              </form>
            </Card>
          ) : (
            <Card title="Your selfie">
              <div className="flex flex-col gap-4 sm:flex-row sm:items-center">
                {preview ? (
                  <img src={preview} alt="Your selfie"
                    className="size-28 rounded-xl object-cover" />
                ) : (
                  <div className="flex size-28 items-center justify-center rounded-xl bg-field text-muted">
                    <Camera className="size-8" aria-hidden />
                  </div>
                )}
                <div className="space-y-3">
                  <p className="text-sm text-muted">A clear photo of your face, looking at the camera, works best.</p>
                  <div className="grid gap-2 sm:flex sm:flex-wrap">
                    {/* Phones only (touch screens): capture="user" opens the front camera directly. */}
                    <label className={`${PICKER} hidden pointer-coarse:inline-flex`}>
                      <Camera className="size-4" aria-hidden /> {selfie ? "Retake selfie" : "Take a selfie"}
                      <input type="file" accept="image/*" capture="user" hidden onChange={pickSelfie} />
                    </label>
                    <label className={`${PICKER} inline-flex`}>
                      <ImageIcon className="size-4" aria-hidden /> {selfie ? "Choose another photo" : "Choose a photo"}
                      <input type="file" accept="image/*" hidden onChange={pickSelfie} />
                    </label>
                    <Button disabled={!selfie} busy={search.isPending} onClick={() => selfie && search.mutate(selfie)}>
                      <Search className="size-4" aria-hidden /> Find my photos
                    </Button>
                  </div>
                </div>
              </div>
              <div className="mt-4"><ErrorText error={search.error} /></div>
            </Card>
          )}

          {search.data && (
            <section className="space-y-4">
              <div className="flex items-center justify-between">
                <h2 className="text-lg font-semibold">
                  {search.data.matches.length === 0
                    ? "No photos found"
                    : `You're in ${search.data.matches.length} photo${search.data.matches.length === 1 ? "" : "s"}`}
                </h2>
                <Button variant="secondary" onClick={() => { setSelfie(null); search.reset(); }}>
                  <RotateCcw className="size-4" aria-hidden /> New search
                </Button>
              </div>
              {search.data.matches.length === 0 ? (
                <p className="text-sm text-muted">
                  Try another selfie with your face clearly visible, or check back later: the organizer may still be adding photos.
                </p>
              ) : (
                <PhotoGrid
                  photos={search.data.matches.map((match, index) => ({
                    id: match.photo_id,
                    thumbnailUrl: match.thumbnail_url,
                    viewUrl: match.view_url,
                    label: `Photo ${index + 1}`,
                    footer: (
                      <a href={match.download_url} className="inline-flex items-center gap-1.5 hover:text-ink">
                        <Download className="size-3.5" aria-hidden /> Download
                      </a>
                    ),
                  }))}
                />
              )}
            </section>
          )}
        </main>
      )}
    </div>
  );
}
