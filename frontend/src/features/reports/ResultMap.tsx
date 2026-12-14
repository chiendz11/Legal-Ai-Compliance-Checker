import { useEffect, useState } from "react";

import type { ReportContent } from "../../shared/api/client";
import { fieldLabel } from "../../shared/fieldLabels";
import { useOpenEvidence } from "../assessments/evidence/EvidenceViewer";
import {
  type Bucket,
  BUCKET_TEXT,
  BUCKETS,
  type BucketRow,
  countBuckets,
  useBuckets,
} from "./buckets";
import { checksWholeContract } from "./explain";
import { focusDomId, useFramed, useReportNav } from "./nav";
import { useLawyerEdit } from "./reviewed";
import {
  requirementIdOf,
  requirementText,
  useReportIndex,
  useRequirementGroup,
  useRequirementName,
} from "./reportIndex";
import { OTHER_TOPIC, topicOrder, topicTitle } from "./topics";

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

const partsOf = (rows: BucketRow[]) => {
  const counts = countBuckets(rows);
  const parts = BUCKETS.filter((b) => counts[b] > 0);
  return { counts, parts, spoken: parts.map((b) => `${BUCKET_TEXT[b]}: ${counts[b]}`).join(", ") };
};

/** A subject's bar: pointing at it lists what each colour is and how many rules it holds. */
function TopicBar({ rows }: { rows: BucketRow[] }) {
  const [at, setAt] = useState<Bucket | "all" | null>(null);
  const { counts, parts, spoken } = partsOf(rows);
  return (
    <span
      className="rbar-box thin"
      onMouseEnter={() => setAt("all")}
      onMouseLeave={() => setAt(null)}
    >
      <span className="rbar" role="img" aria-label={spoken}>
        {parts.map((b) => (
          <i
            key={b}
            className={at && at !== "all" && at !== b ? "dim" : undefined}
            style={{ flexGrow: counts[b] }}
            onMouseEnter={() => setAt(b)}
          >
            <i className={`b-${b}`} />
          </i>
        ))}
      </span>
      {at && (
        <span className="rbar-tip" aria-hidden="true">
          {parts.map((b) => (
            <span key={b} className={at === b ? "on" : undefined}>
              <i className={`swatch b-${b}`} />
              {BUCKET_TEXT[b]}
              <strong>{counts[b]}</strong>
            </span>
          ))}
        </span>
      )}
    </span>
  );
}

/** The whole check as one bar, with what each part means; a part opens its rules. */
export function ResultBar({
  content,
  onPick,
}: {
  content: ReportContent;
  onPick: (bucket: Bucket) => void;
}) {
  const rows = useBuckets(content);
  // The part pointed at, in the bar or in the legend: the other one lights up with it.
  const [at, setAt] = useState<Bucket | null>(null);
  const { counts, parts, spoken } = partsOf(rows);
  if (!rows.length) return null;
  let before = 0;
  const missing = new Map<string, number>();
  for (const row of rows)
    if (row.bucket === "contract")
      for (const field of row.fields) missing.set(field, (missing.get(field) ?? 0) + 1);
  const questions = [...missing]
    .sort((a, b) => b[1] - a[1])
    .slice(0, 3)
    .map(([field]) => OPEN_QUESTIONS[field] ?? fieldLabel(field).toLowerCase());
  const notes: Partial<Record<Bucket, string>> = {
    contract: questions.length
      ? questions.join("; ").replace(/^./, (c) => c.toUpperCase())
      : "Không thấy điều khoản liên quan",
    reviewer: "AI chưa đủ căn cứ để kết luận",
    system: "Không phải lỗi của hợp đồng",
  };
  // Answers first, then what is still open.
  const order: Bucket[] = ["attention", "ok", "reviewer", "contract", "system"];
  return (
    <div className="result-bar">
      <span className="rbar" role="img" aria-label={spoken} onMouseLeave={() => setAt(null)}>
        {parts.map((b) => {
          const middle = (before + counts[b] / 2) / rows.length;
          before += counts[b];
          return (
            // The legend below has the same parts as buttons; this is their mouse shortcut.
            <i
              key={b}
              className={at && at !== b ? "dim" : undefined}
              style={{ flexGrow: counts[b] }}
              onMouseEnter={() => setAt(b)}
              onClick={() => onPick(b)}
            >
              <i className={`b-${b}`} />
              {at === b && (
                <span className={`rbar-tip one${middle > 0.5 ? " end" : ""}`} aria-hidden="true">
                  <b>{BUCKET_TEXT[b]}</b>
                  {counts[b]} trong {rows.length} quy định · Bấm để xem
                </span>
              )}
            </i>
          );
        })}
      </span>
      <ul className="rbar-legend">
        {order
          .filter((b) => counts[b] > 0 || b === "attention" || b === "ok")
          .map((b) => (
            <li key={b}>
              <button
                type="button"
                className={at === b ? "on" : undefined}
                disabled={!counts[b]}
                onMouseEnter={() => setAt(b)}
                onMouseLeave={() => setAt(null)}
                onClick={() => onPick(b)}
              >
                <i className={`swatch b-${b}`} />
                <strong>{counts[b]}</strong>
                <span>
                  {BUCKET_TEXT[b]}
                  {notes[b] && <small>{notes[b]}</small>}
                </span>
              </button>
            </li>
          ))}
      </ul>
    </div>
  );
}

/** A subject's result in two words; the bar's tooltip has the rest. */
function topicResult(rows: BucketRow[]): string {
  const counts = countBuckets(rows);
  if (counts.attention) return `${counts.attention} cần xem lại`;
  return counts.ok ? `${counts.ok} đạt` : "";
}

/** The same rules by subject: subjects with a result first, the others folded, then rule by rule. */
export function TopicMap({
  content,
  only,
  onOnly,
}: {
  content: ReportContent;
  only: Bucket | null;
  onOnly: (bucket: Bucket | null) => void;
}) {
  const all = useBuckets(content);
  const index = useReportIndex();
  const groupOf = useRequirementGroup();
  const nameOf = useRequirementName();
  const openEvidence = useOpenEvidence();
  const { focus } = useReportNav();
  const [opened, setOpened] = useState<Set<string>>(new Set());
  const [restOpen, setRestOpen] = useState(false);
  const groupKey = (row: BucketRow) =>
    groupOf(requirementIdOf(index, row.requirement.yeu_cau_ca_id)) ?? OTHER_TOPIC;

  const framed = useFramed();
  const editOf = useLawyerEdit();
  // A point to review has its own card above the map, so it opens nothing here.
  const focusGroups = all
    .filter((r) => r.bucket !== "attention" && framed(r.requirement.yeu_cau_ca_id))
    .map(groupKey)
    .join("|");
  useEffect(() => {
    if (!focusGroups) return;
    setOpened((now) => new Set([...now, ...focusGroups.split("|")]));
    setRestOpen(true); // it may be in the folded part
  }, [focusGroups, focus]);

  const groups = new Map<string, BucketRow[]>();
  for (const row of all) {
    if (only && row.bucket !== only) continue;
    const key = groupKey(row);
    groups.set(key, [...(groups.get(key) ?? []), row]);
  }
  const ordered = [...groups].sort((a, b) => topicOrder(a[0]) - topicOrder(b[0]));
  const largest = Math.max(1, ...ordered.map(([, rows]) => rows.length));
  const answered = (rows: BucketRow[]) => rows.some((r) => r.bucket === "attention" || r.bucket === "ok");
  const points = (rows: BucketRow[]) => countBuckets(rows).attention;
  const shown = only
    ? ordered
    : ordered.filter(([, rows]) => answered(rows)).sort((a, b) => points(b[1]) - points(a[1]));
  const rest = only ? [] : ordered.filter(([, rows]) => !answered(rows));

  return (
    <section className="topic-map" id="topic-map" aria-label="Kết quả theo từng nội dung">
      <header>
        <h3 className="simple-head">Kết quả theo từng nội dung</h3>
        {only && (
          <button type="button" className="button" onClick={() => onOnly(null)}>
            Đang xem: {BUCKET_TEXT[only]} · Bỏ lọc
          </button>
        )}
      </header>
      {shown.map(topic)}
      {rest.length > 0 && (
        <details
          className="topic-rest"
          open={restOpen || shown.length === 0}
          onToggle={(event) => setRestOpen(event.currentTarget.open)}
        >
          <summary>{rest.length} nội dung chưa có kết quả</summary>
          {rest.map(topic)}
        </details>
      )}
    </section>
  );

  function topic([key, rows]: [string, BucketRow[]]) {
    return (
      <details key={key} className="topic-line" open={opened.has(key)}>
        <summary
          onClick={(event) => {
            event.preventDefault(); // the state below decides what is open
            setOpened((now) => {
              const next = new Set(now);
              if (!next.delete(key)) next.add(key);
              return next;
            });
          }}
        >
          <span className="topic-name">{topicTitle(key)}</span>
          <span className="topic-track">
            <span style={{ width: `${(rows.length / largest) * 100}%` }}>
              <TopicBar rows={rows} />
            </span>
          </span>
          <span className="topic-count">
            {only ? `${rows.length} quy định` : topicResult(rows)}
          </span>
        </summary>
        {opened.has(key) && (
          <ul className="rule-list">
            {[...rows]
              .sort((a, b) => RANK[a.bucket] - RANK[b.bucket])
              .map((row) => {
                const id = row.requirement.yeu_cau_ca_id;
                const criteria = index.criteriaByRequirement.get(id) ?? [];
                const whole = criteria.length > 0 && criteria.every(checksWholeContract);
                const evidence = criteria.flatMap((c) =>
                  c.excluded || checksWholeContract(c) ? [] : (c.evidence ?? []),
                )[0];
                return (
                  // A point to review has its own card above; that one takes the link.
                  <li
                    key={id}
                    id={row.bucket === "attention" ? undefined : focusDomId(id)}
                    className={
                      framed(id) && row.bucket !== "attention" ? "focused" : undefined
                    }
                  >
                    <i className={`swatch b-${row.bucket}`} />
                    <div>
                      <b>
                        {nameOf(requirementIdOf(index, id)) ?? requirementText(row.requirement)}
                      </b>
                      <span>
                        {row.bucket === "ok" ? `Đạt.${whole ? " Đã kiểm tra trên toàn bộ hợp đồng." : ""}` : `${BUCKET_TEXT[row.bucket]}. `}
                        {row.bucket !== "ok" && row.bucket !== "attention" && row.reason}
                        {editOf("ket_qua_tuan_thu", row.requirement.tuan_thu_id)?.status &&
                          " Luật sư đã chỉnh sửa."}
                      </span>
                    </div>
                    {evidence && openEvidence && (
                      <button
                        type="button"
                        className="link small"
                        onClick={() =>
                          openEvidence({
                            doanId: evidence.doan_id,
                            start: evidence.ky_tu_bat_dau,
                            end: evidence.ky_tu_ket_thuc,
                            quote: evidence.trich_dan,
                          })
                        }
                      >
                        Xem trong hợp đồng
                      </button>
                    )}
                  </li>
                );
              })}
          </ul>
        )}
      </details>
    );
  }
}

const RANK: Record<Bucket, number> = { attention: 0, ok: 1, reviewer: 2, contract: 3, system: 4 };
