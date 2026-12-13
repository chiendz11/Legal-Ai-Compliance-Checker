import { useSyncExternalStore } from "react";

import { ApiError, type SessionInfo } from "./api/client";
import { useSession } from "./api/queries";

export type Role = "viewer" | "uploader" | "reviewer" | "publisher";

/**
 * Role check for hiding actions the server would refuse anyway (403). The backend stays the
 * authority; with AUTH_MODE=off the dev actor holds every role.
 */
export function useCan() {
  const session = useCurrentSession();
  return (role: Role) => !!session?.roles.includes(role);
}

/** The signed-in session, or undefined once the server answered 401 (stale data is ignored). */
export function useCurrentSession(): SessionInfo | undefined {
  const { data, error } = useSession();
  return isUnauthenticated(error) ? undefined : data;
}

export function isUnauthenticated(error: unknown) {
  return error instanceof ApiError && error.status === 401;
}

export function signedIn(session: SessionInfo | undefined) {
  return session?.auth_mode === "on";
}

export type Workspace = "client" | "lawyer";

// AUTH_MODE=off only: which workspace a developer previews (the dev identity holds every role).
const DEV_WORKSPACE_KEY = "lc.devWorkspace";
const workspaceListeners = new Set<() => void>();
const readDevWorkspace = (): Workspace =>
  localStorage.getItem(DEV_WORKSPACE_KEY) === "client" ? "client" : "lawyer";

export function setDevWorkspace(mode: Workspace) {
  localStorage.setItem(DEV_WORKSPACE_KEY, mode);
  workspaceListeners.forEach((listener) => listener());
}

function subscribeWorkspace(listener: () => void) {
  workspaceListeners.add(listener);
  window.addEventListener("storage", listener);
  return () => {
    workspaceListeners.delete(listener);
    window.removeEventListener("storage", listener);
  };
}

/**
 * Client portal or law-office workspace. With AUTH_MODE=on the server decides (reviewer or
 * publisher → lawyer); with AUTH_MODE=off a developer may preview either one.
 */
export function useWorkspaceMode(): Workspace {
  const session = useCurrentSession();
  const devChoice = useSyncExternalStore(subscribeWorkspace, readDevWorkspace);
  if (!session) return "lawyer"; // backend offline / mock: keep the full app
  if (!signedIn(session)) return devChoice;
  if (session.workspace_mode) return session.workspace_mode;
  return session.roles.includes("reviewer") || session.roles.includes("publisher")
    ? "lawyer"
    : "client";
}

/** Where "back to the contract list" goes: the client's home, or the office's case list. */
export function useCasesPath(): string {
  return useWorkspaceMode() === "client" ? "/" : "/cases";
}
