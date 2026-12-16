import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";

import {
  apiErrorMessage,
  type ClientIntake,
  type ContractProfile,
  type ReportRecord,
  type ReviewRequestRecord,
} from "../../shared/api/client";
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

export const INTAKE_DOCS: { id: NonNullable<ClientIntake["giay_to_kem_theo"]>[number]; label: string }[] = [
  { id: "THONG_BAO_DU_DIEU_KIEN_BAN", label: "Thông báo đủ điều kiện bán của Sở Xây dựng" },
  { id: "THU_BAO_LANH_NGAN_HANG", label: "Thư bảo lãnh ngân hàng" },
  { id: "PHIEU_DAT_COC_BIEN_NHAN", label: "Phiếu đặt cọc / biên nhận đã đóng tiền" },
  { id: "PHU_LUC_HOP_DONG", label: "Phụ lục hoặc văn bản thỏa thuận kèm theo" },
  { id: "CHUA_CO_GIAY_TO", label: "Chưa có giấy tờ nào đi kèm" },
];

export const INTAKE_DOC_LABEL: Record<string, string> = Object.fromEntries(
  INTAKE_DOCS.map((d) => [d.id, d.label]),
);

/**
 * Client side of the report, one block: where the file stands and the one thing to do next
 * (send to a lawyer, wait, or take the official result with the lawyer's note).
 */
export function ClientReviewPanel({
  record,
  unread = false,
  dialogOpen,
  onDialogOpenChange,
}: {
  record: ReportRecord;
  unread?: boolean;
  dialogOpen?: boolean;
  onDialogOpenChange?: (open: boolean) => void;
}) {
  const report = record.report;
  const caId = report.report_json.case.ca_id;
  const published = report.report_status === "PUBLISHED";
  const { data: request, error, isPending } = useReviewRequest(caId, !mockEnabled);
  const [internalOpen, setInternalOpen] = useState(false);
  const open = dialogOpen ?? internalOpen;
  const setOpen = onDialogOpenChange ?? setInternalOpen;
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
      <SubmitDialog
        open={open}
        onClose={() => setOpen(false)}
        caId={caId}
        runId={record.run_id}
        profile={report.report_json.contract_profile}
      />
    </section>
  );
}

/** Whether C02 left this fact undecided so the client intake should ask it in plain Vietnamese. */
export function visibleIntakeQuestions(profileValues: ContractProfile["profile"]) {
  return {
    askPurpose: profileValues.muc_dich_giao_dich == null,
    askSellerType:
      profileValues.ben_ban_la_chu_dau_tu == null || profileValues.la_nha_xay_moi == null,
    askAssetStatus: profileValues.tinh_trang_tai_san == null,
  };
}

function SubmitDialog({
  open,
  onClose,
  caId,
  runId,
  profile,
}: {
  open: boolean;
  onClose: () => void;
  caId: string;
  runId: string;
  profile: ContractProfile;
}) {
  const submit = useSubmitReviewRequest(caId);
  const pv = profile.profile;
  const needed = visibleIntakeQuestions(pv);
  const [purpose, setPurpose] = useState<"" | "TIEU_DUNG_KHONG_THUONG_MAI" | "KINH_DOANH">("");
  const [sellerKind, setSellerKind] = useState<"" | "CDT_MOI" | "CHUYEN_NHUONG">("");
  const [assetStatus, setAssetStatus] = useState<"" | "HINH_THANH_TRONG_TUONG_LAI" | "CO_SAN">("");
  const [signed, setSigned] = useState<"" | "DRAFT" | "SIGNED">("");
  const [deposited, setDeposited] = useState<"" | "YES" | "NO">("");
  const [docs, setDocs] = useState<NonNullable<ClientIntake["giay_to_kem_theo"]>>([]);
  const [note, setNote] = useState("");
  const [consent, setConsent] = useState(false);

  const toggleDoc = (id: NonNullable<ClientIntake["giay_to_kem_theo"]>[number]) => {
    setDocs((prev) => {
      if (id === "CHUA_CO_GIAY_TO") {
        return prev.includes(id) ? [] : ["CHUA_CO_GIAY_TO"];
      }
      const next = prev.filter((item) => item !== "CHUA_CO_GIAY_TO");
      return next.includes(id) ? next.filter((item) => item !== id) : [...next, id];
    });
  };

  const resetForm = () => {
    setPurpose("");
    setSellerKind("");
    setAssetStatus("");
    setSigned("");
    setDeposited("");
    setDocs([]);
    setNote("");
    setConsent(false);
  };

  const close = () => {
    submit.reset();
    onClose();
  };

  const buildIntake = (): ClientIntake => {
    const intake: ClientIntake = {};
    if (needed.askPurpose && purpose) intake.muc_dich_giao_dich = purpose;
    if (needed.askSellerType && sellerKind) {
      intake.ben_ban_la_chu_dau_tu = sellerKind === "CDT_MOI";
      intake.la_nha_xay_moi = sellerKind === "CDT_MOI";
    }
    if (needed.askAssetStatus && assetStatus) intake.tinh_trang_tai_san = assetStatus;
    if (signed) intake.da_ky_hop_dong = signed === "SIGNED";
    if (deposited) intake.da_dat_coc_hoac_dong_tien = deposited === "YES";
    if (docs.length > 0) intake.giay_to_kem_theo = docs;
    return intake;
  };

  const send = () =>
    submit.mutate(
      {
        run_id: runId,
        client_note: note.trim(),
        consent_shared: consent,
        client_intake: buildIntake(),
      },
      {
        onSuccess: () => {
          resetForm();
          onClose();
        },
      },
    );

  const detectedFacts = [
    pv.muc_dich_giao_dich && `Mục đích: ${profileValue("muc_dich_giao_dich", pv.muc_dich_giao_dich, pv)}`,
    pv.ben_ban_la_chu_dau_tu != null &&
      (pv.ben_ban_la_chu_dau_tu ? "Mua từ chủ đầu tư" : "Bên bán không phải chủ đầu tư"),
    pv.tinh_trang_tai_san && `Tình trạng: ${profileValue("tinh_trang_tai_san", pv.tinh_trang_tai_san, pv)}`,
  ].filter(Boolean);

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
      <p className="small muted">
        Trả lời nhanh vài câu dưới đây (mất ~15 giây) để luật sư đối chiếu đúng quy định cho trường hợp của bạn.
      </p>
      {detectedFacts.length > 0 && (
        <p className="intake-detected">
          <b>AI đã đọc sẵn trong hợp đồng:</b> {detectedFacts.join(" · ")}
        </p>
      )}

      <div className="intake-group">
        {needed.askPurpose && (
          <label className="field">
            <span>1. Bạn mua căn hộ này để ở hay đầu tư / kinh doanh?</span>
            <select value={purpose} onChange={(e) => setPurpose(e.target.value as typeof purpose)}>
              <option value="">Chưa rõ / bỏ qua</option>
              <option value="TIEU_DUNG_KHONG_THUONG_MAI">Mua để ở (tiêu dùng cá nhân)</option>
              <option value="KINH_DOANH">Mua để đầu tư / kinh doanh</option>
            </select>
          </label>
        )}

        {needed.askSellerType && (
          <label className="field">
            <span>Bạn mua trực tiếp từ Chủ đầu tư dự án xây mới hay mua chuyển nhượng lại?</span>
            <select
              value={sellerKind}
              onChange={(e) => setSellerKind(e.target.value as typeof sellerKind)}
            >
              <option value="">Chưa rõ / bỏ qua</option>
              <option value="CDT_MOI">Mua trực tiếp từ Chủ đầu tư (nhà xây mới)</option>
              <option value="CHUYEN_NHUONG">Mua chuyển nhượng lại từ cá nhân / bên khác</option>
            </select>
          </label>
        )}

        {needed.askAssetStatus && (
          <label className="field">
            <span>Căn hộ hiện đã xây xong bàn giao ngay hay đang xây (hình thành trong tương lai)?</span>
            <select
              value={assetStatus}
              onChange={(e) => setAssetStatus(e.target.value as typeof assetStatus)}
            >
              <option value="">Chưa rõ / bỏ qua</option>
              <option value="HINH_THANH_TRONG_TUONG_LAI">Đang xây (hình thành trong tương lai)</option>
              <option value="CO_SAN">Đã xây xong / có sẵn</option>
            </select>
          </label>
        )}

        <div className="field-row">
          <label className="field">
            <span>Hợp đồng này bạn sắp ký hay đã ký rồi?</span>
            <select value={signed} onChange={(e) => setSigned(e.target.value as typeof signed)}>
              <option value="">Chưa chọn</option>
              <option value="DRAFT">Dự thảo — sắp ký</option>
              <option value="SIGNED">Đã ký kết</option>
            </select>
          </label>
          <label className="field">
            <span>Bạn đã đặt cọc / đóng tiền chưa?</span>
            <select value={deposited} onChange={(e) => setDeposited(e.target.value as typeof deposited)}>
              <option value="">Chưa chọn</option>
              <option value="NO">Chưa đóng tiền</option>
              <option value="YES">Đã đặt cọc / đóng tiền</option>
            </select>
          </label>
        </div>

        <fieldset className="intake-docs">
          <legend>Chủ đầu tư đã gửi kèm giấy tờ pháp lý nào chưa?</legend>
          {INTAKE_DOCS.map((doc) => (
            <label key={doc.id} className="check">
              <input
                type="checkbox"
                checked={docs.includes(doc.id)}
                onChange={() => toggleDoc(doc.id)}
              />
              <span>{doc.label}</span>
            </label>
          ))}
        </fieldset>
      </div>

      <label className="field">
        <span>Bạn muốn luật sư lưu ý thêm điều gì? (tùy chọn)</span>
        <textarea
          rows={3}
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
