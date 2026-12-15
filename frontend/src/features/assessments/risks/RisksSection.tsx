import type { Recommendation, RiskResult } from "../../../shared/api/client";
import { Disclosure, StatusBadge } from "../../../shared/components/ui";
import { shortCitationId } from "../../../shared/labels";
import { useReportPresentation } from "../../reports/assessmentStatus";
import { LegalBasis } from "../../reports/legalBasis";
import { focusDomId, useReportNav } from "../../reports/nav";
import { consequence, riskDescription } from "../../reports/plainText";
import {
  readRecommendation,
  recommendedAction,
  VERIFICATION_ACTIONS,
} from "../../reports/recommendation";
import { riskTitle, useReportIndex } from "../../reports/reportIndex";

function actionLabel(code: string): string {
  if (code === "REQUEST_EVIDENCE") return "Cần bổ sung chứng cứ";
  return VERIFICATION_ACTIONS.has(code) ? "Cần xác minh" : "Cách sửa";
}

/**
 * Who wrote the recommendation's wording. The standard template needs no note; a fallback or
 * an AI-personalised text (C11 personalizer, e.g. a local Qwen model) is said plainly.
 */
function recommendationSource(code: string | null | undefined): string | null {
  if (!code || code === "TEMPLATE_ENGINE_NO_LLM") return null;
  if (code === "TEMPLATE_ENGINE_FALLBACK")
    return "Soạn theo mẫu chuẩn (không dùng được bản AI cá thể hóa).";
  if (/qwen/i.test(code))
    return `Câu chữ được AI cá thể hóa (${code.split("@")[0]}), cần luật sư duyệt.`;
  if (/GEMINI|OPENAI|LLM|gpt/i.test(code)) return "Câu chữ do AI soạn, cần luật sư duyệt.";
  return null;
}

/** One line saying what to do; the template's full text stays one click away. */
export function RecommendationBlock({ recommendation }: { recommendation: Recommendation }) {
  const { focus } = useReportNav();
  // The report's presentation binds draft slots to observed values and withholds a draft whose
  // values are missing; the stored template text is only a fallback for older reports.
  const presentation = useReportPresentation();
  const text =
    presentation?.recommendations[recommendation.khuyen_nghi_ca_id]?.text ?? recommendation.noi_dung;
  const view = readRecommendation(text);
  return (
    <div
      className={`recommendation${focus === recommendation.khuyen_nghi_ca_id ? " focused" : ""}`}
      id={focusDomId(recommendation.khuyen_nghi_ca_id)}
    >
      <span className="recommendation-label">
        {actionLabel(recommendation.loai_hanh_dong)}
      </span>
      <p>{recommendedAction(recommendation.loai_hanh_dong, text)}</p>
      {recommendationSource(recommendation.model_version) && (
        <p className="muted small">{recommendationSource(recommendation.model_version)}</p>
      )}
      {view.details.length > 0 && (
        <details className="more-filters">
          <summary>Xem gợi ý đầy đủ</summary>
          <dl className="recommendation-details">
            {view.details.map((d) => (
              <div key={d.title}>
                <dt>{d.title}</dt>
                <dd>{d.text}</dd>
              </div>
            ))}
          </dl>
        </details>
      )}
    </div>
  );
}

/** `nested`: shown under its own requirement, whose name the catalogue title would only repeat. */
export function RiskCard({
  risk,
  recommendations,
  nested = false,
}: {
  risk: RiskResult;
  recommendations: Recommendation[];
  nested?: boolean;
}) {
  const index = useReportIndex();
  const { focus, go } = useReportNav();
  const criterion = risk.source.ket_qua_tieu_chi_id
    ? index.criterionById.get(risk.source.ket_qua_tieu_chi_id)
    : undefined;
  const finding = risk.source.citation_finding_id
    ? index.findingById.get(risk.source.citation_finding_id)
    : undefined;
  // The catalogue's text mixes a reader sentence with engine notes: show the first, keep the rest
  // one click away.
  const why = consequence(risk);
  const raw = riskDescription(risk);
  return (
    <article
      className={`card-flat risk${focus === risk.ket_qua_rui_ro_id ? " focused" : ""}`}
      id={focusDomId(risk.ket_qua_rui_ro_id)}
    >
      <header className="criterion-head">
        {risk.severity !== "REVIEW_REQUIRED" && <StatusBadge kind="severity" code={risk.severity} />}
        <strong>{nested && why ? why : riskTitle(risk)}</strong>
      </header>
      {why && !nested && <p>{why}</p>}
      {recommendations.map((k) => (
        <RecommendationBlock key={k.khuyen_nghi_ca_id} recommendation={k} />
      ))}
      <div className="links">
        {criterion && (
          <button type="button" className="link" onClick={() => go("topics", criterion.ket_qua_id)}>
            Xem điểm kiểm tra và bằng chứng
          </button>
        )}
        {finding && (
          <button
            type="button"
            className="link"
            onClick={() => go("citations", finding.finding_id)}
            title={finding.vien_dan_id}
          >
            Xem {shortCitationId(finding.vien_dan_id)} (
            <StatusBadge kind="citation" code={finding.status} />)
          </button>
        )}
      </div>
      {risk.legal_basis_ids.length > 0 && (
        <p className="small">
          <span className="muted">Căn cứ pháp lý: </span>
          <LegalBasis ids={risk.legal_basis_ids} />
        </p>
      )}
      {raw && raw.trim() !== why && (
        <Disclosure summary="Chi tiết kỹ thuật">
          <p className="small muted">{raw}</p>
        </Disclosure>
      )}
    </article>
  );
}

