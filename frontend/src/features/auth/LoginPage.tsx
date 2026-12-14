import { useState, type FormEvent } from "react";

import { apiErrorMessage } from "../../shared/api/client";
import { useAuthConfig, useLogin } from "../../shared/api/queries";
import { Notice } from "../../shared/components/ui";

const GOOGLE_START = "/api/v1/auth/google/start";

/** Reasons the Google callback sends back in `?auth_error=` (never any token or e-mail). */
const AUTH_ERRORS: Record<string, string> = {
  cancelled: "Bạn đã hủy đăng nhập bằng Google.",
  state: "Phiên đăng nhập đã hết hạn hoặc không hợp lệ. Vui lòng thử lại.",
  google: "Google chưa xác minh được tài khoản. Vui lòng thử lại sau.",
  disabled: "Tài khoản này đã bị khóa. Liên hệ văn phòng để được hỗ trợ.",
};

function GoogleLogo() {
  return (
    <svg className="google-logo" viewBox="0 0 48 48" width="20" height="20" aria-hidden="true">
      <path
        fill="#FFC107"
        d="M43.6 20.5H42V20H24v8h11.3C33.7 32.7 29.2 36 24 36c-6.6 0-12-5.4-12-12s5.4-12 12-12c3.1 0 5.8 1.2 7.9 3.1l5.7-5.7C34 6.1 29.3 4 24 4 12.9 4 4 12.9 4 24s8.9 20 20 20 20-8.9 20-20c0-1.3-.1-2.6-.4-3.5z"
      />
      <path
        fill="#FF3D00"
        d="m6.3 14.7 6.6 4.8C14.7 15.1 19 12 24 12c3.1 0 5.8 1.2 7.9 3.1l5.7-5.7C34 6.1 29.3 4 24 4 16.3 4 9.7 8.3 6.3 14.7z"
      />
      <path
        fill="#4CAF50"
        d="M24 44c5.2 0 9.9-2 13.4-5.2l-6.2-5.2C29.2 35.1 26.7 36 24 36c-5.2 0-9.6-3.3-11.3-8l-6.5 5C9.5 39.6 16.2 44 24 44z"
      />
      <path
        fill="#1976D2"
        d="M43.6 20.5H42V20H24v8h11.3c-.8 2.2-2.2 4.2-4.1 5.6l6.2 5.2C37 39.2 44 34 44 24c0-1.3-.1-2.6-.4-3.5z"
      />
    </svg>
  );
}

/** AUTH_MODE=on: the server sets an HttpOnly session cookie; the page never stores tokens. */
export function LoginPage() {
  const config = useAuthConfig();
  const google = config.data?.google_oauth_enabled ?? false;
  const canRegister = config.data?.self_registration_enabled ?? false;
  const login = useLogin();
  const [registering, setRegistering] = useState(false);
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const authError = new URLSearchParams(window.location.search).get("auth_error");

  function submit(event: FormEvent) {
    event.preventDefault();
    login.mutate({
      email: email.trim(),
      password,
      displayName: registering ? name.trim() : undefined,
    });
  }

  function switchMode() {
    login.reset();
    setPassword("");
    setRegistering(!registering);
  }

  const action = registering ? "Đăng ký" : "Đăng nhập";
  return (
    <div className="login-page">
      <div className="login-card">
        <header className="login-intro">
          <b>Kiểm tra hợp đồng mua bán căn hộ</b>
          <span>
            Tải hợp đồng lên, AI chỉ ra điều khoản chưa đúng quy định pháp luật. Bạn có thể gửi
            luật sư thẩm định kết quả.
          </span>
        </header>
        <h1>{action}</h1>
        {authError && (
          <Notice tone="bad">{AUTH_ERRORS[authError] ?? "Không đăng nhập được. Thử lại."}</Notice>
        )}
        {google && (
          <>
            <a className="button google-btn" href={GOOGLE_START}>
              <GoogleLogo />
              Tiếp tục với Google
            </a>
            <div className="login-divider">
              <span>hoặc</span>
            </div>
          </>
        )}
        <form className="form login-form" onSubmit={submit}>
          {registering && (
            <label className="field">
              <span>Họ tên</span>
              <input
                autoComplete="name"
                required
                maxLength={200}
                value={name}
                onChange={(e) => setName(e.target.value)}
              />
            </label>
          )}
          <label className="field">
            <span>Email</span>
            {/* Signing in also accepts an office user ID, so only sign-up insists on an e-mail. */}
            <input
              type={registering ? "email" : "text"}
              inputMode="email"
              autoComplete={registering ? "email" : "username"}
              required
              value={email}
              onChange={(e) => setEmail(e.target.value)}
            />
          </label>
          <label className="field">
            <span>{registering ? "Mật khẩu (ít nhất 8 ký tự)" : "Mật khẩu"}</span>
            <input
              type="password"
              autoComplete={registering ? "new-password" : "current-password"}
              required
              minLength={registering ? 8 : undefined}
              maxLength={200}
              value={password}
              onChange={(e) => setPassword(e.target.value)}
            />
          </label>
          {login.error && (
            <Notice tone="bad">
              {apiErrorMessage(login.error) ?? `${action} không thành công. Thử lại sau.`}
            </Notice>
          )}
          <button type="submit" className="button primary block" disabled={login.isPending}>
            {login.isPending ? "Đang xử lý…" : action}
          </button>
        </form>
        {!registering && (
          <p className="login-note">Quên mật khẩu? Liên hệ văn phòng để được cấp lại.</p>
        )}
        {canRegister && (
          <p className="login-switch">
            {registering ? "Đã có tài khoản?" : "Chưa có tài khoản?"}{" "}
            <button type="button" className="link" onClick={switchMode}>
              {registering ? "Đăng nhập" : "Đăng ký"}
            </button>
          </p>
        )}
        <p className="login-note">
          Kết quả do AI phân tích, chỉ để tham khảo; không thay thế ý kiến của luật sư.
        </p>
      </div>
    </div>
  );
}
