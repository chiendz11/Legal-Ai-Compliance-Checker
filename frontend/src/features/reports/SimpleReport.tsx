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
import { type AttentionPoint, countPassages, severityOf, useConclusion } from "./attention";
import type { Bucket } from "./buckets";
import { aiUsage, notRead } from "./explain";
import { LegalBasis, LegalBasisContext } from "./legalBasis";
import {
  consequence,
  distinctQuotes,
  plain,
  plainWords,
  readerFix,
  readerNote,
  readerQuotes,
  type ReaderQuote,
} from "./plainText";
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
export function SimpleReport({
  report,
  status,
  onRequestReview,
}: {
  report: FinalReport;
  status?: ReactNode;
  onRequestReview?: () => void;
}) {
  const content = report.report_json;
  const index = useReportIndex();
  const client = useWorkspaceMode() === "client";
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
  const unread = notRead(content); // nothing was concluded, so there is no list worth showing
  // Points that quote the same clause are fixed together; each one names the others.
  const presentation = useReportPresentation();
  const passages = points.map((issue) =>
    issue.criteria.flatMap((c) =>
      readerQuotes(
        c.evidence,
        readerNote(presentation?.criteria[c.ket_qua_id]?.explanation ?? c.giai_thich),
      ),
    ),
  );
  const sameClause = (i: number) =>
    points
      .map((_, j) => j)
      .filter(
        (j) =>
          j !== i &&
          passages[i]!.some((a) =>
            passages[j]!.some((b) => a.doanId === b.doanId && a.start < b.end && b.start < a.end),
          ),
      );
  // One sentence often breaks several rules: say how many passages there are to fix.
  const places = countPassages(passages);
  // A long list opens as headlines, most serious first; the reader opens what they need.
  const folded = points.length > 3;
  const [openAll, setOpenAll] = useState<{ open: boolean } | null>(null);
  const levels = ["CRITICAL", "HIGH", "MEDIUM", "LOW"]
    .map((code) => [code, points.filter((p) => severityOf(p) === code).length] as const)
    .filter(([, count]) => count > 0)
    .map(([code, count]) => `${count} ưu tiên ${label("severity", code).text.toLowerCase()}`);

  const note = [
    report.report_status === "PUBLISHED"
      ? "Báo cáo đã được luật sư duyệt, không thay thế quyết định của cơ quan có thẩm quyền."
      : "Kết quả do AI phân tích, chưa qua luật sư thẩm định; chỉ để tham khảo, không thay thế ý kiến của luật sư.",
    total > 0 && called === 0 && !broken && !unread && "Lần phân tích này chưa dùng AI để đọc điều khoản.",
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
          {folded && (
            <p className="issue-intro">
              <span>
                {levels.length > 0 ? `${levels.join(", ")}. ` : ""}
                {places < points.length ? `${points.length} điểm này nằm ở ${places} đoạn cần sửa hoặc bổ sung. ` : ""}
                Bấm vào từng điểm để xem chi tiết.
              </span>
              <button
                type="button"
                className="link"
                onClick={() => setOpenAll({ open: !openAll?.open })}
              >
                {openAll?.open ? "Thu gọn tất cả" : "Mở tất cả"}
              </button>
            </p>
          )}
          <ol className="issue-list">
            {points.map((issue, i) => (
              <IssuePoint
                key={issue.key}
                issue={issue}
                number={i + 1}
                topic={topicOf(issue.key)}
                title={titleOf(issue)}
                framed={framed(issue.key)}
                startOpen={!folded || i === 0}
                openAll={openAll}
                sameClause={sameClause(i).map((j) => j + 1)}
              />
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

      {!unread && (
        <TopicMap
          content={content}
          only={only}
          onOnly={setOnly}
          published={report.report_status === "PUBLISHED"}
          onRequestReview={onRequestReview}
        />
      )}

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
  // Lawyer-verified regime transitions (e.g. Article 83(5)).
  for (const [field, verified] of Object.entries(
    content.case.assessment_context.verified_transitions ?? {},
  )) {
    if (field === SALE_ELIGIBILITY_FACT && sale) continue;
    rows.push([
      fieldLabel(field),
      `${verified.value ? "Đã đủ điều kiện" : "Chưa đủ điều kiện"} (luật sư xác minh: ${verified.basis_note})`,
    ]);
  }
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

const listed = (numbers: number[]) =>
  numbers.length > 1
    ? `${numbers.slice(0, -1).join(", ")} và ${numbers[numbers.length - 1]}`
    : String(numbers[0]);

/** One requirement to look at. In a long list it shows as a headline until opened. */
function IssuePoint({
  issue,
  number,
  topic,
  title,
  framed,
  startOpen,
  openAll,
  sameClause,
}: {
  issue: AttentionPoint;
  number: number;
  topic: string | null;
  title: string;
  framed: boolean;
  startOpen: boolean;
  openAll: { open: boolean } | null;
  sameClause: number[];
}) {
  const editOf = useLawyerEdit();
  const [open, setOpen] = useState(startOpen);
  useEffect(() => {
    if (openAll) setOpen(openAll.open);
  }, [openAll]);
  useEffect(() => {
    if (framed) setOpen(true); // opened from the contract or from a link
  }, [framed]);
  const level = severityOf(issue);
  const earlier = sameClause.find((other) => other < number);
  return (
    <li
      className={`issue${framed ? " focused" : ""}${open ? "" : " folded"}`}
      id={focusDomId(issue.key)}
    >
      <IssueHead
        number={number}
        topic={topic}
        note={[
          level && `Ưu tiên ${label("severity", level).text.toLowerCase()}`,
          earlier !== undefined && `Chung đoạn với điểm ${earlier}`,
        ]
          .filter(Boolean)
          .join(" · ")}
        title={title}
        // Content the contract leaves out is named as missing, not as a breach.
        bad={
          issue.criteria.some((c) => c.finding === "VIOLATED") ||
          (issue.criteria.length === 0 && issue.requirement?.status === "NON_COMPLIANT")
        }
        edited={
          !!editOf("ket_qua_tuan_thu", issue.requirement?.tuan_thu_id) ||
          issue.criteria.some((c) => editOf("ket_qua_tieu_chi", c.ket_qua_id))
        }
        open={open}
        onToggle={() => setOpen(!open)}
      />
      {open && issue.criteria.length === 0 && (
        <p className="muted">
          Hệ thống ghi nhận quy định này chưa được đáp ứng đầy đủ nhưng chưa xác định được đoạn hợp
          đồng cụ thể; cần luật sư xem lại.
        </p>
      )}
      {open && issue.criteria.length > 0 && (
        <IssueBody criteria={issue.criteria} title={title}>
          {sameClause.length > 0 && (
            <p className="issue-same">
              Cùng điều khoản với điểm {listed(sameClause)}: sửa một lần cho các điểm này.
            </p>
          )}
        </IssueBody>
      )}
    </li>
  );
}

function IssueHead({
  number,
  topic,
  note = null,
  title,
  bad,
  edited = false,
  open,
  onToggle,
}: {
  number: number;
  topic: string | null;
  note?: string | null;
  title: string;
  bad: boolean;
  edited?: boolean;
  open?: boolean;
  onToggle?: () => void;
}) {
  const above = [topic, note, edited && "Luật sư đã chỉnh sửa"].filter(Boolean).join(" · ");
  return (
    <header className="issue-head">
      <span className="issue-num">{number}</span>
      <h4>
        {above && <span className="issue-topic">{above}</span>}
        {onToggle ? (
          <button type="button" className="issue-toggle" aria-expanded={open} onClick={onToggle}>
            {title}
          </button>
        ) : (
          title
        )}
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
export function IssueBody({
  criteria,
  title,
  children,
}: {
  criteria: CriterionResult[];
  title: string;
  children?: ReactNode;
}) {
  const index = useReportIndex();
  const known = useContext(LegalBasisContext);
  const risks = criteria.flatMap((c) => index.risksByCriterion.get(c.ket_qua_id) ?? []);
  const found = risks.filter((r) => r.risk_type !== "VERIFICATION");
  // A fix written for the clause says more than the catalogue's general advice on that check.
  const editOf = useLawyerEdit();
  const fixed = new Set(
    criteria
      .filter((c) => fixOf(c, editOf("ket_qua_tieu_chi", c.ket_qua_id)?.giai_thich))
      .flatMap((c) => index.risksByCriterion.get(c.ket_qua_id) ?? [])
      .map((r) => r.ket_qua_rui_ro_id),
  );
  const why = [...new Set(found.map(consequence).filter(Boolean))];
  // The article itself when known (it opens in place), else its document; the catalogue's own
  // entry stays in Advanced.
  const ids = [...new Set(criteria.flatMap((c) => c.legal_basis_ids ?? []))];
  const ofKind = (kind: string) => ids.filter((id) => known.get(id)?.kind === kind);
  const basis = ofKind("ARTICLE").length ? ofKind("ARTICLE") : ofKind("DOCUMENT");
  const views = useReportPresentation()?.criteria;
  const quotes = distinctQuotes(
    criteria.map((c) =>
      readerQuotes(c.evidence, readerNote(views?.[c.ket_qua_id]?.explanation ?? c.giai_thich)),
    ),
  );
  return (
    <div className="issue-body">
      {children}
      {criteria.map((c, i) => (
        <CheckFacts key={c.ket_qua_id} criterion={c} title={title} quotes={quotes[i]!} />
      ))}
      {(why.length > 0 || basis.length > 0) && (
        <dl className="issue-facts">
          {why.length > 0 && (
            <div>
              <dt>Rủi ro có thể gặp</dt>
              <dd>{why.join(" ")}</dd>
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
      <WhatToDo
        risks={found.length ? found : risks}
        asked={criteria.map(criterionText)}
        writtenOnly={fixed}
      />
    </div>
  );
}

/** The AI's proposed fix of a violated check; the lawyer's own words replace it. */
const fixOf = (criterion: CriterionResult, written?: string | null) =>
  criterion.finding === "VIOLATED" && !written ? readerFix(criterion.giai_thich) : null;

/** One failed check: what the rule asks and what the contract says. */
function CheckFacts({
  criterion,
  title,
  quotes,
}: {
  criterion: CriterionResult;
  title: string;
  quotes: ReaderQuote[];
}) {
  const openEvidence = useOpenEvidence();
  const view = useReportPresentation()?.criteria[criterion.ket_qua_id];
  const edit = useLawyerEdit()("ket_qua_tieu_chi", criterion.ket_qua_id);
  const note = readerNote(view?.explanation ?? criterion.giai_thich);
  const explanation = edit?.giai_thich ?? note;
  const fix = fixOf(criterion, edit?.giai_thich);
  return (
    <dl className="issue-facts">
      {/* Often the requirement is named by its only check; do not say it twice. */}
      {criterionText(criterion).trim() !== title.trim() && (
        <div>
          <dt>Quy định yêu cầu</dt>
          <dd>{plainWords(criterionText(criterion))}</dd>
        </div>
      )}
      <div>
        <dt>Trong hợp đồng</dt>
        <dd>
          {explanation ??
            (criterion.finding === "MISSING"
              ? "Hợp đồng thiếu nội dung mà quy định yêu cầu."
              : `${label("criterion", criterion.finding).text}.`)}
          {quotes.map((quote) => (
            <figure key={`${quote.doanId}-${quote.start}`} className="issue-quote">
              <blockquote>“{whole(displayText(quote.text))}”</blockquote>
              {openEvidence && (
                <button
                  type="button"
                  className="link small"
                  onClick={() =>
                    openEvidence({ doanId: quote.doanId, start: quote.start, end: quote.end })
                  }
                >
                  Xem trong hợp đồng
                </button>
              )}
            </figure>
          ))}
        </dd>
      </div>
      {fix && (
        <div>
          <dt>Gợi ý sửa</dt>
          <dd>{fix}</dd>
        </div>
      )}
    </dl>
  );
}

/** A quote that stops in the middle of a sentence says so. */
const whole = (text: string) => (/[.;:!?…)”"]$/.test(text) ? text : `${text}…`);

/** `asked`: what the rule asks, already written above, so an action does not repeat it. */
function WhatToDo({
  risks,
  asked = [],
  writtenOnly,
}: {
  risks: RiskResult[];
  asked?: string[];
  /** Risks whose check already shows a fix: only a lawyer's own advice is added for them. */
  writtenOnly?: Set<string>;
}) {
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
          if (writtenOnly?.has(k.ket_qua_rui_ro_id)) return "";
          const text = presentation?.recommendations[k.khuyen_nghi_ca_id]?.text ?? k.noi_dung;
          return withoutRepeat(recommendedAction(k.loai_hanh_dong, text), asked);
        })
        .filter(Boolean),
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
