import { type ReactNode, useContext, useEffect, useState } from "react";
import { Link } from "react-router-dom";

import type {
  CriterionResult,
  FinalReport,
  ReportContent,
  RiskResult,
} from "../../shared/api/client";
import { StatusBadge } from "../../shared/components/ui";
import { label } from "../../shared/labels";
import { fieldLabel } from "../../shared/fieldLabels";
import { profileValue, roleLabel, SALE_ELIGIBILITY_FACT, saleNotice } from "../../shared/profileValues";
import { displayText } from "../../shared/text";
import { useWorkspaceMode } from "../../shared/auth";
import { useOpenEvidence } from "../assessments/evidence/EvidenceViewer";
import { useReportPresentation } from "./assessmentStatus";
import { type AttentionPoint, useConclusion } from "./attention";
import type { Bucket } from "./buckets";
import { aiUsage } from "./explain";
import { LegalBasis, LegalBasisContext } from "./legalBasis";
import { consequence, plain, readingNotes } from "./plainText";
import { focusDomId, useFramed, useReportNav } from "./nav";
import { recommendedAction, withoutRepeat } from "./recommendation";
import { ResultBar, TopicMap } from "./ResultMap";
import {
  criterionText,
  requirementIdOf,
  requirementText,
  riskTitle,
  useReportIndex,
  useRequirementName,
} from "./reportIndex";
import { countEdits, editsOf, useLawyerEdit } from "./reviewed";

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
  const { attention, outside, head, topicOf } = useConclusion(content);
  const [only, setOnly] = useState<Bucket | null>(null);
  const { focus } = useReportNav();
  useEffect(() => setOnly(null), [focus]); // a passage picked in the contract may be filtered out
  const pick = (bucket: Bucket) => {
    setOnly(bucket);
    const to = bucket === "attention" && attention.points[0] ? focusDomId(attention.points[0].key) : "topic-map";
    setTimeout(() => document.getElementById(to)?.scrollIntoView({ block: "start" }), 50);
  };
  const nameOf = useRequirementName();
  const framed = useFramed();
  const edited = countEdits(editsOf(content));
  const editOf = useLawyerEdit();
  // The two branches stay apart (BRD 8.8, AC-11): compliance issues come from the applicable
  // law, citation issues from the legal documents the contract itself names.
  const { points, looseRisks } = attention;
  const complianceCount = points.length + looseRisks.length;
  const findings = content.citation_validation.findings;
  const citationCount = (code: string) => findings.filter((f) => f.status === code).length;
  const citationProblems = findings
    .filter((f) => f.status !== "VALID")
    .sort((a, b) => CITATION_ORDER.indexOf(a.status) - CITATION_ORDER.indexOf(b.status));
  const titleOf = (issue: AttentionPoint) =>
    nameOf(requirementIdOf(index, issue.key)) ??
    (issue.requirement ? requirementText(issue.requirement) : null) ??
    (issue.criteria[0] ? criterionText(issue.criteria[0]) : "Quy định chưa có tên");
  // Open only when there is something to act on: a law that is wrong or no longer in force.
  const citationToFix =
    attention.citationRisks.length > 0 || citationCount("INVALID") + citationCount("STALE") > 0;
  const { total, called, broken } = aiUsage(content.compliance.criterion_results);

  const note = [
    report.report_status === "PUBLISHED"
      ? "Báo cáo đã được luật sư duyệt, không thay thế quyết định của cơ quan có thẩm quyền."
      : "Kết quả do AI phân tích, chưa qua luật sư thẩm định; chỉ để tham khảo, không thay thế ý kiến của luật sư.",
    total > 0 && called === 0 && !broken && "Lần phân tích này chưa dùng AI để đọc điều khoản.",
    outside > 0 && "Chưa kiểm tra việc ký kết, thu tiền và bàn giao.",
  ].filter(Boolean);

  return (
    <div className="simple-report">
      <section className={`verdict summary tone-${head.tone}`} aria-label="Kết luận">
        <div>
          <p className="verdict-kicker">Kết luận</p>
          <h2>{head.title}</h2>
          <p>{head.text}</p>
        </div>
        <ResultBar content={content} onPick={pick} />
        {edited > 0 && (
          <p className="lawyer-edits">
            Luật sư đã chỉnh sửa {edited} nội dung. Kết quả ở đây là kết quả sau chỉnh sửa.
          </p>
        )}
      </section>

      {status}

      {complianceCount > 0 && (
        <section aria-label="Nội dung chưa đáp ứng quy định pháp luật">
          <h3 className="simple-head">Nội dung chưa đáp ứng quy định pháp luật</h3>
          <ol className="issue-list">
            {points.map((issue, i) => (
              <li key={issue.key} className={`issue${framed(issue.key) ? " focused" : ""}`} id={focusDomId(issue.key)}>
                <IssueHead
                  number={i + 1}
                  topic={topicOf(issue.key)}
                  title={titleOf(issue)}
                  bad={
                    issue.requirement?.status === "NON_COMPLIANT" ||
                    issue.criteria.some((c) => c.finding === "VIOLATED")
                  }
                  edited={
                    !!editOf("ket_qua_tuan_thu", issue.requirement?.tuan_thu_id) ||
                    issue.criteria.some((c) => editOf("ket_qua_tieu_chi", c.ket_qua_id))
                  }
                />
                {issue.criteria.length === 0 && (
                  <p className="muted">
                    Hệ thống ghi nhận quy định này chưa được đáp ứng đầy đủ nhưng chưa xác định được
                    đoạn hợp đồng cụ thể; cần luật sư xem lại.
                  </p>
                )}
                {issue.criteria.length > 0 && (
                  <IssueBody criteria={issue.criteria} title={titleOf(issue)} />
                )}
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

      {results.length > 0 && <TopicMap content={content} only={only} onOnly={setOnly} />}

      <div className="simple-extra">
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
                    <li key={f.finding_id} className={`issue${framed(f.finding_id) ? " focused" : ""}`} id={focusDomId(f.finding_id)}>
                      <header className="issue-head">
                        <h4>
                          {editOf("phat_hien_vien_dan", f.finding_id) && (
                            <span className="issue-topic">Luật sư đã chỉnh sửa</span>
                          )}
                          {index.citationById.get(f.vien_dan_id)?.raw_text ?? "Viện dẫn trong hợp đồng"}
                        </h4>
                        <StatusBadge kind="citation" code={f.status} />
                      </header>
                      <p className="issue-reason">
                        {editOf("phat_hien_vien_dan", f.finding_id)?.ly_do ??
                          (reason.text !== f.reason_code ? `${reason.text}.` : plain(f.ly_do))}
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

        <ContractFacts content={content} />
      </div>

      <p className="simple-notes">{note.join(" ")}</p>
    </div>
  );
}

/** What the system read, so the reader can see at once it is their contract and read right. */
function ContractFacts({ content }: { content: ReportContent }) {
  const openEvidence = useOpenEvidence();
  const index = useReportIndex();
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
  const sale = content.contract_profile.facts?.find((f) => f.ten_truong === SALE_ELIGIBILITY_FACT);
  const passage = index.profileEvidenceById.get(sale?.evidence_ids?.[0] ?? "");
  // What the uploader declared, where the contract itself does not say.
  for (const [field, declared] of Object.entries(content.case.assessment_context.declared_facts ?? {}))
    if (declared != null && profile[field] == null)
      rows.push([fieldLabel(field), `${profileValue(field, declared, {})} (người tải lên khai)`]);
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
            <dd>{text ?? <span className="null">Chưa đọc được</span>}</dd>
          </div>
        ))}
        {sale && (
          <div>
            <dt>{fieldLabel(sale.ten_truong)}</dt>
            <dd>
              {saleNotice(sale)}{" "}
              {passage && openEvidence && (
                <button
                  type="button"
                  className="link small"
                  onClick={() =>
                    openEvidence({
                      doanId: passage.doan_id,
                      start: passage.ky_tu_bat_dau,
                      end: passage.ky_tu_ket_thuc,
                      quote: passage.trich_dan,
                    })
                  }
                >
                  Xem trong hợp đồng
                </button>
              )}
            </dd>
          </div>
        )}
      </dl>
    </details>
  );
}

function IssueHead({
  number,
  topic,
  title,
  bad,
  edited = false,
}: {
  number: number;
  topic: string | null;
  title: string;
  bad: boolean;
  edited?: boolean;
}) {
  return (
    <header className="issue-head">
      <span className="issue-num">{number}</span>
      <h4>
        {(topic || edited) && (
          <span className="issue-topic">
            {[topic, edited && "Luật sư đã chỉnh sửa"].filter(Boolean).join(" · ")}
          </span>
        )}
        {title}
      </h4>
      {/* A machine finding is a sign to check, not a legal ruling (BRD 4.2). */}
      <span className={`badge tone-${bad ? "bad" : "warn"}`}>
        {bad ? "Có dấu hiệu trái quy định" : "Thiếu nội dung"}
      </span>
    </header>
  );
}

/**
 * What the rule asks and what the contract says, check by check; then, once for the whole rule,
 * why it matters, the law and what to do (its checks nearly always share them).
 */
function IssueBody({ criteria, title }: { criteria: CriterionResult[]; title: string }) {
  const index = useReportIndex();
  const known = useContext(LegalBasisContext);
  const risks = criteria.flatMap((c) => index.risksByCriterion.get(c.ket_qua_id) ?? []);
  const found = risks.filter((r) => r.risk_type !== "VERIFICATION");
  const why = [...new Set(found.map(consequence).filter(Boolean))];
  const severity = ["HIGH", "MEDIUM", "LOW"].find((code) => found.some((r) => r.severity === code));
  // The article itself when known (it opens in place), else its document; the catalogue's own
  // entry stays in Advanced.
  const ids = [...new Set(criteria.flatMap((c) => c.legal_basis_ids ?? []))];
  const ofKind = (kind: string) => ids.filter((id) => known.get(id)?.kind === kind);
  const basis = ofKind("ARTICLE").length ? ofKind("ARTICLE") : ofKind("DOCUMENT");
  return (
    <div className="issue-body">
      {criteria.map((c) => (
        <CheckFacts key={c.ket_qua_id} criterion={c} title={title} />
      ))}
      {(why.length > 0 || basis.length > 0) && (
        <dl className="issue-facts">
          {why.length > 0 && (
            <div>
              <dt>Rủi ro có thể gặp</dt>
              <dd>
                {why.join(" ")}
                {severity && (
                  <div className="muted">Ưu tiên xử lý: {label("severity", severity).text}</div>
                )}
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
      )}
      <WhatToDo risks={found.length ? found : risks} asked={criteria.map(criterionText)} />
    </div>
  );
}

/** One failed check: what the rule asks and what the contract says. */
function CheckFacts({ criterion, title }: { criterion: CriterionResult; title: string }) {
  const openEvidence = useOpenEvidence();
  const view = useReportPresentation()?.criteria[criterion.ket_qua_id];
  const edit = useLawyerEdit()("ket_qua_tieu_chi", criterion.ket_qua_id);
  const explanation =
    edit?.giai_thich ?? plain(readingNotes(view?.explanation ?? criterion.giai_thich)[0]);
  return (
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
    </dl>
  );
}

/** `asked`: what the rule asks, already written above, so an action does not repeat it. */
function WhatToDo({ risks, asked = [] }: { risks: RiskResult[]; asked?: string[] }) {
  const index = useReportIndex();
  const presentation = useReportPresentation();
  const editOf = useLawyerEdit();
  const actions = [
    ...new Set(
      risks
        .flatMap((r) => index.recommendationsByRisk.get(r.ket_qua_rui_ro_id) ?? [])
        .map((k) => {
          const written = editOf("khuyen_nghi_danh_gia", k.khuyen_nghi_ca_id)?.noi_dung;
          if (written) return written;
          const text = presentation?.recommendations[k.khuyen_nghi_ca_id]?.text ?? k.noi_dung;
          return withoutRepeat(recommendedAction(k.loai_hanh_dong, text), asked);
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
