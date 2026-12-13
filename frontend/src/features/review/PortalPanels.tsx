import { useState } from "react";
import { Link } from "react-router-dom";

import { apiErrorMessage, type ReportRecord, type ReviewRequestRecord } from "../../shared/api/client";
import {
  useAcceptReviewRequest,
  useDeclineReviewRequest,
  useReviewRequest,
  useSubmitReviewRequest,
} from "../../shared/api/queries";
import { Dialog } from "../../shared/components/Dialog";
import { Icon } from "../../shared/components/icons";
import { Notice } from "../../shared/components/ui";
import { mockEnabled } from "../../shared/env";
import { profileValue, roleLabel } from "../../shared/profileValues";
import { viDate } from "../reports/explain";

const exportUrl = (baoCaoId: string, format: "pdf" | "docx") =>
  `/api/v1/reports/${encodeURIComponent(baoCaoId)}/export?format=${format}`;

const STEPS = ["Tải lên", "AI phân tích", "Luật sư thẩm định", "Bản chính thức"] as const;

/** 0-based index of the step in progress; STEPS.length when everything is done. */
function currentStep(request: ReviewRequestRecord | null | undefined, published: boolean): number {
  if (published || request?.status === "COMPLETED") return STEPS.length;
  if (request?.status === "SUBMITTED" || request?.status === "IN_REVIEW") return 2;
  return 2; // the AI report exists; the lawyer step is next and optional
}

function Progress({ step, waiting }: { step: number; waiting: boolean }) {
  return (
    <ol className="progress-steps" aria-label="Tiến trình hồ sơ">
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

/**
 * Client side of the report: where the file stands, the "send to a lawyer" call to action,
 * and, once a lawyer published, the official result with their note and downloads.
 */
export function ClientReviewPanel({ record }: { record: ReportRecord }) {
  const report = record.report;
  const caId = report.report_json.case.ca_id;
  const published = report.report_status === "PUBLISHED";
  const { data: request, error } = useReviewRequest(caId, !mockEnabled);
  const [open, setOpen] = useState(false);
  if (mockEnabled) return null;
  const status = request?.status;
  const waiting = status === "SUBMITTED" || status === "IN_REVIEW";
  const step = currentStep(request, published);
  const officialId = request?.published_bao_cao_id ?? (published ? report.bao_cao_id : null);

  return (
    <section className="portal-panel client" aria-label="Thẩm định của luật sư">
      <Progress step={step} waiting={waiting} />
      {error ? (
        <Notice tone="warn">Chưa tải được trạng thái gửi luật sư. Thử tải lại trang.</Notice>
      ) : status === "COMPLETED" || published ? (
        <div className="official-card">
          <div className="official-head">
            <span className="official-seal">
              <Icon name="shield" />
            </span>
            <div>
              <h3>Bản chính thức đã được luật sư xác nhận</h3>
              <p className="muted small">
                {request?.updated_at ? `Phát hành ngày ${viDate(request.updated_at.slice(0, 10))}. ` : ""}
                Kết luận dưới đây đã được luật sư rà soát và chịu trách nhiệm chuyên môn.
              </p>
            </div>
          </div>
          {request?.lawyer_summary_note && (
            <blockquote className="lawyer-note">
              <span className="small muted">Ý kiến của luật sư</span>
              <p>{request.lawyer_summary_note}</p>
            </blockquote>
          )}
          {officialId && (
            <div className="actions">
              {officialId !== report.bao_cao_id && (
                <Link className="button primary" to={`/reports/${officialId}`}>
                  Mở bản chính thức
                </Link>
              )}
              <a className="button" href={exportUrl(officialId, "pdf")}>
                <Icon name="download" /> Tải PDF
              </a>
              <a className="button" href={exportUrl(officialId, "docx")}>
                <Icon name="download" /> Tải Word (DOCX)
              </a>
            </div>
          )}
        </div>
      ) : waiting ? (
        <div className={`status-banner ${status === "IN_REVIEW" ? "tone-info" : "tone-warn"}`}>
          <Icon name={status === "IN_REVIEW" ? "scale" : "send"} />
          <div>
            <b>
              {status === "IN_REVIEW"
                ? "Luật sư đã tiếp nhận và đang thẩm định hồ sơ của bạn."
                : "Đã gửi cho văn phòng luật sư — đang chờ tiếp nhận."}
            </b>
            <p className="small muted">
              Bạn sẽ nhận thông báo (và email nếu có) khi bản chính thức được phát hành. Trong lúc chờ,
              bản nháp AI bên dưới vẫn xem được.
            </p>
            {request?.client_note && <p className="small">Câu hỏi của bạn: “{request.client_note}”</p>}
          </div>
        </div>
      ) : (
        <div className="cta-card">
          {status === "DECLINED" && (
            <Notice tone="warn">
              Văn phòng chưa thể tiếp nhận hồ sơ này
              {request?.conflict_check_note ? `: ${request.conflict_check_note}` : "."} Bạn có thể gửi lại
              sau hoặc liên hệ văn phòng.
            </Notice>
          )}
          <div className="cta-row">
            <div>
              <h3>Đây là bản nháp do AI tạo — chỉ bạn nhìn thấy</h3>
              <p className="muted small">
                Muốn có ý kiến pháp lý chính thức? Gửi hồ sơ cho luật sư thẩm định. Luật sư chỉ xem được
                hợp đồng sau khi bạn đồng ý gửi.
              </p>
            </div>
            <button type="button" className="button primary" onClick={() => setOpen(true)}>
              <Icon name="send" /> Gửi luật sư thẩm định
            </button>
          </div>
        </div>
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
          khi gửi, không ai ngoài tôi xem được hồ sơ.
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
 * Lawyer side: the client's question stays pinned above the report; while the request waits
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
            <dd>{project ?? "Không ghi trong hồ sơ"}</dd>
            <dt>Giá trị hợp đồng</dt>
            <dd>{value ?? "Không đọc được"}</dd>
          </dl>
        </div>
        <div>
          <h4>Câu hỏi của khách</h4>
          <p className="client-note">{request.client_note || "Khách không ghi câu hỏi cụ thể."}</p>
          <p className="muted small">
            Đã đồng ý chia sẻ hồ sơ · gửi ngày {viDate(request.created_at.slice(0, 10))}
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
