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
  it("renders Google sign-in button and folds local office login when enabled", () => {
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
    expect(screen.queryByLabelText(/Mã người dùng/i)).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Đăng nhập bằng tài khoản văn phòng/i }));
    expect(screen.getByLabelText(/Mã người dùng/i)).toBeInTheDocument();
  });

  it("shows local form directly when Google OIDC is disabled", () => {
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
    expect(screen.getByLabelText(/Mã người dùng/i)).toBeInTheDocument();
  });
});
