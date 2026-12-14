import { type ReactNode, useContext } from "react";
import { Link } from "react-router-dom";

import type {
  CriterionResult,
  FinalReport,
  ReportContent,
  RiskResult,
} from "../../shared/api/client";
import { StatusBadge } from "../../shared/components/ui";
import { fieldLabel } from "../../shared/fieldLabels";
import { label } from "../../shared/labels";
import { profileValue, roleLabel } from "../../shared/profileValues";
import { displayText } from "../../shared/text";
import { useWorkspaceMode } from "../../shared/auth";
import { useOpenEvidence } from "../assessments/evidence/EvidenceViewer";
import { requirementDisplayStatus, useReportPresentation } from "./assessmentStatus";
import { type AttentionPoint, useConclusion } from "./attention";
import { useInsufficientCauses } from "./causes";
import { aiUsage, type Cause } from "./explain";
import { LegalBasis, LegalBasisContext } from "./legalBasis";
import { consequence, plain, readingNotes } from "./plainText";
import { recommendedAction } from "./recommendation";
import {
  criterionText,
  requirementIdOf,
  requirementText,
  riskTitle,
  useReportIndex,
  useRequirementName,
} from "./reportIndex";

// Who can resolve a requirement the system could not conclude: the contract's author (the
// contract lacks a fact or a clause), a legal reviewer, or nobody yet (a system limit).
const FROM_CONTRACT = new Set<Cause>(["PARTY", "MISSING_FACT", "DATE", "NO_EVIDENCE"]);
const FROM_REVIEWER = new Set<Cause>(["NEEDS_REVIEWER", "AI_PENDING"]);
// Missing contract facts as the question the contract leaves open (field names read as labels).
const OPEN_QUESTIONS: Record<string, string> = {
  la_nha_o_xa_hoi: "căn hộ có phải nhà ở xã hội không",
  la_nha_xay_moi: "căn hộ có phải nhà xây mới không",
  la_giao_dich_dien_tu: "hợp đồng có được giao kết bằng phương thức điện tử không",
  la_hop_dong_theo_mau: "có dùng hợp đồng theo mẫu không",
  co_thoa_thuan_trong_tai: "có thỏa thuận trọng tài không",
  co_thoa_thuan_dat_coc: "có thỏa thuận đặt cọc không",
  ben_ban_co_von_nuoc_ngoai: "bên bán có vốn nước ngoài không",
  tinh_trang_tai_san: "nhà có sẵn hay hình thành trong tương lai",
};
const CITATION_ORDER = ["INVALID", "STALE", "UNKNOWN"];
const CITATION_WORDS: Record<string, string> = {
  VALID: "hợp lệ",
  STALE: "đã hết hiệu lực hoặc bị thay thế",
  INVALID: "không hợp lệ",
  UNKNOWN: "chưa xác minh được",
};

/**
 * The report for general users: one conclusion, the points to look at (what the rule asks, what
 * the contract says, what to do) and nothing else. It reads the same stored statuses as the
 * advanced view and never recomputes one; it only shows fewer of them. Order: conclusion, where
 * the file stands (`status`), what to fix, then everything that is only there to look up.
 */
export function SimpleReport({ report, status }: { report: FinalReport; status?: ReactNode }) {
  const content = report.report_json;
  const index = useReportIndex();
  const client = useWorkspaceMode() === "client";
  const results = content.compliance.requirement_results;
  const { attention, ok, insufficient, outside, head, topicOf } = useConclusion(content);
  const causes = useInsufficientCauses(content);
  const nameOf = useRequirementName();
  // The two branches stay apart (BRD 8.8, AC-11): compliance issues come from the applicable
  // law, citation issues from the legal documents the contract itself names.
  const { points, looseRisks } = attention;
  const complianceCount = points.length + looseRisks.length;
  const findings = content.citation_validation.findings;
  const citationCount = (code: string) => findings.filter((f) => f.status === code).length;
  const citationProblems = findings
    .filter((f) => f.status !== "VALID")
    .sort((a, b) => CITATION_ORDER.indexOf(a.status) - CITATION_ORDER.indexOf(b.status));
  // Why the rest has no conclusion, by who can do something about it.
  const sum = (keep: (cause: Cause) => boolean) =>
    causes.filter(([cause]) => keep(cause)).reduce((n, [, entry]) => n + entry.count, 0);
  const fromContract = sum((c) => FROM_CONTRACT.has(c));
  const fromReviewer = sum((c) => FROM_REVIEWER.has(c));
  const fromSystem = insufficient - fromContract - fromReviewer;
  const missing = new Map<string, number>();
  for (const [cause, entry] of causes)
    if (FROM_CONTRACT.has(cause))
      for (const [field, n] of entry.fields) missing.set(field, (missing.get(field) ?? 0) + n);
  const missingFields = [...missing]
    .sort((a, b) => b[1] - a[1])
    .slice(0, 5)
    .map(([field]) => OPEN_QUESTIONS[field] ?? fieldLabel(field).toLowerCase());

  const titleOf = (issue: AttentionPoint) =>
    nameOf(requirementIdOf(index, issue.key)) ??
    (issue.requirement ? requirementText(issue.requirement) : null) ??
    (issue.criteria[0] ? criterionText(issue.criteria[0]) : "Quy định chưa có tên");
  // Open only when there is something to act on: a law that is wrong or no longer in force.
  const citationToFix =
    attention.citationRisks.length > 0 || citationCount("INVALID") + citationCount("STALE") > 0;
  const passed = results.filter((r) => requirementDisplayStatus(r) === "COMPLIANT");
  const { total, called } = aiUsage(content.compliance.criterion_results);

  const notes = [
    report.report_status === "PUBLISHED"
      ? "Báo cáo này đã được luật sư duyệt và phát hành."
      : "Đây là kết quả do máy phân tích, chưa được luật sư duyệt. Chỉ nên dùng để tham khảo.",
    "Hệ thống là công cụ hỗ trợ rà soát, không thay thế ý kiến của luật sư hoặc quyết định của cơ quan có thẩm quyền.",
    ...(total > 0 && called === 0
      ? ["Lần phân tích này chưa dùng AI để đọc nội dung điều khoản, nên phần lớn nội dung chưa kết luận được."]
      : []),
    ...(outside > 0
      ? ["Hệ thống chỉ kiểm tra nội dung các điều khoản. Việc thực hiện hợp đồng (ký kết, thu tiền, bàn giao) chưa được kiểm tra."]
      : []),
  ];

  return (
    <div className="simple-report">
      <section className={`verdict summary tone-${head.tone}`} aria-label="Kết luận">
        <div>
          <p className="verdict-kicker">Kết luận</p>
          <h2>{head.title}</h2>
          <p>{head.text}</p>
        </div>
        {results.length > 0 && (
          <ul className="simple-counts" aria-label="Tóm tắt kết quả">
            <li className={attention.total ? "tone-bad" : undefined}>
              <strong>{attention.total}</strong>
              <span>cần xem lại</span>
            </li>
            <li>
              <strong>{ok}</strong>
              <span>đạt</span>
            </li>
            <li>
              <strong>{insufficient}</strong>
              <span>chưa kết luận được</span>
            </li>
          </ul>
        )}
      </section>

      {status}

      {complianceCount > 0 && (
        <section aria-label="Nội dung chưa đáp ứng quy định pháp luật">
          <h3 className="simple-head">Nội dung chưa đáp ứng quy định pháp luật</h3>
          <ol className="issue-list">
            {points.map((issue, i) => (
              <li key={issue.key} className="issue">
                <IssueHead
                  number={i + 1}
                  topic={topicOf(issue.key)}
                  title={titleOf(issue)}
                  bad={
                    issue.requirement?.status === "NON_COMPLIANT" ||
                    issue.criteria.some((c) => c.finding === "VIOLATED")
                  }
                />
                {issue.criteria.length === 0 && (
                  <p className="muted">
                    Hệ thống ghi nhận quy định này chưa được đáp ứng đầy đủ nhưng chưa xác định được
                    đoạn hợp đồng cụ thể; cần luật sư xem lại.
                  </p>
                )}
                {issue.criteria.map((c) => (
                  <CriterionIssue key={c.ket_qua_id} criterion={c} title={titleOf(issue)} />
                ))}
              </li>
            ))}
            {looseRisks.map((risk, i) => (
              <li key={risk.ket_qua_rui_ro_id} className="issue">
                <IssueHead number={points.length + i + 1} topic={null} title={riskTitle(risk)} bad={false} />
                {plain(risk.giai_thich) && <p>{plain(risk.giai_thich)}</p>}
                <WhatToDo risks={[risk]} />
              </li>
            ))}
          </ol>
        </section>
      )}

      {attention.total > 0 && (
        <p className="simple-line fix-line">
          Sửa các điểm {citationToFix ? "cần xem lại" : "trên"} trong hợp đồng (hợp đồng đã ký thì
          sửa bằng phụ lục), rồi {client ? <Link to="/">tải bản mới lên</Link> : "tải bản mới lên"}{" "}
          để kiểm tra lại.
        </p>
      )}

      <div className="simple-extra">
        {insufficient > 0 && (
          // With nothing to fix, this is the main thing left to read.
          <details className="simple-more" open={attention.total === 0}>
            <summary>
              {insufficient} quy định chưa kết luận được
              <span className="simple-more-note">không phải là vi phạm</span>
            </summary>
            <p>Hệ thống chỉ kết luận khi có đủ thông tin và bằng chứng.</p>
            <ul className="pending-list">
              {fromContract > 0 && (
                <li>
                  <strong>{fromContract} quy định cần thêm thông tin từ hợp đồng.</strong>{" "}
                  {missingFields.length > 0
                    ? `Hợp đồng chưa ghi rõ: ${missingFields.join("; ")}. Làm rõ các thông tin này trong hợp đồng hoặc phụ lục rồi kiểm tra lại.`
                    : "Hệ thống chưa tìm thấy điều khoản hoặc thông tin liên quan trong hợp đồng."}
                </li>
              )}
              {fromReviewer > 0 && (
                <li>
                  <strong>{fromReviewer} quy định cần luật sư xác minh</strong> trước khi
                  kết luận.
                </li>
              )}
              {fromSystem > 0 && (
                <li>
                  <strong>{fromSystem} quy định hệ thống hiện chưa tự đánh giá được.</strong> Đây là
                  giới hạn của hệ thống, không phải do hợp đồng.
                </li>
              )}
            </ul>
          </details>
        )}

        {findings.length > 0 && (
          <details className="simple-more" open={citationToFix}>
            <summary>
              {findings.length} văn bản pháp luật hợp đồng viện dẫn
              <span className="simple-more-note">
                {CITATION_ORDER.concat("VALID")
                  .filter((code) => citationCount(code) > 0)
                  .map((code) => `${citationCount(code)} ${CITATION_WORDS[code]}`)
                  .join(", ")}
              </span>
            </summary>
            <p>
              Phần này chỉ kiểm tra văn bản hợp đồng tự nêu có đúng và còn hiệu lực hay không, tách
              riêng với việc hợp đồng có đáp ứng quy định pháp luật.
            </p>
            {citationProblems.length > 0 && (
              <ul className="issue-list">
                {citationProblems.map((f) => {
                  const reason = label("reasonCode", f.reason_code);
                  return (
                    <li key={f.finding_id} className="issue">
                      <header className="issue-head">
                        <h4>{index.citationById.get(f.vien_dan_id)?.raw_text ?? "Viện dẫn trong hợp đồng"}</h4>
                        <StatusBadge kind="citation" code={f.status} />
                      </header>
                      <p className="issue-reason">
                        {reason.text !== f.reason_code ? `${reason.text}.` : plain(f.ly_do)}
                        {f.status === "UNKNOWN" && " Cần luật sư xác minh; đây chưa phải là kết luận viện dẫn sai."}
                      </p>
                      <WhatToDo
                        risks={(index.risksByFinding.get(f.finding_id) ?? []).filter(
                          (r) => r.risk_type === "CITATION",
                        )}
                      />
                    </li>
                  );
                })}
              </ul>
            )}
          </details>
        )}

        {passed.length > 0 && (
          <details className="simple-more">
            <summary>{passed.length} quy định đạt</summary>
            <ul>
              {passed.map((r) => (
                <li key={r.tuan_thu_id}>
                  {nameOf(requirementIdOf(index, r.yeu_cau_ca_id)) ?? requirementText(r)}
                </li>
              ))}
            </ul>
          </details>
        )}

        <ContractFacts content={content} />
      </div>

      <ul className="simple-notes" aria-label="Lưu ý">
        {notes.map((note) => (
          <li key={note}>{note}</li>
        ))}
      </ul>
    </div>
  );
}

/** What the system read, so the reader can see at once it is their contract and read right. */
function ContractFacts({ content }: { content: ReportContent }) {
  const profile = content.contract_profile.profile as Record<string, unknown>;
  const value = (field: string) => profileValue(field, profile[field], profile);
  const rows: [string, string | null][] = [
    ...(content.contract_profile.subjects ?? [])
      .filter((s) => s.ten_chu_the)
      .map((s): [string, string | null] => [roleLabel(s.vai_tro), s.ten_chu_the ?? null]),
    ["Ngày ký", value("ngay_giao_ket")],
    ["Giá trị hợp đồng", value("gia_tri_hop_dong")],
  ];
  const handover = value("ngay_ban_giao_du_kien");
  if (handover) rows.push(["Bàn giao dự kiến", handover]);
  const unread = rows.filter(([, text]) => !text).length;
  return (
    <details className="simple-more">
      <summary>
        Thông tin đọc được từ hợp đồng
        <span className="simple-more-note">
          {[value("loai_hop_dong_id"), unread ? `${unread} mục chưa đọc được` : null]
            .filter(Boolean)
            .join(" · ")}
        </span>
      </summary>
      <dl className="contract-facts">
        {rows.map(([name, text]) => (
          <div key={name}>
            <dt>{name}</dt>
            <dd>{text ?? <span className="null">chưa đọc được</span>}</dd>
          </div>
        ))}
      </dl>
    </details>
  );
}

function IssueHead({
  number,
  topic,
  title,
  bad,
}: {
  number: number;
  topic: string | null;
  title: string;
  bad: boolean;
}) {
  return (
    <header className="issue-head">
      <span className="issue-num">{number}</span>
      <h4>
        {topic && <span className="issue-topic">{topic}</span>}
        {title}
      </h4>
      {/* A machine finding is a sign to check, not a legal ruling (BRD 4.2). */}
      <span className={`badge tone-${bad ? "bad" : "warn"}`}>
        {bad ? "Có dấu hiệu trái quy định" : "Thiếu nội dung"}
      </span>
    </header>
  );
}

/** One failed check: what the rule asks, what the contract says, why it matters, what to do. */
function CriterionIssue({ criterion, title }: { criterion: CriterionResult; title: string }) {
  const index = useReportIndex();
  const openEvidence = useOpenEvidence();
  const known = useContext(LegalBasisContext);
  const view = useReportPresentation()?.criteria[criterion.ket_qua_id];
  const risks = index.risksByCriterion.get(criterion.ket_qua_id) ?? [];
  const found = risks.filter((r) => r.risk_type !== "VERIFICATION");
  const explanation = plain(readingNotes(view?.explanation ?? criterion.giai_thich)[0]);
  const why = found.map(consequence).find(Boolean);
  const severity = found.map((r) => r.severity).find((code) => code && code !== "REVIEW_REQUIRED");
  const priority = severity ? label("severity", severity).text : null;
  // The article itself when known (it opens in place), else its document; the catalogue's own
  // entry stays in Advanced.
  const ofKind = (kind: string) =>
    (criterion.legal_basis_ids ?? []).filter((id) => known.get(id)?.kind === kind);
  const basis = ofKind("ARTICLE").length ? ofKind("ARTICLE") : ofKind("DOCUMENT");
  return (
    <div className="issue-body">
      <dl className="issue-facts">
        {/* Often the requirement is named by its only check; do not say it twice. */}
        {criterionText(criterion).trim() !== title.trim() && (
          <div>
            <dt>Quy định yêu cầu</dt>
            <dd>{criterionText(criterion)}</dd>
          </div>
        )}
        <div>
          <dt>Trong hợp đồng</dt>
          <dd>
            {explanation ??
              (criterion.finding === "MISSING"
                ? "Hợp đồng thiếu nội dung mà quy định yêu cầu."
                : `${label("criterion", criterion.finding).text}.`)}
            {(criterion.evidence ?? []).slice(0, 2).map((e, i) => (
              <figure key={`${e.doan_id}-${i}`} className="issue-quote">
                <blockquote>“{displayText(e.trich_dan).replace(/\s*\n\s*/g, " ")}”</blockquote>
                {openEvidence && (
                  <button
                    type="button"
                    className="link small"
                    onClick={() =>
                      openEvidence({
                        doanId: e.doan_id,
                        start: e.ky_tu_bat_dau,
                        end: e.ky_tu_ket_thuc,
                        quote: e.trich_dan,
                      })
                    }
                  >
                    Xem trong hợp đồng
                  </button>
                )}
              </figure>
            ))}
          </dd>
        </div>
        {why && (
          <div>
            <dt>Rủi ro có thể gặp</dt>
            <dd>
              {why}
              {priority && <span className="muted"> Ưu tiên xử lý: {priority.toLowerCase()}.</span>}
            </dd>
          </div>
        )}
        {basis.length > 0 && (
          <div>
            <dt>Căn cứ</dt>
            <dd>
              <LegalBasis ids={basis} />
            </dd>
          </div>
        )}
      </dl>
      <WhatToDo risks={found.length ? found : risks} />
    </div>
  );
}

function WhatToDo({ risks }: { risks: RiskResult[] }) {
  const index = useReportIndex();
  const presentation = useReportPresentation();
  const actions = [
    ...new Set(
      risks
        .flatMap((r) => index.recommendationsByRisk.get(r.ket_qua_rui_ro_id) ?? [])
        .map((k) => {
          const text = presentation?.recommendations[k.khuyen_nghi_ca_id]?.text ?? k.noi_dung;
          return recommendedAction(k.loai_hanh_dong, text);
        }),
    ),
  ];
  if (!actions.length) return null;
  return (
    <div className="recommendation">
      <span className="recommendation-label">Nên làm gì</span>
      {actions.map((action) => (
        <p key={action}>{action}</p>
      ))}
    </div>
  );
}
