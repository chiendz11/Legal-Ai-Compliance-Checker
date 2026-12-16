import { useContext, useEffect, useMemo, useRef, useState, type FormEvent, type ReactNode } from "react";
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
  useReviewRequest,
  useReviewState,
  useTriageCase,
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
import { profileValue, SALE_ELIGIBILITY_FACT } from "../../shared/profileValues";
import { AiSuggestionNote } from "../assessments/compliance/ComplianceSection";
import { INTAKE_DOC_LABEL } from "./PortalPanels";
import { type TabTarget, useReportNav } from "../reports/nav";
import {
  criterionText,
  type ReportIndex,
  RequirementNamesContext,
  requirementIdOf,
  requirementText,
  riskTitle,
  useReportIndex,
} from "../reports/reportIndex";
import { machineNotes, NoteList } from "../reports/ReadingNotes";
import { attentionOf } from "../reports/attention";
import { topicTitle } from "../reports/topics";
import {
  criterionDisplayStatus,
  requirementDisplayStatus,
  type ReportPresentation,
} from "../reports/assessmentStatus";
import { SCAN_INCOMPLETE, notRead, scanIncomplete, viDate } from "../reports/explain";
import { recommendedAction } from "../reports/recommendation";
import { IssueBody } from "../reports/SimpleReport";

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
function machineIndex(
  content: ReportContent,
  index: ReportIndex,
  presentation?: ReportPresentation | null,
) {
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
      title: index.citationById.get(f.vien_dan_id)?.raw_text ?? f.vien_dan_id,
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
      title: recommendedAction(k.loai_hanh_dong, text),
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

type BucketId = "attention" | "open" | "ok" | "other";
const BUCKETS: { id: BucketId; title: string; hint: string }[] = [
  { id: "attention", title: "Điểm cần xem lại", hint: "Nên xem trước: quy định không đạt hoặc có rủi ro." },
  { id: "open", title: "Chưa kết luận được", hint: "Máy thiếu thông tin để kết luận; đây không phải là vi phạm." },
  { id: "ok", title: "Đạt", hint: "Máy kết luận đạt hoặc văn bản viện dẫn hợp lệ." },
  { id: "other", title: "Không cần kết luận", hint: "Ngoài phạm vi rà soát hoặc không phát sinh điều kiện." },
];
const BUCKET_OF: Record<string, BucketId> = { INSUFFICIENT: "open", COMPLIANT: "ok", UNKNOWN: "open", VALID: "ok" };
// Same adverse statuses the server keeps out of bulk confirmation (modules/reviews/service.py).
const ADVERSE = new Set(["NON_COMPLIANT", "PARTIAL", "VIOLATED", "MISSING", "INVALID", "STALE"]);

/** Everything to review about one requirement (or one law the contract cites), kept together. */
type Subject = {
  key: string;
  title: string;
  topic: string | null;
  targets: TargetReviewState[];
  /** The machine's conclusion and the highest risk level, for the row itself. */
  status?: { kind: LabelKind; code: string };
  severity?: string;
};

// What a confirmation records when the lawyer agrees and adds nothing; it can be reworded.
const AGREED = "Đã đối chiếu điều khoản và căn cứ pháp lý; đồng ý với kết luận của máy.";
const LEVELS = ["CRITICAL", "HIGH", "MEDIUM", "LOW"];

/**
 * Puts the hundreds of findings of a run in the order a lawyer works: what is wrong first, then
 * the rest by conclusion. Grouping uses the machine's stored statuses only, so a card does not
 * jump while it is being reviewed; what may be confirmed or published is decided by the server.
 */
function useReviewGroups(
  content: ReportContent,
  targets: TargetReviewState[],
  machine: Map<string, Machine>,
) {
  const index = useReportIndex();
  const names = useContext(RequirementNamesContext);
  return useMemo(() => {
    const attention = attentionOf(content, index);
    const flagged = new Set([
      ...attention.points.map((p) => p.key),
      ...attention.looseRisks.map((r) => r.ket_qua_rui_ro_id),
      ...attention.citationRisks.map((r) => r.source.citation_finding_id ?? r.ket_qua_rui_ro_id),
    ]);
    const risks = new Map(
      [...content.risks.compliance, ...content.risks.citation, ...content.risks.verification].map(
        (r) => [r.ket_qua_rui_ro_id, r] as const,
      ),
    );
    const ownerOfRisk = (id: string): string => {
      const source = risks.get(id)?.source;
      const criterion = source?.ket_qua_tieu_chi_id
        ? index.criterionById.get(source.ket_qua_tieu_chi_id)
        : undefined;
      return criterion?.yeu_cau_ca_id ?? source?.citation_finding_id ?? id;
    };
    const ownerOf = (t: TargetReviewState): string => {
      const values = machine.get(keyOf(t))?.values;
      if (t.doi_tuong_loai === "ket_qua_rui_ro") return ownerOfRisk(t.doi_tuong_id);
      if (t.doi_tuong_loai === "khuyen_nghi_danh_gia")
        return ownerOfRisk(String(values?.ket_qua_rui_ro_id ?? t.doi_tuong_id));
      return typeof values?.yeu_cau_ca_id === "string" ? values.yeu_cau_ca_id : t.doi_tuong_id;
    };
    const statusOf = (t: TargetReviewState) => machine.get(keyOf(t))?.displayStatus ?? "";
    const severityOf = (t: TargetReviewState) =>
      t.doi_tuong_loai === "ket_qua_rui_ro"
        ? ["REVIEW_REQUIRED", "LOW", "MEDIUM", "HIGH", "CRITICAL"].indexOf(
            risks.get(t.doi_tuong_id)?.severity ?? "",
          )
        : -1;
    // Within a subject: the risk, the checks that failed, the conclusion, what to do, the rest.
    const rank = (t: TargetReviewState) => {
      if (severityOf(t) > 0) return 10 - severityOf(t);
      if (ADVERSE.has(statusOf(t))) return 20;
      if (t.doi_tuong_loai === "ket_qua_tuan_thu") return 30;
      if (t.doi_tuong_loai === "khuyen_nghi_danh_gia") return 40;
      return 50;
    };

    const subjects = new Map<string, Subject>();
    for (const target of targets) {
      const key = ownerOf(target);
      let subject = subjects.get(key);
      if (!subject) {
        const requirement = index.requirementById.get(key);
        const requirementId = requirementIdOf(index, key);
        const citation = index.findingById.get(key);
        const info = requirementId ? names.get(requirementId) : undefined;
        const group = info?.group;
        subject = {
          key,
          title:
            info?.title ??
            (requirement ? requirementText(requirement) : null) ??
            (citation ? index.citationById.get(citation.vien_dan_id)?.raw_text : null) ??
            machine.get(keyOf(target))?.title ??
            target.doi_tuong_id,
          topic: group ? topicTitle(group) : citation ? "Luật hợp đồng trích dẫn" : null,
          targets: [],
        };
        subjects.set(key, subject);
      }
      subject.targets.push(target);
    }

    const bucketOf = (subject: Subject): BucketId => {
      if (flagged.has(subject.key) || subject.targets.some((t) => ADVERSE.has(statusOf(t))))
        return "attention";
      const requirement = index.requirementById.get(subject.key);
      const status = requirement
        ? requirementDisplayStatus(requirement)
        : index.findingById.get(subject.key)?.status;
      return status ? (BUCKET_OF[status] ?? "other") : "open";
    };
    const worst = (s: Subject) => Math.max(...s.targets.map(severityOf));
    const groups: Record<BucketId, Subject[]> = { attention: [], open: [], ok: [], other: [] };
    for (const subject of subjects.values()) {
      subject.targets.sort((a, b) => rank(a) - rank(b));
      const requirement = index.requirementById.get(subject.key);
      const citation = index.findingById.get(subject.key);
      subject.status = requirement
        ? { kind: "requirement", code: requirementDisplayStatus(requirement) }
        : citation
          ? { kind: "citation", code: citation.status }
          : undefined;
      subject.severity = LEVELS.find((code) =>
        subject.targets.some(
          (t) => t.doi_tuong_loai === "ket_qua_rui_ro" && risks.get(t.doi_tuong_id)?.severity === code,
        ),
      );
      groups[bucketOf(subject)].push(subject);
    }
    groups.attention.sort((a, b) => worst(b) - worst(a));
    return groups;
  }, [content, targets, machine, index, names]);
}

/**
 * Reviewer workbench (C12): each machine finding gets a decision with a reason. Edits are an
 * effective layer on top of the AI output, and every review quotes the hash it saw so two
 * reviewers cannot silently overwrite each other. Publication needs a rebuilt version.
 */
export function ReviewWorkbench({ record }: { record: ReportRecord }) {
  const caId = record.report.ca_id;
  const state = useReviewState(caId, record.run_id);
  const index = useReportIndex();
  const machine = useMemo(
    () => machineIndex(record.report.report_json, index, record.presentation),
    [record, index],
  );
  const [filter, setFilter] = useState<Filter>("all");
  const groups = useReviewGroups(
    record.report.report_json,
    state.data?.targets ?? NO_TARGETS,
    machine,
  );
  if (!state.data) return <LoadState error={state.error} />;
  const { targets, blockers, review_revision: revision } = state.data;
  const blocking = new Set(blockers.map((b) => `${b.doi_tuong_loai}/${b.doi_tuong_id}`));
  const visible = (t: TargetReviewState) =>
    filter === "open"
      ? t.latest_decision == null
      : filter === "blocking"
        ? blocking.has(keyOf(t))
        : true;
  const reviewed = targets.filter((t) => t.latest_decision != null).length;
  const locked = record.report.report_status === "PUBLISHED";
  // A lawyer counts issues, not the items each one is stored as.
  const issues = Object.values(groups).flat();
  const issuesDone = issues.filter((s) => s.targets.every((t) => t.latest_decision != null)).length;
  const issuesBlocked = issues.filter((s) => s.targets.some((t) => blocking.has(keyOf(t)))).length;

  return (
    <Section
      title="Rà soát và phát hành"
      description="Mỗi dòng là một vấn đề: xem điều khoản và căn cứ, xác nhận hoặc sửa kết luận của máy, rồi phát hành. Mọi quyết định được lưu lại; kết quả gốc của máy vẫn giữ nguyên."
    >
      <TriagePanel record={record} locked={locked} />
      <PublishPanel
        record={record}
        revision={revision}
        blockers={blockers.length}
        reviewed={reviewed}
        total={targets.length}
        issues={{ total: issues.length, done: issuesDone, blocked: issuesBlocked }}
      />
      {!locked && reviewed < targets.length && (
        <BulkConfirm caId={caId} runId={record.run_id} />
      )}
      <div className="filter-row" role="group" aria-label="Lọc mục rà soát">
        {(
          [
            ["all", `Tất cả (${issues.length})`],
            ["open", `Chưa rà soát (${issues.length - issuesDone})`],
            ["blocking", `Chặn phát hành (${issuesBlocked})`],
          ] as const
        )
          // Until something is reviewed every open item blocks: one button is enough.
          .filter(([id]) => id !== "blocking" || blockers.length !== targets.length - reviewed)
          .map(([id, text]) => (
          <button
            key={id}
            type="button"
            className="button"
            aria-pressed={filter === id}
            onClick={() => setFilter(id)}
          >
            {text}
          </button>
        ))}
      </div>
      {!targets.some(visible) && <Empty>Không có mục nào trong bộ lọc này.</Empty>}
      {BUCKETS.map((bucket) => {
        const subjects = groups[bucket.id]
          .map((s) => ({ ...s, shown: s.targets.filter(visible) }))
          .filter((s) => s.shown.length > 0);
        if (!subjects.length) return null;
        const cards = subjects.map((subject, i) => (
          <SubjectRow
            key={subject.key}
            subject={subject}
            count={subject.shown.length}
            startOpen={bucket.id === "attention" && i < 3}
          >
            {() => (
              <>
                <SubjectBrief subject={subject} />
                {!locked && (
                  <SubjectDecision caId={caId} runId={record.run_id} subject={subject} />
                )}
                <Disclosure summary={`Sửa, bác bỏ hoặc ghi chú từng mục (${subject.shown.length})`}>
                  <div className="stack">
                    {subject.shown.map((target) => (
                      <TargetCard
                        key={keyOf(target)}
                        caId={caId}
                        runId={record.run_id}
                        target={target}
                        machine={machine.get(keyOf(target))}
                        blocking={blocking.has(keyOf(target))}
                        locked={locked}
                      />
                    ))}
                  </div>
                </Disclosure>
              </>
            )}
          </SubjectRow>
        ));
        return (
          <details
            key={bucket.id}
            className={`review-group${bucket.id === "attention" ? " hot" : ""}`}
            open={bucket.id === "attention" || undefined}
          >
            <summary>
              <span className="review-group-title">
                {bucket.title} ({subjects.length})
              </span>
              <span className="muted small">{bucket.hint}</span>
              <span className="review-progress small">
                Đã rà soát{" "}
                {subjects.filter((s) => s.targets.every((t) => t.latest_decision != null)).length}/
                {subjects.length}
              </span>
            </summary>
            <div className="stack">{cards}</div>
          </details>
        );
      })}
    </Section>
  );
}

const NO_TARGETS: TargetReviewState[] = [];

const boolSelect = (value: boolean | null | undefined): "" | "true" | "false" =>
  value === true ? "true" : value === false ? "false" : "";

const parseBoolSelect = (value: string): boolean | null =>
  value === "true" ? true : value === "false" ? false : null;

/**
 * Lawyer triage panel (B2B): confirm client-declared context and verify Article 83(5)
 * regime transitions once, then re-evaluate quickly from cached document chunks.
 */
function TriagePanel({ record, locked }: { record: ReportRecord; locked: boolean }) {
  const can = useCan();
  const navigate = useNavigate();
  const content = record.report.report_json;
  const kase = content.case;
  const caId = kase.ca_id;
  const { data: request } = useReviewRequest(caId, true);
  const triage = useTriageCase(caId);

  const ctx = kase.assessment_context;
  const intake = request?.client_intake;
  const pv = content.contract_profile.profile;
  const pvMap = pv as Record<string, unknown>;
  const existingK83 = ctx.verified_transitions?.[SALE_ELIGIBILITY_FACT];

  const [purpose, setPurpose] = useState<string>(
    ctx.declared_facts?.muc_dich_giao_dich ?? intake?.muc_dich_giao_dich ?? "",
  );
  const [sellerCdt, setSellerCdt] = useState<string>(
    boolSelect(ctx.declared_facts?.ben_ban_la_chu_dau_tu ?? intake?.ben_ban_la_chu_dau_tu),
  );
  const [newHouse, setNewHouse] = useState<string>(
    boolSelect(ctx.declared_facts?.la_nha_xay_moi ?? intake?.la_nha_xay_moi),
  );
  const [assetStatus, setAssetStatus] = useState<string>(
    ctx.declared_facts?.tinh_trang_tai_san ?? intake?.tinh_trang_tai_san ?? "",
  );
  const [socialHousing, setSocialHousing] = useState<string>(
    boolSelect(ctx.declared_facts?.la_nha_o_xa_hoi ?? intake?.la_nha_o_xa_hoi),
  );
  const [reviewMode, setReviewMode] = useState<"DRAFT_REVIEW" | "FULL_ASSESSMENT">(
    ctx.review_mode ?? "DRAFT_REVIEW",
  );
  const [k83Choice, setK83Choice] = useState<"" | "true" | "false">(boolSelect(existingK83?.value));
  const [basisNote, setBasisNote] = useState<string>(existingK83?.basis_note ?? "");
  const [savedNotice, setSavedNotice] = useState<string | null>(null);
  const hydrated = useRef(false);

  useEffect(() => {
    if (!intake || hydrated.current) return;
    hydrated.current = true;
    const declared = ctx.declared_facts;
    if (!declared?.muc_dich_giao_dich && intake.muc_dich_giao_dich)
      setPurpose((cur) => cur || intake.muc_dich_giao_dich || "");
    if (declared?.ben_ban_la_chu_dau_tu == null && intake.ben_ban_la_chu_dau_tu != null)
      setSellerCdt((cur) => cur || boolSelect(intake.ben_ban_la_chu_dau_tu));
    if (declared?.la_nha_xay_moi == null && intake.la_nha_xay_moi != null)
      setNewHouse((cur) => cur || boolSelect(intake.la_nha_xay_moi));
    if (!declared?.tinh_trang_tai_san && intake.tinh_trang_tai_san)
      setAssetStatus((cur) => cur || intake.tinh_trang_tai_san || "");
    if (declared?.la_nha_o_xa_hoi == null && intake.la_nha_o_xa_hoi != null)
      setSocialHousing((cur) => cur || boolSelect(intake.la_nha_o_xa_hoi));
  }, [intake, ctx.declared_facts]);

  const k83Pending = useMemo(
    () =>
      content.applicable_legal_scope.filter((r) => {
        if (r.applicability_status !== "UNKNOWN") return false;
        const reason = (r.reason ?? {}) as Record<string, unknown>;
        return `${reason.version ?? ""} ${reason.summary ?? ""}`.includes(
          "future_sale_eligible_before_20240801",
        );
      }).length,
    [content.applicable_legal_scope],
  );

  const clientChips: string[] = [];
  if (intake) {
    if (intake.da_ky_hop_dong != null)
      clientChips.push(intake.da_ky_hop_dong ? "Khách báo: Đã ký kết" : "Khách báo: Dự thảo sắp ký");
    if (intake.da_dat_coc_hoac_dong_tien != null)
      clientChips.push(
        intake.da_dat_coc_hoac_dong_tien ? "Khách báo: Đã đặt cọc/đóng tiền" : "Khách báo: Chưa đóng tiền",
      );
    for (const docId of intake.giay_to_kem_theo ?? [])
      clientChips.push(INTAKE_DOC_LABEL[docId] ?? docId);
    if (intake.muc_dich_giao_dich)
      clientChips.push(`Mục đích (khách khai): ${profileValue("muc_dich_giao_dich", intake.muc_dich_giao_dich, pvMap)}`);
    if (intake.ben_ban_la_chu_dau_tu != null)
      clientChips.push(
        intake.ben_ban_la_chu_dau_tu ? "Khách khai: Mua từ CĐT" : "Khách khai: Mua chuyển nhượng",
      );
    if (intake.tinh_trang_tai_san)
      clientChips.push(`Tình trạng (khách khai): ${profileValue("tinh_trang_tai_san", intake.tinh_trang_tai_san, pvMap)}`);
  }

  const basisRequired = k83Choice !== "" && basisNote.trim().length < 3;
  const editable = !locked && can("reviewer");

  const save = (rerun: boolean) => {
    setSavedNotice(null);
    triage.mutate(
      {
        declared_facts: {
          muc_dich_giao_dich:
            purpose === "TIEU_DUNG_KHONG_THUONG_MAI" || purpose === "KINH_DOANH" ? purpose : null,
          ben_ban_la_chu_dau_tu: parseBoolSelect(sellerCdt),
          la_nha_xay_moi: parseBoolSelect(newHouse),
          tinh_trang_tai_san:
            assetStatus === "CO_SAN" || assetStatus === "HINH_THANH_TRONG_TUONG_LAI"
              ? assetStatus
              : null,
          la_nha_o_xa_hoi: parseBoolSelect(socialHousing),
        },
        review_mode: reviewMode,
        future_sale_eligible_before_20240801: {
          value: parseBoolSelect(k83Choice),
          basis_note: basisNote.trim() || null,
        },
        rerun,
      },
      {
        onSuccess: (res) => {
          if (res.run) {
            navigate(`/cases/${encodeURIComponent(caId)}/runs/${encodeURIComponent(res.run.context.run_id)}`);
          } else {
            setSavedNotice("Đã lưu bối cảnh hồ sơ.");
          }
        },
      },
    );
  };

  return (
    <details className="card-flat triage-card" open={k83Pending > 0 || clientChips.length > 0 || undefined}>
      <summary className="triage-head">
        <div>
          <strong>Chốt bối cảnh giao dịch &amp; Chuyển tiếp Điều 83(5)</strong>
          <span className="small muted block">
            Xác nhận lời khai của khách và chốt điều kiện chuyển tiếp trước khi rà soát để gạt các
            mục chưa áp dụng.
          </span>
        </div>
        {k83Pending > 0 ? (
          <span className="badge tone-warn">{k83Pending} quy định chờ chốt Điều 83(5)</span>
        ) : existingK83 ? (
          <span className="badge tone-good">Đã chốt Điều 83(5)</span>
        ) : (
          <span className="badge tone-neutral">Bối cảnh</span>
        )}
      </summary>

      <div className="triage-body">
        {clientChips.length > 0 && (
          <div className="triage-intake">
            <span className="small muted">Thông tin khách hàng tự khai khi gửi yêu cầu:</span>
            <div className="intake-chips">
              {clientChips.map((chip) => (
                <span key={chip} className="badge tone-neutral">
                  {chip}
                </span>
              ))}
            </div>
          </div>
        )}

        <div className="triage-grid">
          <label className="field">
            <span>
              Mục đích giao dịch{" "}
              {pv.muc_dich_giao_dich && (
                <small className="muted">
                  (HĐ đã ghi: {profileValue("muc_dich_giao_dich", pv.muc_dich_giao_dich, pvMap)})
                </small>
              )}
            </span>
            <select value={purpose} disabled={!editable || triage.isPending} onChange={(e) => setPurpose(e.target.value)}>
              <option value="">Chưa chốt</option>
              <option value="TIEU_DUNG_KHONG_THUONG_MAI">Mua để ở (tiêu dùng)</option>
              <option value="KINH_DOANH">Mua để kinh doanh</option>
            </select>
          </label>

          <label className="field">
            <span>
              Bên bán là Chủ đầu tư{" "}
              {pv.ben_ban_la_chu_dau_tu != null && (
                <small className="muted">
                  (HĐ đã ghi: {pv.ben_ban_la_chu_dau_tu ? "Có" : "Không"})
                </small>
              )}
            </span>
            <select value={sellerCdt} disabled={!editable || triage.isPending} onChange={(e) => setSellerCdt(e.target.value)}>
              <option value="">Chưa chốt</option>
              <option value="true">Có — là Chủ đầu tư</option>
              <option value="false">Không — bên bán lại</option>
            </select>
          </label>

          <label className="field">
            <span>
              Nhà xây mới{" "}
              {pv.la_nha_xay_moi != null && (
                <small className="muted">(HĐ đã ghi: {pv.la_nha_xay_moi ? "Có" : "Không"})</small>
              )}
            </span>
            <select value={newHouse} disabled={!editable || triage.isPending} onChange={(e) => setNewHouse(e.target.value)}>
              <option value="">Chưa chốt</option>
              <option value="true">Có — nhà xây mới</option>
              <option value="false">Không</option>
            </select>
          </label>

          <label className="field">
            <span>
              Tình trạng căn hộ{" "}
              {pv.tinh_trang_tai_san && (
                <small className="muted">
                  (HĐ đã ghi: {profileValue("tinh_trang_tai_san", pv.tinh_trang_tai_san, pvMap)})
                </small>
              )}
            </span>
            <select value={assetStatus} disabled={!editable || triage.isPending} onChange={(e) => setAssetStatus(e.target.value)}>
              <option value="">Chưa chốt</option>
              <option value="HINH_THANH_TRONG_TUONG_LAI">Hình thành trong tương lai</option>
              <option value="CO_SAN">Nhà có sẵn</option>
            </select>
          </label>

          <label className="field">
            <span>
              Nhà ở xã hội{" "}
              {pv.la_nha_o_xa_hoi != null && (
                <small className="muted">(HĐ đã ghi: {pv.la_nha_o_xa_hoi ? "Có" : "Không"})</small>
              )}
            </span>
            <select value={socialHousing} disabled={!editable || triage.isPending} onChange={(e) => setSocialHousing(e.target.value)}>
              <option value="">Chưa chốt</option>
              <option value="false">Không (nhà ở thương mại)</option>
              <option value="true">Có (nhà ở xã hội)</option>
            </select>
          </label>

          <label className="field">
            <span>Phạm vi đánh giá</span>
            <select
              value={reviewMode}
              disabled={!editable || triage.isPending}
              onChange={(e) => setReviewMode(e.target.value as typeof reviewMode)}
            >
              <option value="DRAFT_REVIEW">Rà soát dự thảo trước khi ký</option>
              <option value="FULL_ASSESSMENT">Đánh giá cả việc ký kết và thực hiện</option>
            </select>
          </label>
        </div>

        <fieldset className="triage-k83">
          <legend>Chốt chuyển tiếp Điều 83 khoản 5 Luật KDBĐS 2023 (dành riêng cho Luật sư)</legend>
          {existingK83 && (
            <p className="small muted">
              Đã xác minh bởi <b>{existingK83.verified_by}</b> ngày{" "}
              {viDate(existingK83.verified_at.slice(0, 10))}: “{existingK83.basis_note}”
            </p>
          )}
          <div className="scope-list">
            <label className="check">
              <input
                type="radio"
                name={`k83-${caId}`}
                checked={k83Choice === ""}
                disabled={!editable || triage.isPending}
                onChange={() => setK83Choice("")}
              />
              <span>Chưa chốt (giữ trạng thái chờ hồ sơ dự án)</span>
            </label>
            <label className="check">
              <input
                type="radio"
                name={`k83-${caId}`}
                checked={k83Choice === "false"}
                disabled={!editable || triage.isPending}
                onChange={() => setK83Choice("false")}
              />
              <span>Chưa đủ điều kiện bán trước 01/08/2024 → áp dụng Luật KDBĐS 2023</span>
            </label>
            <label className="check">
              <input
                type="radio"
                name={`k83-${caId}`}
                checked={k83Choice === "true"}
                disabled={!editable || triage.isPending}
                onChange={() => setK83Choice("true")}
              />
              <span>Đã đủ điều kiện bán trước 01/08/2024 → chế độ chuyển tiếp (rà theo thủ tục cũ)</span>
            </label>
          </div>
          {k83Choice !== "" && (
            <label className="field">
              <span>Căn cứ xác minh của luật sư (bắt buộc)</span>
              <input
                type="text"
                maxLength={1000}
                value={basisNote}
                disabled={!editable || triage.isPending}
                placeholder="Ví dụ: Đã kiểm tra Thông báo số 123/SXD ngày 15/06/2024 của Sở Xây dựng."
                onChange={(e) => setBasisNote(e.target.value)}
              />
            </label>
          )}
        </fieldset>

        {triage.error && (
          <Notice tone="bad">{apiErrorMessage(triage.error) ?? "Không lưu được bối cảnh. Thử lại."}</Notice>
        )}
        {savedNotice && <Notice tone="info">{savedNotice}</Notice>}

        {editable && (
          <div className="actions">
            <button
              type="button"
              className="button primary"
              disabled={triage.isPending || basisRequired}
              onClick={() => save(true)}
            >
              {triage.isPending ? "Đang cập nhật…" : "Lưu bối cảnh & Chạy lại phân tích"}
            </button>
            <button
              type="button"
              className="button"
              disabled={triage.isPending || basisRequired}
              onClick={() => save(false)}
            >
              Chỉ lưu bối cảnh
            </button>
          </div>
        )}
      </div>
    </details>
  );
}

/** One requirement with its findings; the cards are built only once it is opened. */
function SubjectRow({
  subject,
  count,
  startOpen,
  children,
}: {
  subject: Subject;
  count: number;
  startOpen: boolean;
  children: () => ReactNode;
}) {
  const [open, setOpen] = useState(startOpen);
  const done = subject.targets.filter((t) => t.latest_decision != null).length;
  return (
    <details
      className="review-subject"
      open={open}
      onToggle={(e) => {
        // <details> inside the cards fire their own toggle; only this one counts.
        if (e.target === e.currentTarget) setOpen(e.currentTarget.open);
      }}
    >
      <summary>
        <span className="review-subject-title">
          {(subject.topic || subject.severity) && (
            <span className="muted small">
              {[
                subject.topic,
                subject.severity &&
                  `Ưu tiên ${label("severity", subject.severity).text.toLowerCase()}`,
              ]
                .filter(Boolean)
                .join(" · ")}
            </span>
          )}
          {subject.title}
        </span>
        {subject.status && <StatusBadge kind={subject.status.kind} code={subject.status.code} />}
        <span className={`badge tone-${done === subject.targets.length ? "good" : "neutral"}`}>
          {done === subject.targets.length
            ? "Đã rà soát"
            : done
              ? `Đã rà soát ${done}/${subject.targets.length}`
              : `Chưa rà soát (${count})`}
        </span>
      </summary>
      {open && <div className="stack">{children()}</div>}
    </details>
  );
}

/**
 * What a lawyer needs to decide on one requirement, in one place: what the rule asks, what the
 * contract says (with the passage one click away), the law and the suggested fix. The same block
 * the client reads, so both look at the same words.
 */
function SubjectBrief({ subject }: { subject: Subject }) {
  const index = useReportIndex();
  const criteria = (index.criteriaByRequirement.get(subject.key) ?? []).filter((c) => !c.excluded);
  const failed = criteria.filter((c) => c.finding === "VIOLATED" || c.finding === "MISSING");
  const shown = (failed.length ? failed : criteria).slice(0, 4);
  if (!shown.length) return null;
  return (
    <div className="review-brief">
      <IssueBody criteria={shown} title={subject.title} />
    </div>
  );
}

/**
 * One decision for the whole issue: agreeing with the machine confirms each of its items (the
 * risk, the checks, the conclusion, the advice). Every item still gets its own review event
 * quoting the hash it confirmed, through the same request as a single review.
 */
function SubjectDecision({
  caId,
  runId,
  subject,
}: {
  caId: string;
  runId: string;
  subject: Subject;
}) {
  const can = useCan();
  const add = useAddReview(caId, runId);
  const [reason, setReason] = useState(AGREED);
  const [saving, setSaving] = useState(false);
  const open = subject.targets.filter((t) => t.latest_decision == null);
  if (!can("reviewer") || open.length === 0) return null;
  async function confirmAll() {
    setSaving(true);
    try {
      for (const target of open)
        await add.mutateAsync({
          target: { doi_tuong_loai: target.doi_tuong_loai, doi_tuong_id: target.doi_tuong_id },
          action: "CONFIRM",
          after: {},
          reason: reason.trim(),
          expected_target_sha256: target.target_sha256,
        });
    } catch {
      // shown below from the mutation; items already confirmed stay confirmed
    } finally {
      setSaving(false);
    }
  }
  return (
    <div className="subject-decision">
      <label className="field">
        <span>Lý do (lưu vào nhật ký rà soát)</span>
        <input
          type="text"
          maxLength={4000}
          value={reason}
          disabled={saving}
          onChange={(e) => setReason(e.target.value)}
        />
      </label>
      <button
        type="button"
        className="button primary"
        disabled={saving || !reason.trim()}
        onClick={confirmAll}
      >
        {saving ? "Đang lưu…" : `Đồng ý với kết luận của máy (${open.length} mục)`}
      </button>
      {add.error && (
        <Notice tone={apiErrorCode(add.error) === "STALE_REVIEW" ? "warn" : "bad"}>
          {apiErrorCode(add.error) === "STALE_REVIEW"
            ? "Có mục vừa được người khác rà soát; trạng thái mới đã được tải lại. Kiểm tra rồi bấm lại."
            : (apiErrorMessage(add.error) ?? "Không lưu được quyết định.")}
        </Notice>
      )}
    </div>
  );
}

function PublishPanel({
  record,
  revision,
  blockers,
  reviewed,
  total,
  issues,
}: {
  record: ReportRecord;
  revision: string;
  blockers: number;
  reviewed: number;
  total: number;
  issues: { total: number; done: number; blocked: number };
}) {
  const navigate = useNavigate();
  const can = useCan();
  const rebuild = useRebuildReport(record.report.ca_id, record.run_id);
  const publish = usePublishReport();
  const published = record.report.report_status === "PUBLISHED";
  const current = record.review_revision === revision;
  // A run that produced no conclusion has nothing a client could rely on.
  const empty = record.report.report_json.compliance.requirement_results.length === 0;
  const unread = !empty && notRead(record.report.report_json);
  const ready = current && revision !== "none" && blockers === 0 && !published && !empty;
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
          Sau khi phát hành, phiên bản này <b>không sửa hay rút lại được nữa</b>. Nếu hợp đồng do khách gửi,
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
        Đã rà soát <strong>{issues.done}</strong>/{issues.total} vấn đề{" "}
        <span className="muted small">
          ({reviewed}/{total} mục chi tiết)
        </span>
      </p>
      {unread && !published && (
        <Notice tone="warn">
          AI chưa đọc điều khoản của hợp đồng này. Nên phân tích lại trước khi phát hành; nếu
          không, khách nhận một báo cáo không có kết luận.
        </Notice>
      )}
      {!unread && !empty && !published && scanIncomplete(record.report.report_json) && (
        <Notice tone="warn">{SCAN_INCOMPLETE}</Notice>
      )}
      {published ? (
        <Notice tone="info">Phiên bản này đã phát hành và không thay đổi được nữa.</Notice>
      ) : empty ? (
        <Notice tone="warn">
          Lần phân tích này chưa có kết luận nào nên chưa phát hành được. Hãy phân tích lại hợp đồng.
        </Notice>
      ) : !current ? (
        <Notice tone="warn">
          Có rà soát mới hơn phiên bản báo cáo đang xem. Tạo phiên bản mới để đưa các rà soát
          vào báo cáo trước khi phát hành.
        </Notice>
      ) : blockers > 0 ? (
        <Notice tone="warn">
          Còn {issues.blocked} vấn đề ({blockers} mục) phải Xác nhận hoặc Chỉnh sửa trước khi phát
          hành. Ghi chú, Yêu cầu bổ sung và Bác bỏ chưa tính là duyệt.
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
    hint: "An toàn nhất: điểm kiểm tra đáp ứng, quy định đạt, trích dẫn còn hiệu lực.",
  },
  {
    id: "TRANSITION_UNKNOWN",
    text: "Các mục chưa kết luận được",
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
function BulkConfirm({ caId, runId }: { caId: string; runId: string }) {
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
      <span className="small muted">
        Các vấn đề không có dấu hiệu vi phạm có thể duyệt một lần theo nhóm.
      </span>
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
  const recommendation = target.doi_tuong_loai === "khuyen_nghi_danh_gia";
  const raw = explained ? String(machine?.values.giai_thich) : "";
  return (
    <article className={`card-flat review-target${blocking && target.latest_decision ? " blocking" : ""}`}>
      <div className="criterion-head">
        <span className="badge tone-neutral">{kind?.title ?? target.doi_tuong_loai}</span>
        <strong className="card-title">{machine?.title ?? target.doi_tuong_id}</strong>
        {target.latest_decision && (
          <StatusBadge kind="reviewAction" code={target.latest_decision} />
        )}
        {/* Every unreviewed item blocks; only say it where a decision was made and still does. */}
        {blocking && target.latest_decision && (
          <span className="badge tone-bad">Vẫn chặn phát hành</span>
        )}
      </div>
      <dl className="fields compact">
        {kind?.fields.map((field) => {
          // The title already says what to do; the template's full text is one click away below.
          if (recommendation && field.name === "noi_dung" && overrides.noi_dung === undefined)
            return null;
          const before = machine?.values[field.name];
          const isStatus = field.name === "status" || field.name === "finding";
          const shown =
            (isStatus ? machine?.displayStatus : machine?.displayValues?.[field.name]) ?? before;
          const after = overrides[field.name];
          return (
            <div key={field.name} className={field.options ? undefined : "wide"}>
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
                    {/* The lawyer's own words are shown exactly as written. */}
                    <ins>{field.labels ? <FieldValue field={field} value={after} /> : String(after)}</ins>{" "}
                    <span className="muted small">(luật sư chỉnh)</span>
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
      {recommendation && overrides.noi_dung === undefined && (
        <Disclosure summary="Nội dung đầy đủ của khuyến nghị">
          <p className="small">
            {String(machine?.displayValues?.noi_dung ?? machine?.values.noi_dung ?? "")}
          </p>
          {machine?.displayValues?.noi_dung !== machine?.values.noi_dung && (
            <details className="small muted">
              <summary>Nội dung gốc máy đã lưu</summary>
              {String(machine?.values.noi_dung ?? "")}
            </details>
          )}
        </Disclosure>
      )}
      {raw && raw !== machineNotes(raw)[0] && (
        <Disclosure summary="Chi tiết kỹ thuật">
          <NoteList notes={machineNotes(raw).slice(1)} />
          <p className="small muted">{raw}</p>
          <p className="small muted">
            Mã mục: <code>{target.doi_tuong_id}</code>
          </p>
        </Disclosure>
      )}
      <div className="review-foot small muted" title={target.doi_tuong_id}>
        {!locked && can("reviewer") && !editing && (
          <button type="button" className="button" onClick={() => setEditing(true)}>
            Rà soát mục này
          </button>
        )}
        {machine && kind && (
          <button type="button" className="link" onClick={() => go(kind.tab, machine.focus)}>
            Xem trong báo cáo
          </button>
        )}
        {target.review_count > 0 && <span>{target.review_count} lần rà soát</span>}
      </div>
      {!locked && can("reviewer") && editing && (
        <ReviewForm
          caId={caId}
          runId={runId}
          target={target}
          kind={kind}
          current={{ ...machine?.values, ...overrides }}
          onDone={() => setEditing(false)}
        />
      )}
    </article>
  );
}

function FieldValue({ field, value }: { field: Field; value: unknown }) {
  if (value == null || value === "") return <span className="muted">—</span>;
  if (field.labels) return <>{label(field.labels, String(value)).text}</>;
  // Machine explanations are engine traces; show the plain reason (raw text is below).
  if (field.name === "giai_thich") return <>{machineNotes(String(value))[0] ?? "—"}</>;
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
  // Agreeing needs no essay; any other decision is explained in the lawyer's own words.
  const [reason, setReason] = useState(AGREED);
  const choose = (next: ReviewAction) => {
    setAction(next);
    if (next === "CONFIRM" ? !reason.trim() : reason === AGREED)
      setReason(next === "CONFIRM" ? AGREED : "");
  };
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
              onChange={() => choose(a.action)}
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
