import { useSyncExternalStore } from "react";

import { auth } from "../api/client";

/** True while an organizer is logged in; re-renders on login and logout. */
export function useLoggedIn() {
  return useSyncExternalStore(auth.subscribe, auth.isLoggedIn);
}
