import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import * as queries from "../../shared/api/queries";
import { LoginPage } from "./LoginPage";

vi.mock("../../shared/api/queries", () => ({
  useAuthConfig: vi.fn(),
  useLogin: vi.fn(),
}));

const mockConfig = vi.mocked(queries.useAuthConfig);
const mockLogin = vi.mocked(queries.useLogin);

describe("LoginPage", () => {
  it("offers Google beside the password form when it is enabled", () => {
    mockConfig.mockReturnValue({
      data: { auth_mode: "on", google_oauth_enabled: true },
    } as ReturnType<typeof queries.useAuthConfig>);
    mockLogin.mockReturnValue({
      mutate: vi.fn(),
      isPending: false,
      error: null,
    } as unknown as ReturnType<typeof queries.useLogin>);

    render(<LoginPage />);

    const googleLink = screen.getByRole("link", { name: /Tiếp tục với Google/i });
    expect(googleLink).toHaveAttribute("href", "/api/v1/auth/google/start");
    expect(screen.getByLabelText("Email")).toBeInTheDocument();
  });

  it("shows only the password form when Google is disabled", () => {
    mockConfig.mockReturnValue({
      data: { auth_mode: "on", google_oauth_enabled: false },
    } as ReturnType<typeof queries.useAuthConfig>);
    mockLogin.mockReturnValue({
      mutate: vi.fn(),
      isPending: false,
      error: null,
    } as unknown as ReturnType<typeof queries.useLogin>);

    render(<LoginPage />);
    expect(screen.queryByRole("link", { name: /Tiếp tục với Google/i })).not.toBeInTheDocument();
    expect(screen.getByLabelText("Email")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Đăng ký" })).not.toBeInTheDocument();
  });

  it("lets a client sign up when the office allows it", () => {
    mockConfig.mockReturnValue({
      data: { auth_mode: "on", google_oauth_enabled: false, self_registration_enabled: true },
    } as ReturnType<typeof queries.useAuthConfig>);
    mockLogin.mockReturnValue({
      mutate: vi.fn(),
      reset: vi.fn(),
      isPending: false,
      error: null,
    } as unknown as ReturnType<typeof queries.useLogin>);

    render(<LoginPage />);
    fireEvent.click(screen.getByRole("button", { name: "Đăng ký" }));
    expect(screen.getByLabelText("Họ tên")).toBeInTheDocument();
  });
});
