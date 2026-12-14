import { describe, expect, it } from "vitest";

import { ApiError } from "./api/client";
import { isUnauthenticated, setDevWorkspace, signedIn } from "./auth";

describe("auth helpers", () => {
  it("recognizes 401 ApiError as unauthenticated", () => {
    expect(isUnauthenticated(new ApiError(401, { error: { code: "UNAUTHENTICATED" } }))).toBe(
      true,
    );
    expect(isUnauthenticated(new ApiError(403, { error: { code: "FORBIDDEN" } }))).toBe(false);
    expect(isUnauthenticated(new Error("network"))).toBe(false);
  });

  it("checks signedIn flag from auth_mode", () => {
    expect(
      signedIn({
        actor_id: "U1",
        tenant_id: "T1",
        display_name: "Khách",
        roles: ["viewer", "uploader"],
        auth_mode: "on",
        workspace_mode: "client",
        google_oauth_enabled: true,
      }),
    ).toBe(true);
    expect(
      signedIn({
        actor_id: "LOCAL_DEV",
        tenant_id: "T1",
        display_name: "Dev",
        roles: ["viewer"],
        auth_mode: "off",
        workspace_mode: "lawyer",
        google_oauth_enabled: false,
      }),
    ).toBe(false);
  });

  it("persists dev workspace preview choice in localStorage", () => {
    setDevWorkspace("client");
    expect(localStorage.getItem("lc.devWorkspace")).toBe("client");
    setDevWorkspace("lawyer");
    expect(localStorage.getItem("lc.devWorkspace")).toBe("lawyer");
  });
});
