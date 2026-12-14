import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";

import { apiErrorMessage, type ReportRecord, type ReviewRequestRecord } from "../../shared/api/client";
import {
  useAcceptReviewRequest,
  useDeclineReviewRequest,
  useReviewRequest,
  useStartRun,
  useSubmitReviewRequest,
} from "../../shared/api/queries";
import { Dialog } from "../../shared/components/Dialog";
import { Icon } from "../../shared/components/icons";
import { Notice } from "../../shared/components/ui";
import { mockEnabled } from "../../shared/env";
import { profileValue, roleLabel } from "../../shared/profileValues";
import { viDate } from "../reports/explain";

/** The short file: the conclusion, the points to look at and what to do. */
const exportUrl = (baoCaoId: string, format: "pdf" | "docx") =>
  `/api/v1/reports/${encodeURIComponent(baoCaoId)}/export?format=${format}&detail=summary`;

const STEPS = ["Tải lên", "AI phân tích", "Luật sư thẩm định", "Bản chính thức"] as const;

/** `step` is the 0-based step in progress; STEPS.length when everything is done. */
function Progress({ step, waiting }: { step: number; waiting: boolean }) {
  return (
    <ol className="progress-steps" aria-label="Tiến trình hợp đồng">
      {STEPS.map((text, i) => {
        const state = i < step ? "done" : i === step && waiting ? "active" : "todo";
        return (
          <li key={text} className={state} aria-current={state === "active" ? "step" : undefined}>
            <span className="progress-dot">{state === "done" ? <Icon name="check" /> : i + 1}</span>
            <span className="progress-text">{text}</span>
          </li>
        );
      })}
    </ol>
  );
}

/** The lawyer-confirmed report of this case, when it is not the one being read. */
export function useOfficialReportId(record: ReportRecord, enabled: boolean): string | null {
  const report = record.report;
  const { data } = useReviewRequest(report.report_json.case.ca_id, enabled && !mockEnabled);
  const id = data?.published_bao_cao_id;
  return id && id !== report.bao_cao_id ? id : null;
}

/**
 * Client side of the report, one block: where the file stands and the one thing to do next
 * (send to a lawyer, wait, or take the official result with the lawyer's note).
 */
export function ClientReviewPanel({ record, unread = false }: { record: ReportRecord; unread?: boolean }) {
  const report = record.report;
  const caId = report.report_json.case.ca_id;
  const published = report.report_status === "PUBLISHED";
  const { data: request, error, isPending } = useReviewRequest(caId, !mockEnabled);
  const [open, setOpen] = useState(false);
  const startRun = useStartRun();
  const navigate = useNavigate();
  if (mockEnabled) return null;
  const status = request?.status;
  const waiting = status === "SUBMITTED" || status === "IN_REVIEW";
  const done = published || status === "COMPLETED";
  const officialId = request?.published_bao_cao_id ?? (published ? report.bao_cao_id : null);
  // Without an answer yet, do not offer to send a contract that may already be with a lawyer.
  if (isPending && !published)
    return (
      <section className="review-status" aria-label="Thẩm định của luật sư" aria-busy="true">
        <span className="skeleton sk-line" style={{ width: "45%" }} />
        <span className="skeleton sk-line" style={{ width: "70%" }} />
      </section>
    );
  if (error && !published)
    return <Notice tone="warn">Chưa tải được trạng thái gửi luật sư. Thử tải lại trang.</Notice>;

  return (
    <section
      className={`review-status ${done ? "official" : waiting ? "waiting" : "offer"}`}
      aria-label="Thẩm định của luật sư"
    >
      {/* The AI report exists, so the lawyer step is the next one, and an optional one. */}
      <Progress step={done ? STEPS.length : 2} waiting={waiting} />
      {done ? (
        <>
          <div className="review-status-row">
            <div>
              <h3>
                {officialId === report.bao_cao_id
                  ? "Luật sư đã xác nhận báo cáo này"
                  : "Đã có bản chính thức do luật sư xác nhận"}
              </h3>
              <p>
                {request?.updated_at
                  ? `Phát hành ngày ${viDate(request.updated_at.slice(0, 10))}. `
                  : ""}
                {officialId === report.bao_cao_id
                  ? "Luật sư đã rà soát kết luận và chịu trách nhiệm chuyên môn."
                  : "Đây là báo cáo sơ bộ trước đó. Vui lòng sử dụng bản chính thức."}
              </p>
            </div>
            {officialId && (
              <div className="review-status-actions">
                {officialId !== report.bao_cao_id && (
                  <Link className="button primary" to={`/reports/${officialId}`}>
                    Mở bản chính thức
                  </Link>
                )}
                <a className="button" href={exportUrl(officialId, "pdf")}>
                  <Icon name="download" /> Tải PDF
                </a>
                <a className="button" href={exportUrl(officialId, "docx")}>
                  <Icon name="download" /> Tải Word
                </a>
              </div>
            )}
          </div>
          {request?.lawyer_summary_note && (
            <blockquote className="lawyer-note">
              <span className="small muted">Ý kiến của luật sư</span>
              <p>{request.lawyer_summary_note}</p>
            </blockquote>
          )}
        </>
      ) : waiting ? (
        <div>
          <h3>
            {status === "IN_REVIEW"
              ? "Luật sư đang thẩm định hợp đồng của bạn"
              : "Đã gửi luật sư, đang chờ tiếp nhận"}
          </h3>
          <p>Bạn sẽ nhận thông báo (và email nếu có) khi có bản chính thức.</p>
          {request?.client_note && <p>Câu hỏi của bạn: “{request.client_note}”</p>}
        </div>
      ) : (
        <>
          {status === "DECLINED" && (
            <Notice tone="warn">
              Văn phòng chưa thể tiếp nhận hợp đồng này
              {request?.conflict_check_note
                ? `: ${request.conflict_check_note.trim().replace(/\.+$/, "")}`
                : ""}
              . Bạn có thể gửi lại sau hoặc liên hệ văn phòng.
            </Notice>
          )}
          {unread ? (
            <div className="review-status-row">
              <div>
                <h3>Chưa có kết quả để gửi luật sư</h3>
                <p>Hãy phân tích lại hợp đồng. Tệp đã tải lên vẫn được giữ.</p>
                {startRun.error && <Notice tone="bad">Chưa bắt đầu được. Vui lòng thử lại.</Notice>}
              </div>
              <div className="review-status-actions">
                <button
                  type="button"
                  className="button primary"
                  disabled={startRun.isPending}
                  onClick={() =>
                    startRun.mutate(caId, {
                      onSuccess: (accepted) =>
                        navigate(`/cases/${caId}/runs/${accepted.context.run_id}`),
                    })
                  }
                >
                  {startRun.isPending ? "Đang bắt đầu…" : "Phân tích lại"}
                </button>
              </div>
            </div>
          ) : (
          <div className="review-status-row">
            <div>
              <h3>Cần ý kiến pháp lý chính thức?</h3>
              <p>Báo cáo sơ bộ này chỉ bạn xem được. Luật sư chỉ tiếp cận sau khi bạn đồng ý gửi.</p>
            </div>
            <div className="review-status-actions">
              <button type="button" className="button primary" onClick={() => setOpen(true)}>
                <Icon name="send" /> Gửi luật sư thẩm định
              </button>
            </div>
          </div>
          )}
        </>
      )}
      <SubmitDialog open={open} onClose={() => setOpen(false)} caId={caId} runId={record.run_id} />
    </section>
  );
}

function SubmitDialog({
  open,
  onClose,
  caId,
  runId,
}: {
  open: boolean;
  onClose: () => void;
  caId: string;
  runId: string;
}) {
  const submit = useSubmitReviewRequest(caId);
  const [note, setNote] = useState("");
  const [consent, setConsent] = useState(false);
  const close = () => {
    submit.reset();
    onClose();
  };
  const send = () =>
    submit.mutate(
      { run_id: runId, client_note: note.trim(), consent_shared: consent },
      {
        onSuccess: () => {
          setNote("");
          setConsent(false);
          onClose();
        },
      },
    );
  return (
    <Dialog
      open={open}
      title="Gửi luật sư thẩm định"
      onClose={close}
      footer={
        <>
          <button type="button" className="button ghost" onClick={close}>
            Hủy
          </button>
          <button
            type="button"
            className="button primary"
            disabled={!consent || submit.isPending}
            onClick={send}
          >
            {submit.isPending ? "Đang gửi…" : "Gửi yêu cầu"}
          </button>
        </>
      }
    >
      <label className="field">
        <span>Bạn muốn luật sư lưu ý điều gì? (tùy chọn)</span>
        <textarea
          rows={4}
          maxLength={2000}
          value={note}
          placeholder="Ví dụ: Tôi lo điều khoản phạt chậm bàn giao và tiến độ thanh toán."
          onChange={(e) => setNote(e.target.value)}
        />
      </label>
      <label className="check consent">
        <input type="checkbox" checked={consent} onChange={(e) => setConsent(e.target.checked)} />
        <span>
          Tôi đồng ý chia sẻ hợp đồng và bản phân tích này với luật sư của văn phòng để thẩm định. Trước
          khi gửi, không ai ngoài tôi xem được hợp đồng.
        </span>
      </label>
      {submit.error && (
        <Notice tone="bad">{apiErrorMessage(submit.error) ?? "Không gửi được. Thử lại sau."}</Notice>
      )}
    </Dialog>
  );
}

/** Project-like fields the profile may carry (the schema has no fixed project field). */
function projectOf(values: Record<string, unknown>): string | null {
  const key = Object.keys(values).find((k) => /du_an|toa_nha|cong_trinh/.test(k));
  const value = key ? values[key] : null;
  return typeof value === "string" && value.trim() ? value : null;
}

/**
 * Lawyer side: the client's question comes first, above the report; while the request waits
 * the conflict-of-interest check (parties, project, value) and accept / decline come first.
 */
export function LawyerRequestPanel({ record }: { record: ReportRecord }) {
  const content = record.report.report_json;
  const caId = content.case.ca_id;
  const { data: request } = useReviewRequest(caId, !mockEnabled);
  if (mockEnabled || !request) return null;
  if (request.status === "SUBMITTED") return <ConflictCheckPanel record={record} request={request} />;
  if (request.status === "DECLINED") return null;
  return (
    <div className="client-question" role="note">
      <Icon name="inbox" />
      <div>
        <b>{request.status === "COMPLETED" ? "Đã phát hành cho khách" : "Câu hỏi của khách hàng"}</b>
        <p>{request.client_note || "Khách không ghi câu hỏi cụ thể."}</p>
        {request.status === "COMPLETED" && request.lawyer_summary_note && (
          <p className="small muted">Ghi chú đã gửi: “{request.lawyer_summary_note}”</p>
        )}
      </div>
    </div>
  );
}

function ConflictCheckPanel({ record, request }: { record: ReportRecord; request: ReviewRequestRecord }) {
  const profile = record.report.report_json.contract_profile;
  const values = profile.profile as Record<string, unknown>;
  const accept = useAcceptReviewRequest();
  const decline = useDeclineReviewRequest();
  const [checkNote, setCheckNote] = useState("");
  const [declining, setDeclining] = useState(false);
  const [reason, setReason] = useState("");
  const value = profileValue("gia_tri_hop_dong", values.gia_tri_hop_dong, values);
  const project = projectOf(values);
  const busy = accept.isPending || decline.isPending;
  const failure = accept.error ?? decline.error;
  return (
    <section className="portal-panel conflict" aria-label="Kiểm tra xung đột lợi ích">
      <header className="conflict-head">
        <span className="badge tone-warn">Chờ tiếp nhận</span>
        <h3>Kiểm tra xung đột lợi ích trước khi tiếp nhận</h3>
        <p className="muted small">
          Đối chiếu các bên với danh sách khách hàng của văn phòng. Chỉ tiếp nhận khi không có xung đột.
        </p>
      </header>
      <div className="conflict-grid">
        <div>
          <h4>Các bên trong hợp đồng</h4>
          {profile.subjects?.length ? (
            <ul className="party-list">
              {profile.subjects.map((s) => (
                <li key={s.chu_the_id}>
                  <span className="muted small">{roleLabel(s.vai_tro)}</span>
                  <b>{s.ten_chu_the ?? "Không rõ tên"}</b>
                </li>
              ))}
            </ul>
          ) : (
            <p className="muted small">Không đọc được tên các bên — xem hợp đồng gốc.</p>
          )}
        </div>
        <div>
          <h4>Dự án / giá trị</h4>
          <dl className="mini-dl">
            <dt>Dự án</dt>
            <dd>{project ?? "Không ghi trong hợp đồng"}</dd>
            <dt>Giá trị hợp đồng</dt>
            <dd>{value ?? "Không đọc được"}</dd>
          </dl>
        </div>
        <div>
          <h4>Câu hỏi của khách</h4>
          <p className="client-note">{request.client_note || "Khách không ghi câu hỏi cụ thể."}</p>
          <p className="muted small">
            Đã đồng ý chia sẻ hợp đồng · gửi ngày {viDate(request.created_at.slice(0, 10))}
          </p>
        </div>
      </div>
      {declining ? (
        <div className="conflict-actions">
          <label className="field grow">
            <span>Lý do từ chối (khách sẽ thấy)</span>
            <input
              value={reason}
              maxLength={2000}
              placeholder="Ví dụ: Văn phòng đang đại diện cho chủ đầu tư của dự án này."
              onChange={(e) => setReason(e.target.value)}
            />
          </label>
          <button type="button" className="button ghost" disabled={busy} onClick={() => setDeclining(false)}>
            Quay lại
          </button>
          <button
            type="button"
            className="button danger"
            disabled={busy || reason.trim().length < 5}
            onClick={() => decline.mutate({ requestId: request.request_id, reason })}
          >
            Xác nhận từ chối
          </button>
        </div>
      ) : (
        <div className="conflict-actions">
          <label className="field grow">
            <span>Ghi chú kiểm tra xung đột (nội bộ, tùy chọn)</span>
            <input
              value={checkNote}
              maxLength={2000}
              placeholder="Ví dụ: Đã tra danh sách khách hàng, không trùng."
              onChange={(e) => setCheckNote(e.target.value)}
            />
          </label>
          <button type="button" className="button" disabled={busy} onClick={() => setDeclining(true)}>
            Từ chối
          </button>
          <button
            type="button"
            className="button primary"
            disabled={busy}
            onClick={() => accept.mutate({ requestId: request.request_id, note: checkNote })}
          >
            <Icon name="check" /> {accept.isPending ? "Đang tiếp nhận…" : "Không xung đột — Tiếp nhận"}
          </button>
        </div>
      )}
      {failure && <Notice tone="bad">{apiErrorMessage(failure) ?? "Không thực hiện được. Thử lại."}</Notice>}
    </section>
  );
}
