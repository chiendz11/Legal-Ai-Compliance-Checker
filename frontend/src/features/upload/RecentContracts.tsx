import { Link } from "react-router-dom";

import { caseLink, clientStage, STAGE_TEXT, useClientHistory } from "../../app/ClientSidebar";
import { PdfThumb } from "../../shared/components/PdfThumb";
import { mockEnabled } from "../../shared/env";
import { contractSourceUrl } from "../assessments/evidence/EvidenceViewer";
import { viDate } from "../reports/explain";

const PREVIEW_RATIO = 0.62; // the title part of page 1

/** The client's three latest contracts under the upload box; nothing until they have one. */
export function RecentContracts() {
  const history = useClientHistory();
  const recent = (history.data?.items ?? []).filter((item) => caseLink(item)).slice(0, 3);
  if (!history.isPending && recent.length === 0) return null;
  return (
    <section className="recent" aria-label="Hợp đồng gần đây">
      <h2>Hợp đồng gần đây</h2>
      {history.isPending ? (
        <div className="recent-grid" role="status" aria-label="Đang tải hợp đồng gần đây">
          {[0, 1, 2].map((i) => (
            <div key={i} className="recent-card" aria-hidden="true">
              <span className="recent-preview">
                <span className="pdf-thumb" style={{ aspectRatio: `1 / ${PREVIEW_RATIO}` }}>
                  <i className="skeleton" />
                </span>
              </span>
              <span className="recent-info">
                <i className="skeleton sk-line" style={{ width: "80%" }} />
                <i className="skeleton sk-line" style={{ width: "50%" }} />
              </span>
            </div>
          ))}
        </div>
      ) : (
        <div className="recent-grid">
          {recent.map((item) => {
            const stage = clientStage(item);
            const name = item.ten_tai_lieu ?? item.case.hop_dong_id;
            const pdf = item.case.source.mime_type === "application/pdf";
            return (
              <Link
                key={item.case.ca_id}
                className="recent-card"
                to={caseLink(item)!}
                title={`${name} · ${STAGE_TEXT[stage]}`}
              >
                <span className="recent-preview">
                  <PdfThumb
                    source={pdf && !mockEnabled ? contractSourceUrl(item.case.hop_dong_id) : null}
                    ratio={PREVIEW_RATIO}
                    label={pdf ? "PDF" : "DOCX"}
                  />
                </span>
                <span className="recent-info">
                  <span className="recent-name">{name}</span>
                  <span className="recent-meta">
                    <i className={`stage-dot stage-${stage}`} aria-hidden="true" />
                    <span className="recent-stage">{STAGE_TEXT[stage]}</span>
                    <span className="recent-date">
                      {viDate(item.case.assessment_context.ngay_danh_gia)}
                    </span>
                  </span>
                </span>
              </Link>
            );
          })}
        </div>
      )}
    </section>
  );
}
