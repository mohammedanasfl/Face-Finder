import { ImageOff } from "lucide-react";
import type { ReactNode } from "react";

export type GridPhoto = {
  id: string;
  thumbnailUrl: string | null;
  viewUrl: string | null;
  label: string;
  badge?: ReactNode;
  footer?: ReactNode;
};

/** A responsive grid of photo previews. Clicking a photo opens the full size. */
export function PhotoGrid({ photos }: { photos: GridPhoto[] }) {
  return (
    <ul className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-4">
      {photos.map((photo) => (
        <li key={photo.id} className="overflow-hidden rounded-xl border border-line bg-field">
          <a
            href={photo.viewUrl ?? undefined}
            target="_blank"
            rel="noreferrer"
            className="relative block aspect-square"
            aria-label={`Open ${photo.label}`}
          >
            {photo.thumbnailUrl ? (
              <img src={photo.thumbnailUrl} alt={photo.label} loading="lazy"
                className="size-full object-cover transition-transform hover:scale-[1.02]" />
            ) : (
              <div className="flex size-full items-center justify-center text-muted">
                <ImageOff className="size-6" aria-hidden />
              </div>
            )}
            {photo.badge && <div className="absolute left-2 top-2">{photo.badge}</div>}
          </a>
          {photo.footer && <div className="px-3 py-2 text-xs text-muted">{photo.footer}</div>}
        </li>
      ))}
    </ul>
  );
}
