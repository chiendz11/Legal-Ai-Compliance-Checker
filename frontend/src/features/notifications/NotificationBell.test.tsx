import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";

import * as queries from "../../shared/api/queries";
import { NotificationBell } from "./NotificationBell";

vi.mock("../../shared/api/queries", () => ({
  useNotifications: vi.fn(),
  useMarkNotificationRead: vi.fn(),
  useMarkAllNotificationsRead: vi.fn(),
}));

const mockUseNotifications = vi.mocked(queries.useNotifications);
const mockUseMarkRead = vi.mocked(queries.useMarkNotificationRead);
const mockUseMarkAll = vi.mocked(queries.useMarkAllNotificationsRead);

function LocationProbe() {
  const location = useLocation();
  return <div data-testid="loc">{location.pathname}</div>;
}

describe("NotificationBell", () => {
  it("displays unread badge, marks notification read on click, and navigates to report", () => {
    const markReadMutate = vi.fn();
    mockUseNotifications.mockReturnValue({
      isError: false,
      data: {
        unread_count: 1,
        items: [
          {
            notification_id: "NTF_1",
            kind: "REPORT_PUBLISHED",
            title: "Báo cáo chính thức đã phát hành",
            body: "Luật sư đã hoàn tất rà soát.",
            ca_id: "CA_1",
            bao_cao_id: "BC_99",
            request_id: "REQ_1",
            read_at: null,
            email_status: "SENT",
            created_at: new Date().toISOString(),
          },
        ],
      },
    } as unknown as ReturnType<typeof queries.useNotifications>);
    mockUseMarkRead.mockReturnValue({
      mutate: markReadMutate,
    } as unknown as ReturnType<typeof queries.useMarkNotificationRead>);
    mockUseMarkAll.mockReturnValue({
      mutate: vi.fn(),
      isPending: false,
    } as unknown as ReturnType<typeof queries.useMarkAllNotificationsRead>);

    render(
      <MemoryRouter initialEntries={["/"]}>
        <NotificationBell />
        <LocationProbe />
      </MemoryRouter>,
    );

    const bell = screen.getByRole("button", { name: /Thông báo \(1 chưa đọc\)/i });
    expect(bell).toHaveTextContent("1");
    fireEvent.click(bell);

    const item = screen.getByRole("button", { name: /Báo cáo chính thức đã phát hành/i });
    fireEvent.click(item);

    expect(markReadMutate).toHaveBeenCalledWith("NTF_1");
    expect(screen.getByTestId("loc")).toHaveTextContent("/reports/BC_99");
  });
});
