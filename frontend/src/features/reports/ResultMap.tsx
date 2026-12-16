import { useEffect, useState } from "react";

import type { ReportContent } from "../../shared/api/client";
import { useWorkspaceMode } from "../../shared/auth";
import { useOpenEvidence } from "../assessments/evidence/EvidenceViewer";
import {
  type Bucket,
  BUCKET_TEXT,
  BUCKETS,
  type BucketRow,
  countBuckets,
  useBuckets,
} from "./buckets";
import { checksWholeContract, notRead, openQuestion } from "./explain";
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
    .map(([field]) => openQuestion(field));
  const notes: Partial<Record<Bucket, string>> = {
    contract: questions.length
      ? questions.join("; ").replace(/^./, (c) => c.toUpperCase())
      : "Không thấy điều khoản liên quan",
    open: notRead(content) ? "AI chưa đọc điều khoản" : "Lý do ghi ở từng quy định",
    reviewer: "AI chưa đủ căn cứ để kết luận",
    system: "Không phải lỗi của hợp đồng",
  };
  // Answers first, then what is still open.
  const order: Bucket[] = ["attention", "ok", "open", "reviewer", "contract", "system"];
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
  published = false,
  onRequestReview,
}: {
  content: ReportContent;
  only: Bucket | null;
  onOnly: (bucket: Bucket | null) => void;
  published?: boolean;
  onRequestReview?: () => void;
}) {
  const all = useBuckets(content);
  const client = useWorkspaceMode() === "client";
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

  const groupRows = (source: BucketRow[]) => {
    const map = new Map<string, BucketRow[]>();
    for (const row of source) {
      const key = groupKey(row);
      map.set(key, [...(map.get(key) ?? []), row]);
    }
    return [...map].sort((a, b) => topicOrder(a[0]) - topicOrder(b[0]));
  };

  const openRows = client && !only ? all.filter((r) => r.bucket === "open") : [];
  const mainSource = only
    ? all.filter((r) => r.bucket === only)
    : client
      ? all.filter((r) => r.bucket !== "open")
      : all;
  const ordered = groupRows(mainSource);
  const openOrdered = groupRows(openRows);
  const largest = Math.max(1, ...groupRows(all).map(([, rows]) => rows.length));
  const points = (rows: BucketRow[]) => countBuckets(rows).attention;
  const shown = only
    ? ordered
    : ordered.filter(([, rows]) => rows.some(answered)).sort((a, b) => points(b[1]) - points(a[1]));
  const rest = only || client ? [] : ordered.filter(([, rows]) => !rows.some(answered));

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
      {openRows.length > 0 && (
        <div className="client-open-card">
          <div className="client-open-head">
            <div>
              <h4>
                {published
                  ? `${openRows.length} điều kiện đặc thù phụ thuộc hồ sơ ngoài hợp đồng`
                  : `Có ${openRows.length} điều kiện đặc thù cần luật sư đối chiếu theo đúng trường hợp của bạn`}
              </h4>
              <p className="muted small">
                Các mục này phụ thuộc hồ sơ pháp lý bên ngoài (thông báo đủ điều kiện bán, bảo lãnh
                ngân hàng…) hoặc tình huống riêng chưa ghi trong hợp đồng — không phải lỗi vi phạm của
                hợp đồng.
              </p>
            </div>
            {!published && onRequestReview && (
              <button type="button" className="button primary nowrap" onClick={onRequestReview}>
                Gửi luật sư thẩm định
              </button>
            )}
          </div>
          <details
            className="topic-rest"
            open={restOpen || shown.length === 0}
            onToggle={(event) => setRestOpen(event.currentTarget.open)}
          >
            <summary>Xem chi tiết {openRows.length} mục chưa có kết luận</summary>
            {openOrdered.map(topic)}
          </details>
        </div>
      )}
      {rest.length > 0 && (
        <details
          className="topic-rest"
          open={restOpen || shown.length === 0}
          onToggle={(event) => setRestOpen(event.currentTarget.open)}
        >
          <summary>{rest.length} nhóm nội dung chưa có kết luận</summary>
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
            {sameReason(rows).map((group) =>
              group.length === 1 ? (
                rule(group[0]!, false)
              ) : (
                <li key={group[0]!.requirement.yeu_cau_ca_id} className="rule-group">
                  <p>
                    <i className={`swatch b-${group[0]!.bucket}`} />
                    <span>{statusText(group[0]!)}</span>
                  </p>
                  <ul>{group.map((row) => rule(row, true))}</ul>
                </li>
              ),
            )}
          </ul>
        )}
      </details>
    );
  }

  /** One rule; in a group the reason is already written above it. */
  function rule(row: BucketRow, grouped: boolean) {
    const id = row.requirement.yeu_cau_ca_id;
    const criteria = index.criteriaByRequirement.get(id) ?? [];
    const whole = criteria.length > 0 && criteria.every(checksWholeContract);
    const evidence = criteria.flatMap((c) =>
      c.excluded || checksWholeContract(c) ? [] : (c.evidence ?? []),
    )[0];
    const notes = [
      !grouped && statusText(row),
      row.bucket === "ok" && whole && "Đã kiểm tra trên toàn bộ hợp đồng.",
      editOf("ket_qua_tuan_thu", row.requirement.tuan_thu_id)?.status && "Luật sư đã chỉnh sửa.",
    ].filter(Boolean);
    // A point to review has its own card above; that one takes the link.
    const here = row.bucket !== "attention";
    return (
      <li
        key={id}
        id={here ? focusDomId(id) : undefined}
        className={here && framed(id) ? "focused" : undefined}
      >
        {!grouped && <i className={`swatch b-${row.bucket}`} />}
        <div>
          <b>{nameOf(requirementIdOf(index, id)) ?? requirementText(row.requirement)}</b>
          {notes.length > 0 && <span>{notes.join(" ")}</span>}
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
  }
}

const RANK: Record<Bucket, number> = {
  attention: 0,
  ok: 1,
  open: 2,
  reviewer: 3,
  contract: 4,
  system: 5,
};

const answered = (row: BucketRow) => row.bucket === "ok" || row.bucket === "attention";

// The reason of an "open" rule already says there is no conclusion.
const statusText = (row: BucketRow) =>
  answered(row)
    ? `${BUCKET_TEXT[row.bucket]}.`
    : row.bucket === "open"
      ? row.reason
      : `${BUCKET_TEXT[row.bucket]}. ${row.reason}`;

/** Rules with the same result for the same reason belong together: the reason is written once. */
export function sameReason(rows: BucketRow[]): BucketRow[][] {
  const groups = new Map<string, BucketRow[]>();
  for (const row of [...rows].sort((a, b) => RANK[a.bucket] - RANK[b.bucket])) {
    const key = statusText(row);
    groups.set(key, [...(groups.get(key) ?? []), row]);
  }
  return [...groups.values()];
}
