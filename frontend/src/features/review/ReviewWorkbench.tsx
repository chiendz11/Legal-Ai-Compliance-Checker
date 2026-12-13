import { useMemo, useState, type FormEvent } from "react";
import { useNavigate } from "react-router-dom";

import {
  apiErrorCode,
  apiErrorMessage,
  type ReportContent,
  type ReportRecord,
  type ReviewAction,
  type TargetReviewState,
} from "../../shared/api/client";
import {
  useAddReview,
  useBulkConfirm,
  usePublishReport,
  useRebuildReport,
  useReviewState,
} from "../../shared/api/queries";
import { useCan } from "../../shared/auth";
import { Dialog } from "../../shared/components/Dialog";
import {
  Disclosure,
  Empty,
  LoadState,
  Notice,
  Section,
  StatusBadge,
} from "../../shared/components/ui";
import { label, type LabelKind } from "../../shared/labels";
import { AiSuggestionNote } from "../assessments/compliance/ComplianceSection";
import { readableReason } from "../reports/explain";
import { type TabTarget, useReportNav } from "../reports/nav";
import { criterionText, requirementText, riskTitle } from "../reports/reportIndex";
import {
  criterionDisplayStatus,
  requirementDisplayStatus,
  type ReportPresentation,
} from "../reports/assessmentStatus";
import { readRecommendation } from "../reports/recommendation";

type Field = { name: string; title: string; options?: readonly string[]; labels?: LabelKind };
type Kind = {
  title: string;
  tab: TabTarget;
  fields: Field[]; // what an OVERRIDE may change; mirrors backend TARGETS
};

const SEVERITY = ["LOW", "MEDIUM", "HIGH", "CRITICAL", "REVIEW_REQUIRED"] as const;
const KINDS: Record<string, Kind> = {
  ket_qua_tuan_thu: {
    title: "Kết luận quy định",
    tab: "compliance",
    fields: [
      {
        name: "status",
        title: "Trạng thái",
        options: ["COMPLIANT", "PARTIAL", "NON_COMPLIANT", "INSUFFICIENT"],
        labels: "requirement",
      },
    ],
  },
  ket_qua_tieu_chi: {
    title: "Điểm kiểm tra",
    tab: "compliance",
    fields: [
      {
        name: "finding",
        title: "Kết quả",
        options: ["SATISFIED", "MISSING", "VIOLATED", "UNKNOWN"],
        labels: "criterion",
      },
      { name: "giai_thich", title: "Giải thích" },
    ],
  },
  phat_hien_vien_dan: {
    title: "Viện dẫn",
    tab: "citations",
    fields: [
      {
        name: "status",
        title: "Trạng thái",
        options: ["VALID", "STALE", "INVALID", "UNKNOWN"],
        labels: "citation",
      },
      { name: "ly_do", title: "Lý do" },
    ],
  },
  ket_qua_rui_ro: {
    title: "Rủi ro",
    tab: "risks",
    fields: [
      { name: "severity", title: "Mức độ", options: SEVERITY, labels: "severity" },
      { name: "giai_thich", title: "Giải thích" },
    ],
  },
  khuyen_nghi_danh_gia: {
    title: "Khuyến nghị",
    tab: "recommendations",
    fields: [
      { name: "uu_tien", title: "Ưu tiên", options: SEVERITY, labels: "severity" },
      { name: "noi_dung", title: "Nội dung" },
    ],
  },
};

const ACTIONS: { action: ReviewAction; text: string }[] = [
  { action: "CONFIRM", text: "Xác nhận" },
  { action: "OVERRIDE", text: "Chỉnh sửa" },
  { action: "REQUEST_MORE_EVIDENCE", text: "Yêu cầu bổ sung" },
  { action: "REJECT", text: "Bác bỏ" },
  { action: "COMMENT", text: "Ghi chú" },
];

/** Decisions that replace or discard the machine result ask once before they are stored. */
const CONFIRM_ACTIONS: Partial<Record<ReviewAction, string>> = {
  OVERRIDE: "Thay kết quả của máy bằng nội dung bạn vừa sửa?",
  REJECT: "Bác bỏ kết quả của máy cho mục này?",
};

type Machine = {
  title: string;
  values: Record<string, unknown>;
  focus: string;
  /** Status as presented (review-scope dispositions applied); the stored one stays in values. */
  displayStatus?: string;
  /** Field values as presented (e.g. recommendation text with bound slots). */
  displayValues?: Record<string, unknown>;
};

/** Machine values of each target, read from the report (which never contains reviewer edits). */
function machineIndex(content: ReportContent, presentation?: ReportPresentation | null) {
  const map = new Map<string, Machine>();
  const put = (kind: string, id: string, machine: Machine) => map.set(`${kind}/${id}`, machine);
  for (const r of content.compliance.requirement_results)
    put("ket_qua_tuan_thu", r.tuan_thu_id, {
      title: requirementText(r),
      values: r,
      focus: r.yeu_cau_ca_id,
      displayStatus:
        presentation?.requirements[r.tuan_thu_id]?.display_status ?? requirementDisplayStatus(r),
    });
  for (const c of content.compliance.criterion_results)
    put("ket_qua_tieu_chi", c.ket_qua_id, {
      title: criterionText(c),
      values: c,
      focus: c.ket_qua_id,
      displayStatus:
        presentation?.criteria[c.ket_qua_id]?.display_status ?? criterionDisplayStatus(c),
    });
  for (const f of content.citation_validation.findings)
    put("phat_hien_vien_dan", f.finding_id, {
      title: f.vien_dan_id,
      values: f,
      focus: f.finding_id,
    });
  for (const r of [
    ...content.risks.compliance,
    ...content.risks.citation,
    ...content.risks.verification,
  ])
    put("ket_qua_rui_ro", r.ket_qua_rui_ro_id, {
      title: riskTitle(r),
      values: r,
      focus: r.ket_qua_rui_ro_id,
    });
  for (const k of content.recommendations) {
    const text = presentation?.recommendations[k.khuyen_nghi_ca_id]?.text ?? k.noi_dung;
    put("khuyen_nghi_danh_gia", k.khuyen_nghi_ca_id, {
      title: readRecommendation(text).action,
      values: k,
      focus: k.khuyen_nghi_ca_id,
      displayValues: { noi_dung: text },
    });
  }
  return map;
}

const keyOf = (t: { doi_tuong_loai: string; doi_tuong_id: string }) =>
  `${t.doi_tuong_loai}/${t.doi_tuong_id}`;

type Filter = "all" | "open" | "blocking";
const PAGE = 50;

/**
 * Reviewer workbench (C12): each machine finding gets a decision with a reason. Edits are an
 * effective layer on top of the AI output, and every review quotes the hash it saw so two
 * reviewers cannot silently overwrite each other. Publication needs a rebuilt version.
 */
export function ReviewWorkbench({ record }: { record: ReportRecord }) {
  const caId = record.report.ca_id;
  const state = useReviewState(caId, record.run_id);
  const machine = useMemo(
    () => machineIndex(record.report.report_json, record.presentation),
    [record],
  );
  const [filter, setFilter] = useState<Filter>("all");
  // A run can have hundreds of findings; render them a page at a time.
  const [limit, setLimit] = useState(PAGE);
  if (!state.data) return <LoadState error={state.error} />;
  const { targets, blockers, review_revision: revision } = state.data;
  const blocking = new Set(blockers.map((b) => `${b.doi_tuong_loai}/${b.doi_tuong_id}`));
  const shown = targets.filter((t) =>
    filter === "open"
      ? t.latest_decision == null
      : filter === "blocking"
        ? blocking.has(keyOf(t))
        : true,
  );
  const reviewed = targets.filter((t) => t.latest_decision != null).length;
  const locked = record.report.report_status === "PUBLISHED";

  return (
    <Section
      title="Rà soát và phát hành"
      description="Chuyên viên xác nhận, sửa hoặc yêu cầu bổ sung từng kết luận của máy, rồi phát hành báo cáo chính thức. Mọi quyết định được lưu lại và không sửa được; kết quả máy gốc vẫn giữ nguyên để đối chiếu."
    >
      <PublishPanel
        record={record}
        revision={revision}
        blockers={blockers.length}
        reviewed={reviewed}
        total={targets.length}
      />
      {!locked && reviewed < targets.length && (
        <BulkConfirm caId={caId} runId={record.run_id} open={targets.length - reviewed} />
      )}
      <div className="filters" role="group" aria-label="Lọc mục rà soát">
        {(
          [
            ["all", `Tất cả (${targets.length})`],
            ["open", `Chưa rà soát (${targets.length - reviewed})`],
            ["blocking", `Chặn phát hành (${blockers.length})`],
          ] as const
        ).map(([id, text]) => (
          <button
            key={id}
            type="button"
            className="button"
            aria-pressed={filter === id}
            onClick={() => {
              setFilter(id);
              setLimit(PAGE);
            }}
          >
            {text}
          </button>
        ))}
      </div>
      {shown.length === 0 ? (
        <Empty>Không có mục nào trong bộ lọc này.</Empty>
      ) : (
        <div className="stack">
          {shown.slice(0, limit).map((target) => (
            <TargetCard
              key={keyOf(target)}
              caId={caId}
              runId={record.run_id}
              target={target}
              machine={machine.get(keyOf(target))}
              blocking={blocking.has(keyOf(target))}
              locked={record.report.report_status === "PUBLISHED"}
            />
          ))}
          {shown.length > limit && (
            <div className="actions">
              <button type="button" className="button" onClick={() => setLimit(limit + PAGE)}>
                Xem thêm {Math.min(PAGE, shown.length - limit)} mục ({limit}/{shown.length})
              </button>
            </div>
          )}
        </div>
      )}
    </Section>
  );
}

function PublishPanel({
  record,
  revision,
  blockers,
  reviewed,
  total,
}: {
  record: ReportRecord;
  revision: string;
  blockers: number;
  reviewed: number;
  total: number;
}) {
  const navigate = useNavigate();
  const can = useCan();
  const rebuild = useRebuildReport(record.report.ca_id, record.run_id);
  const publish = usePublishReport();
  const published = record.report.report_status === "PUBLISHED";
  const current = record.review_revision === revision;
  const ready = current && revision !== "none" && blockers === 0 && !published;
  const open = (id: string) => navigate(`/reports/${encodeURIComponent(id)}?tab=review`);
  const error = rebuild.error ?? publish.error;
  const [confirming, setConfirming] = useState(false);
  const [note, setNote] = useState("");

  return (
    <div className="card-flat review-panel">
      <Dialog
        open={confirming}
        title="Phát hành báo cáo chính thức"
        onClose={() => setConfirming(false)}
        footer={
          <>
            <button type="button" className="button ghost" onClick={() => setConfirming(false)}>
              Hủy
            </button>
            <button
              type="button"
              className="button primary"
              disabled={publish.isPending}
              onClick={() =>
                publish.mutate(
                  { baoCaoId: record.report.bao_cao_id, revision, note: note.trim() || undefined },
                  {
                    onSuccess: (next) => {
                      setConfirming(false);
                      open(next.report.bao_cao_id);
                    },
                  },
                )
              }
            >
              {publish.isPending ? "Đang phát hành…" : "Phát hành và báo cho khách"}
            </button>
          </>
        }
      >
        <p>
          Sau khi phát hành, phiên bản này <b>không sửa hay rút lại được nữa</b>. Nếu hồ sơ do khách gửi,
          khách nhận thông báo kèm đường dẫn xem báo cáo (email không đính kèm tệp hợp đồng).
        </p>
        <label className="field">
          <span>Ý kiến tóm tắt gửi khách hàng (tùy chọn)</span>
          <textarea
            rows={5}
            maxLength={4000}
            value={note}
            placeholder="Ví dụ: Hợp đồng nhìn chung đáp ứng quy định; cần đàm phán lại điều 8 về phạt chậm bàn giao trước khi ký."
            onChange={(e) => setNote(e.target.value)}
          />
        </label>
        {publish.error && (
          <Notice tone="bad">{apiErrorMessage(publish.error) ?? "Không phát hành được."}</Notice>
        )}
      </Dialog>
      <p>
        Đã rà soát <strong>{reviewed}</strong>/{total} mục
        {reviewed > 0 && !current && " · có rà soát mới chưa đưa vào báo cáo"}
      </p>
      {published ? (
        <Notice tone="info">Phiên bản này đã phát hành và không thay đổi được nữa.</Notice>
      ) : !current ? (
        <Notice tone="warn">
          Có rà soát mới hơn phiên bản báo cáo đang xem. Tạo phiên bản mới để đưa các rà soát
          vào báo cáo trước khi phát hành.
        </Notice>
      ) : blockers > 0 ? (
        <Notice tone="warn">
          Còn {blockers} mục chặn phát hành. Mỗi kết quả cần được Xác nhận hoặc Chỉnh sửa; Ghi chú
          chưa phải là duyệt. Mục đang Yêu cầu bổ sung hoặc bị Bác bỏ vẫn chặn phát hành.
        </Notice>
      ) : revision === "none" ? (
        <Notice tone="info">Cần rà soát ít nhất một mục trước khi phát hành.</Notice>
      ) : null}
      {error && (
        <Notice tone="bad">{apiErrorMessage(error) ?? "Không thực hiện được thao tác."}</Notice>
      )}
      <div className="actions">
        {!published && !current && (can("reviewer") || can("uploader")) && (
          <button
            type="button"
            className="button primary"
            disabled={rebuild.isPending}
            onClick={() =>
              rebuild.mutate(undefined, { onSuccess: (next) => open(next.report.bao_cao_id) })
            }
          >
            {rebuild.isPending ? "Đang tạo…" : "Tạo phiên bản báo cáo từ các rà soát"}
          </button>
        )}
        {!published && can("publisher") && (
          <button
            type="button"
            className="button primary"
            disabled={!ready || publish.isPending}
            title={ready ? undefined : "Chưa đủ điều kiện phát hành"}
            onClick={() => setConfirming(true)}
          >
            {publish.isPending ? "Đang phát hành…" : "Phát hành báo cáo"}
          </button>
        )}
      </div>
    </div>
  );
}

const BULK_SCOPES = [
  {
    id: "COMPLIANT_ONLY",
    text: "Chỉ các mục máy kết luận đạt / hợp lệ",
    hint: "An toàn nhất: tiêu chí đáp ứng, yêu cầu tuân thủ, trích dẫn còn hiệu lực.",
  },
  {
    id: "TRANSITION_UNKNOWN",
    text: "Các mục chưa đủ căn cứ (chuyển tiếp / chưa xác định)",
    hint: "Xác nhận rằng chưa đủ dữ liệu để kết luận, không phải xác nhận là đạt.",
  },
  {
    id: "ALL_UNREVIEWED_NON_VIOLATED",
    text: "Mọi mục chưa rà soát và không có dấu hiệu vi phạm",
    hint: "Bao gồm cả hai nhóm trên và các mục thông tin khác không bất lợi.",
  },
] as const;

/**
 * Confirm many non-adverse findings at once. The server picks the items and never includes a
 * violation, a non-compliant requirement or a high risk; each one still gets its own audited
 * review event quoting the hash it confirmed.
 */
function BulkConfirm({ caId, runId, open }: { caId: string; runId: string; open: number }) {
  const can = useCan();
  const bulk = useBulkConfirm(caId, runId);
  const [show, setShow] = useState(false);
  const [scope, setScope] = useState<(typeof BULK_SCOPES)[number]["id"]>("COMPLIANT_ONLY");
  const [reason, setReason] = useState("Đã đối chiếu, đồng ý với kết luận của máy cho nhóm không vi phạm.");
  if (!can("reviewer")) return null;
  const close = () => {
    setShow(false);
    bulk.reset();
  };
  return (
    <div className="bulk-bar">
      <span className="small muted">{open} mục chưa rà soát.</span>
      <button type="button" className="button" onClick={() => setShow(true)}>
        <svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true">
          <path d="M3 12l4 4 8-8M11 16l1 1 9-9" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
        </svg>
        Duyệt nhanh nhóm không vi phạm
      </button>
      <Dialog
        open={show}
        title="Duyệt nhanh nhóm không vi phạm"
        onClose={close}
        footer={
          bulk.data ? (
            <button type="button" className="button primary" onClick={close}>
              Xong
            </button>
          ) : (
            <>
              <button type="button" className="button ghost" onClick={close}>
                Hủy
              </button>
              <button
                type="button"
                className="button primary"
                disabled={bulk.isPending || reason.trim().length < 5}
                onClick={() => bulk.mutate({ scope, reason: reason.trim() })}
              >
                {bulk.isPending ? "Đang xác nhận…" : "Xác nhận hàng loạt"}
              </button>
            </>
          )
        }
      >
        {bulk.data ? (
          <Notice tone="info">
            Đã xác nhận <b>{bulk.data.confirmed_count}</b> mục
            {bulk.data.skipped_count > 0 && `; bỏ qua ${bulk.data.skipped_count} mục có dấu hiệu bất lợi hoặc ngoài phạm vi đã chọn`}
            . Tạo phiên bản báo cáo mới để đưa các rà soát này vào trước khi phát hành.
          </Notice>
        ) : (
          <>
            <p className="small">
              Hệ thống <b>không bao giờ</b> tự xác nhận mục vi phạm, chưa đạt hoặc rủi ro cao — những mục
              đó vẫn cần luật sư xem từng mục. Mỗi mục được ghi nhật ký rà soát riêng.
            </p>
            <fieldset className="scope-list">
              <legend>Phạm vi</legend>
              {BULK_SCOPES.map((option) => (
                <label key={option.id} className="check">
                  <input
                    type="radio"
                    name="bulk-scope"
                    checked={scope === option.id}
                    onChange={() => setScope(option.id)}
                  />
                  <span>
                    <b>{option.text}</b>
                    <span className="small muted block">{option.hint}</span>
                  </span>
                </label>
              ))}
            </fieldset>
            <label className="field">
              <span>Lý do (ghi vào nhật ký rà soát)</span>
              <textarea rows={3} maxLength={4000} value={reason} onChange={(e) => setReason(e.target.value)} />
            </label>
            {bulk.error && (
              <Notice tone="bad">{apiErrorMessage(bulk.error) ?? "Không xác nhận được. Thử lại."}</Notice>
            )}
          </>
        )}
      </Dialog>
    </div>
  );
}

function TargetCard({
  caId,
  runId,
  target,
  machine,
  blocking,
  locked,
}: {
  caId: string;
  runId: string;
  target: TargetReviewState;
  machine: Machine | undefined;
  blocking: boolean;
  locked: boolean;
}) {
  const kind = KINDS[target.doi_tuong_loai];
  const { go } = useReportNav();
  const can = useCan();
  const [editing, setEditing] = useState(false);
  const overrides = target.overrides ?? {};
  const explained = typeof machine?.values.giai_thich === "string";
  const raw = explained ? String(machine?.values.giai_thich) : "";
  return (
    <article className={`card-flat review-target${blocking ? " blocking" : ""}`}>
      <div className="criterion-head">
        <span className="badge tone-neutral">{kind?.title ?? target.doi_tuong_loai}</span>
        <strong className="card-title">{machine?.title ?? target.doi_tuong_id}</strong>
        {target.latest_decision ? (
          <StatusBadge kind="reviewAction" code={target.latest_decision} />
        ) : (
          <span className="badge tone-unknown">Chưa rà soát</span>
        )}
        {blocking && <span className="badge tone-bad">Chặn phát hành</span>}
      </div>
      <dl className="fields compact">
        {kind?.fields.map((field) => {
          const before = machine?.values[field.name];
          const isStatus = field.name === "status" || field.name === "finding";
          const shown =
            (isStatus ? machine?.displayStatus : machine?.displayValues?.[field.name]) ?? before;
          const after = overrides[field.name];
          return (
            <div key={field.name}>
              <dt>{field.title}</dt>
              <dd>
                <FieldValue field={field} value={shown} />
                {isStatus && shown !== before && (
                  <span className="small muted">
                    {" "}
                    · kết quả gốc của máy: <FieldValue field={field} value={before} />
                  </span>
                )}
                {!isStatus && shown !== before && (
                  <details className="small muted">
                    <summary>Nội dung gốc máy đã lưu</summary>
                    <FieldValue field={field} value={before} />
                  </details>
                )}
                {after !== undefined && (
                  <>
                    {" → "}
                    <ins>
                      <FieldValue field={field} value={after} />
                    </ins>{" "}
                    <span className="muted small">(chuyên viên chỉnh)</span>
                  </>
                )}
              </dd>
            </div>
          );
        })}
      </dl>
      {target.doi_tuong_loai === "ket_qua_tieu_chi" && (
        <AiSuggestionNote reason={machine?.values.uncertainty_reason as string | null} />
      )}
      {raw && raw !== readableReason(raw) && (
        <Disclosure summary="Chi tiết kỹ thuật">
          <p className="small muted">{raw}</p>
          <p className="small muted">
            Mã mục: <code>{target.doi_tuong_id}</code>
          </p>
        </Disclosure>
      )}
      <p className="small muted" title={target.doi_tuong_id}>
        {target.review_count > 0 ? `${target.review_count} lần rà soát · ` : ""}
        {machine && kind && (
          <button type="button" className="link" onClick={() => go(kind.tab, machine.focus)}>
            Xem trong báo cáo
          </button>
        )}
      </p>
      {!locked &&
        can("reviewer") &&
        (editing ? (
          <ReviewForm
            caId={caId}
            runId={runId}
            target={target}
            kind={kind}
            current={{ ...machine?.values, ...overrides }}
            onDone={() => setEditing(false)}
          />
        ) : (
          <button type="button" className="button" onClick={() => setEditing(true)}>
            Rà soát mục này
          </button>
        ))}
    </article>
  );
}

function FieldValue({ field, value }: { field: Field; value: unknown }) {
  if (value == null || value === "") return <span className="muted">—</span>;
  if (field.labels) return <>{label(field.labels, String(value)).text}</>;
  // Machine explanations are engine traces; show the plain reason (raw text is below).
  if (field.name === "giai_thich") return <>{readableReason(String(value))}</>;
  return <>{String(value)}</>;
}

function ReviewForm({
  caId,
  runId,
  target,
  kind,
  current,
  onDone,
}: {
  caId: string;
  runId: string;
  target: TargetReviewState;
  kind: Kind | undefined;
  current: Record<string, unknown>;
  onDone: () => void;
}) {
  const add = useAddReview(caId, runId);
  const [action, setAction] = useState<ReviewAction>("CONFIRM");
  const [reason, setReason] = useState("");
  const [values, setValues] = useState<Record<string, string>>(() =>
    Object.fromEntries((kind?.fields ?? []).map((f) => [f.name, String(current[f.name] ?? "")])),
  );
  // Only fields the reviewer actually changed are sent; the server rejects no-op overrides.
  const changed = Object.fromEntries(
    Object.entries(values).filter(([name, value]) => value !== String(current[name] ?? "")),
  );
  const overrideEmpty = action === "OVERRIDE" && Object.keys(changed).length === 0;

  function submit(event: FormEvent) {
    event.preventDefault();
    const weighty = CONFIRM_ACTIONS[action];
    if (
      weighty &&
      !window.confirm(`${weighty}\n\nQuyết định được lưu vào nhật ký rà soát và không sửa được.`)
    )
      return;
    add.mutate(
      {
        target: { doi_tuong_loai: target.doi_tuong_loai, doi_tuong_id: target.doi_tuong_id },
        action,
        after: action === "OVERRIDE" ? changed : {},
        reason: reason.trim(),
        expected_target_sha256: target.target_sha256,
      },
      { onSuccess: onDone },
    );
  }

  const stale = apiErrorCode(add.error) === "STALE_REVIEW";
  return (
    <form className="form review-form" onSubmit={submit}>
      <div className="segmented" role="radiogroup" aria-label="Quyết định">
        {ACTIONS.map((a) => (
          <label key={a.action} className="check">
            <input
              type="radio"
              value={a.action}
              name={`action-${target.doi_tuong_id}`}
              checked={action === a.action}
              onChange={() => setAction(a.action)}
            />
            {a.text}
          </label>
        ))}
      </div>
      {action === "OVERRIDE" &&
        kind?.fields.map((field) => (
          <label key={field.name} className="field">
            <span>{field.title}</span>
            {field.options ? (
              <select
                value={values[field.name]}
                onChange={(e) => setValues({ ...values, [field.name]: e.target.value })}
              >
                {field.options.map((option) => (
                  <option key={option} value={option}>
                    {field.labels ? label(field.labels, option).text : option}
                  </option>
                ))}
              </select>
            ) : (
              <textarea
                rows={3}
                value={values[field.name]}
                onChange={(e) => setValues({ ...values, [field.name]: e.target.value })}
              />
            )}
          </label>
        ))}
      <label className="field">
        <span>Lý do (bắt buộc, lưu vào nhật ký rà soát)</span>
        <textarea
          rows={2}
          required
          maxLength={4000}
          value={reason}
          onChange={(e) => setReason(e.target.value)}
        />
      </label>
      {stale ? (
        <Notice tone="warn">
          Mục này vừa được người khác rà soát; trạng thái mới đã được tải lại. Kiểm tra rồi gửi
          lại.
        </Notice>
      ) : (
        add.error && (
          <Notice tone="bad">{apiErrorMessage(add.error) ?? "Không lưu được quyết định."}</Notice>
        )
      )}
      <div className="actions">
        <button
          type="submit"
          className="button primary"
          disabled={add.isPending || !reason.trim() || overrideEmpty}
        >
          {add.isPending ? "Đang lưu…" : "Lưu quyết định"}
        </button>
        <button type="button" className="button" onClick={onDone}>
          Hủy
        </button>
      </div>
    </form>
  );
}
