import { useSearchParams } from "react-router-dom";

import type { FinalReport } from "../../shared/api/client";
import { fieldLabel } from "../../shared/fieldLabels";
import { label } from "../../shared/labels";
import { requirementDisplayStatus } from "./assessmentStatus";
import { type AttentionPoint, useConclusion } from "./attention";
import { NEXT_STEP, useInsufficientCauses } from "./causes";
import { aiUsage, type Cause, CAUSES, viDate } from "./explain";
import { useReportNav } from "./nav";
import { useReportIndex } from "./reportIndex";
import {
  RequirementCard,
  useRequirementReason,
} from "../assessments/compliance/ComplianceSection";
import { RiskCard } from "../assessments/risks/RisksSection";

/** Why a requirement without a conclusion is still a point to review. */
function pointReason({ requirement, criteria }: AttentionPoint): string | null {
  if (requirement?.status !== "INSUFFICIENT" || !criteria.length) return null;
  const rest = requirement.so_unknown;
  return `${criteria.length} điểm kiểm tra thiếu nội dung hoặc trái quy định${
    rest ? `; còn ${rest} điểm chưa xác định nên quy định chưa có kết luận chung` : ""
  }.`;
}

export function OverviewSection({ report }: { report: FinalReport }) {
  const content = report.report_json;
  const { go } = useReportNav();
  const [, setParams] = useSearchParams();
  const scope = content.applicable_legal_scope;
  const notApplicable = scope.filter((a) => a.applicability_status === "NOT_APPLICABLE").length;
  const { attention, ok, insufficient, outside, notTriggered, assessed, head } =
    useConclusion(content);
  const reasonOf = useRequirementReason();
  const index = useReportIndex();
  const causes = useInsufficientCauses(content);

  const openResults = (filter: { status?: string; cause?: Cause }) =>
    setParams((params) => {
      const next = new URLSearchParams({ tab: "topics", ...filter });
      const view = params.get("view");
      if (view) next.set("view", view);
      return next;
    });

  const steps = [
    ...(attention.total ? ["Xử lý từng điểm cần xem lại ở trên."] : []),
    // The most frequent causes only; every cause is explained in the list above.
    ...causes.map(([cause]) => NEXT_STEP[cause]).filter((s): s is string => !!s).slice(0, 3),
    report.report_status === "PUBLISHED"
      ? "Báo cáo đã phát hành; mọi chỉnh sửa sau này tạo phiên bản mới."
      : "Khi đã đủ thông tin, luật sư duyệt và phát hành báo cáo ở mục “Rà soát và phát hành”.",
  ];

  return (
    <div className="overview">
      <section className={`verdict tone-${head.tone}`} aria-label="Kết luận">
        <p className="verdict-kicker">Kết luận</p>
        <h2>{head.title}</h2>
        <p>{head.text}</p>
      </section>

      <div className="stats">
        <button
          type="button"
          className={`stat${attention.total ? " tone-bad" : ""}`}
          onClick={() =>
            document
              .getElementById("attention-block")
              ?.scrollIntoView({ block: "start", behavior: "smooth" })
          }
        >
          <strong>{attention.total}</strong>
          <span>cần xem lại</span>
        </button>
        <button type="button" className="stat" onClick={() => openResults({ status: "COMPLIANT" })}>
          <strong>{ok}</strong>
          <span>đạt</span>
        </button>
        <button
          type="button"
          className="stat"
          onClick={() => openResults({ status: "INSUFFICIENT" })}
        >
          <strong>{insufficient}</strong>
          <span>chưa kết luận được</span>
        </button>
      </div>
      <p className="muted small scope-line">
        {[
          `Đã kiểm tra ${assessed} trên ${scope.length} quy định đối chiếu`,
          notApplicable ? `${notApplicable} không áp dụng` : null,
          outside ? `${outside} ngoài phạm vi rà soát dự thảo` : null,
          notTriggered ? `${notTriggered} không phát sinh điều kiện` : null,
        ]
          .filter(Boolean)
          .join(" · ")}
      </p>

      {attention.total > 0 && (
        <section className="panel" id="attention-block" aria-label="Điểm cần xem lại">
          <h3>Điểm cần xem lại ({attention.total})</h3>
          <div className="stack">
            {attention.points.map((point) => (
              <div key={point.key} className="attention-point">
                {point.requirement && (
                  <RequirementCard
                    requirement={point.requirement}
                    reason={pointReason(point) ?? reasonOf(point.requirement).text}
                  />
                )}
                {point.risks.length > 0 && (
                  <div className="attention-risks">
                    {point.risks.map((r) => (
                      <RiskCard
                        key={r.ket_qua_rui_ro_id}
                        risk={r}
                        recommendations={index.recommendationsByRisk.get(r.ket_qua_rui_ro_id) ?? []}
                      />
                    ))}
                  </div>
                )}
              </div>
            ))}
            {[...attention.looseRisks, ...attention.citationRisks].map((r) => (
              <RiskCard
                key={r.ket_qua_rui_ro_id}
                risk={r}
                recommendations={index.recommendationsByRisk.get(r.ket_qua_rui_ro_id) ?? []}
              />
            ))}
          </div>
        </section>
      )}

      {causes.length > 0 && (
        <section className="panel">
          <h3>Vì sao {insufficient} quy định chưa kết luận được</h3>
          <ul className="cause-list">
            {causes.map(([cause, { count, fields }]) => {
              const topFields = [...fields]
                .sort((a, b) => b[1] - a[1])
                .slice(0, 4)
                .map(([f]) => fieldLabel(f));
              return (
                <li key={cause}>
                  <span className="cause-count">{count}</span>
                  <span className="cause-title">
                    {CAUSES[cause].title}{" "}
                    <button
                      type="button"
                      className="link small"
                      onClick={() => openResults({ cause })}
                    >
                      Xem các quy định này →
                    </button>
                  </span>
                  <span className="cause-hint">
                    {CAUSES[cause].hint}
                    {topFields.length > 0 && ` Thông tin còn thiếu: ${topFields.join(", ")}.`}
                  </span>
                </li>
              );
            })}
          </ul>
        </section>
      )}

      <section className="panel">
        <h3>Việc nên làm tiếp</h3>
        <ol className="next-steps">
          {[...new Set(steps)].map((step) => (
            <li key={step}>{step}</li>
          ))}
        </ol>
        {report.report_status !== "PUBLISHED" && (
          <div className="actions">
            <button type="button" className="button primary" onClick={() => go("review")}>
              Vào rà soát
            </button>
          </div>
        )}
      </section>

      <ResultNotes report={report} />
    </div>
  );
}

/** Everything a reader must know before trusting the numbers, in one box instead of banners. */
function ResultNotes({ report }: { report: FinalReport }) {
  const content = report.report_json;
  const { total, called } = aiUsage(content.compliance.criterion_results);
  const assessed = content.case.assessment_context;
  const notes: string[] = [];
  notes.push(
    report.report_status === "PUBLISHED"
      ? "Báo cáo đã được luật sư duyệt và phát hành."
      : `Đây là kết quả máy, chưa được luật sư duyệt (${label("reportStatus", report.report_status).text.toLowerCase()}). Không dùng như ý kiến pháp lý chính thức.`,
  );
  if (total > 0 && called === 0)
    notes.push(
      "Lần chạy này không dùng AI, nên hệ thống chưa đọc hiểu nội dung từng điều khoản: mọi điểm kiểm tra là “chưa xác định”.",
    );
  else if (called < total)
    notes.push(`AI đã đọc ${called}/${total} điểm kiểm tra (mỗi lần chạy có giới hạn số lượt gọi AI).`);
  if (content.audit.module_source === "MODULES_DI_REFERENCE")
    notes.push(
      "Tệp gốc không có trên máy chủ nên nội dung hợp đồng lấy từ bộ dữ liệu mẫu; các bước đánh giá vẫn chạy thật.",
    );
  if (content.audit.module_source === "REFERENCE_REPLAY")
    notes.push("Bản chạy thử tích hợp (phát lại đáp án mẫu), không phải kết quả đánh giá hợp đồng.");
  if (content.audit.evidence_mode === "SYNTHETIC")
    notes.push(
      "Ca này dùng chứng từ và dữ kiện giả lập (chế độ đồ án); kết quả được tính theo kịch bản giả lập đó.",
    );
  const shown = content.compliance.requirement_results.map(requirementDisplayStatus);
  const outside = shown.filter((s) => s === "OUTSIDE_REVIEW_SCOPE").length;
  const notTriggered = shown.filter((s) => s === "NOT_TRIGGERED").length;
  if (assessed.review_mode === "DRAFT_REVIEW")
    notes.push(
      `Đây là rà soát dự thảo trước khi ký: hệ thống chỉ kiểm tra nội dung các điều khoản.${
        outside
          ? ` ${outside} quy định cần giấy tờ về việc thực hiện hợp đồng (đã ký, thu tiền, bàn giao…) nên chưa được đánh giá và không được coi là đã đáp ứng.`
          : ""
      }`,
    );
  else if (outside)
    notes.push(`${outside} quy định nằm ngoài phạm vi đánh giá đã chọn và không được coi là đã đáp ứng.`);
  if (notTriggered)
    notes.push(
      `${notTriggered} quy định không phát sinh nghĩa vụ cho hợp đồng này sau khi xét điều kiện riêng.`,
    );
  const signed = content.contract_profile.profile.ngay_giao_ket;
  notes.push(
    assessed.moc_ap_dung
      ? `Quy định được chọn theo luật có hiệu lực tại ngày ${viDate(assessed.moc_ap_dung)} (mốc khai báo khi tải lên).`
      : signed
        ? `Không khai báo mốc áp dụng khi tải lên; hệ thống tự xác định mốc thời gian cho từng quy định (thường là ngày ký ${viDate(signed)}, đọc từ hợp đồng).`
        : "Không đọc được ngày ký trong hợp đồng, nên một số quy định chưa rõ có áp dụng hay không.",
  );
  return (
    <section className="panel notes" aria-label="Lưu ý về kết quả này">
      <h3>Lưu ý về kết quả này</h3>
      <ul>
        {notes.map((note) => (
          <li key={note}>{note}</li>
        ))}
      </ul>
    </section>
  );
}
