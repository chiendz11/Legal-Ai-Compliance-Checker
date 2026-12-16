import { useQuery } from "@tanstack/react-query";
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";

import type { AssessmentCase, ReportRecord } from "../../shared/api/client";
import {
  useCases,
  useLegalBasis,
  useReport,
  useRequirementNames,
  useReviewRequest,
  useRunResults,
} from "../../shared/api/queries";
import { Icon } from "../../shared/components/icons";
import { LoadState, MachineText, Notice } from "../../shared/components/ui";
import { useWorkspaceMode } from "../../shared/auth";
import { mockEnabled } from "../../shared/env";
import { ModeSwitch, useViewMode } from "../../shared/viewMode";
import { CitationsSection } from "../assessments/citations/CitationsSection";
import { TopicsSection } from "../assessments/compliance/ComplianceSection";
import { contractSourceUrl, EvidenceProvider } from "../assessments/evidence/EvidenceViewer";
import { ContractText } from "../assessments/evidence/ContractText";
import { PdfViewer, type PdfTarget } from "../assessments/evidence/PdfViewer";
import { ProfileSection } from "../assessments/profile/ProfileSection";
import { ClientReviewPanel, LawyerRequestPanel, useOfficialReportId } from "../review/PortalPanels";
import { ReviewWorkbench } from "../review/ReviewWorkbench";
import { notRead, viDate } from "./explain";
import { LegalBasisContext } from "./legalBasis";
import { LegalDrawerProvider } from "./LegalDrawer";
import { focusDomId, PickedContext, TABS, type TabId, useReportNav } from "./nav";
import { editsOf, LawyerEditsContext, reviewedContent, reviewedPresentation } from "./reviewed";
import { OverviewSection } from "./OverviewSection";
import {
  buildIndex,
  ReportIndexContext,
  type RequirementInfo,
  RequirementNamesContext,
} from "./reportIndex";
import { SimpleReport } from "./SimpleReport";
import { TechnicalSection } from "./TechnicalSection";
import { ReportPresentationContext } from "./assessmentStatus";
import { useConclusion } from "./attention";
import { type Bucket, BUCKET_TEXT, BUCKETS } from "./buckets";
import { type ContractMark, type MarkCheck, type MarkPart, placesOf, useContractMarks } from "./contractMarks";
import { MarkPanel } from "./MarkPanel";

export function ReportPage() {
  const { baoCaoId = "" } = useParams();
  const { data, error } = useReport(baoCaoId);
  if (!data) return <LoadState error={error} />;
  return <ReportView record={data} />;
}

function ReportView({ record }: { record: ReportRecord }) {
  const report = record.report;
  // What people read has the lawyer's edits in it; review and engineering views keep both apart.
  const edits = editsOf(report.report_json);
  const content = useMemo(() => reviewedContent(report.report_json), [report]);
  const shown = useMemo(() => ({ ...report, report_json: content }), [report, content]);
  const presentation = useMemo(
    () => reviewedPresentation(record.presentation ?? null, editsOf(report.report_json)),
    [record, report],
  );
  const index = useMemo(() => buildIndex(content), [content]);
  const legalBasis = useLegalBasis(report.bao_cao_id);
  const basisById = useMemo(
    () => new Map((legalBasis.data?.items ?? []).map((item) => [item.id, item])),
    [legalBasis.data],
  );
  const requirementNames = useRequirementNames(report.bao_cao_id);
  const namesById = useMemo(
    () =>
      new Map<string, RequirementInfo>(
        (requirementNames.data?.items ?? []).map((item) => [
          item.requirement_id,
          { title: item.title, group: item.obligation_group ?? null },
        ]),
      ),
    [requirementNames.data],
  );
  const { tab, focus, go, split, chosen, setSplit } = useReportNav();
  const client = useWorkspaceMode() === "client";
  const simple = useViewMode() === "simple" || client;
  const [pdfTarget, setPdfTarget] = useState<PdfTarget | null>(null);
  const source = useContractSource(content.case);
  // Evidence clicks open the contract beside the report and highlight the quote there: the PDF
  // itself, or the stored text of a Word file. Otherwise they fall back to the text drawer.
  const readable = isPdf(content.case) ? !source.error : !mockEnabled;
  // The plain report starts beside the contract where there is room, unless the reader once
  // closed it. The advanced view has its own columns and opens the contract on request.
  useEffect(() => {
    if (chosen || !simple || !readable || mockEnabled) return;
    if (window.innerWidth >= 1280 && localStorage.getItem(SPLIT_KEY) !== "off") setSplit(true);
  }, [chosen, simple, readable, setSplit]);
  const marks = useContractMarks(content, record.run_id, split && readable, presentation);
  // The passage on screen, however the reader got there: a click, the arrows or the report.
  const current = useMemo(
    () =>
      marks.find((m) =>
        m.places.flat().some(
          (part) =>
            pdfTarget?.doanId === part.doanId &&
            (pdfTarget.start ?? 0) === (part.start ?? 0) &&
            pdfTarget.quote === part.quote,
        ),
      ) ?? null,
    [marks, pdfTarget],
  );
  const picked = useMemo(() => {
    const ids = (current?.checks ?? []).flatMap((c) => c.requirement ?? c.citation ?? []);
    return new Set(focus && ids.includes(focus) ? ids : []);
  }, [current, focus]);
  const openCheck = useCallback(
    (check: MarkCheck) => {
      if (simple) go("overview", check.requirement ?? check.citation);
      else if (check.criterion) go("topics", check.criterion);
      else go("contract", check.citation);
    },
    [simple, go],
  );
  // Opening the PDF narrows the report column and reflows it; keep the clicked button where
  // the reader saw it instead of letting the page jump.
  const anchor = useRef<{ el: HTMLElement; top: number } | null>(null);
  const locate = useCallback(
    (target: Omit<PdfTarget, "nonce">) => {
      setPdfTarget({ ...target, nonce: Date.now() });
      if (!split) {
        const el = document.activeElement;
        anchor.current =
          el instanceof HTMLElement && el !== document.body
            ? { el, top: el.getBoundingClientRect().top }
            : null;
        setSplit(true);
      }
    },
    [split, setSplit],
  );
  useLayoutEffect(() => {
    const kept = anchor.current;
    anchor.current = null;
    if (kept?.el.isConnected) window.scrollBy(0, kept.el.getBoundingClientRect().top - kept.top);
  }, [split]);

  useEffect(() => {
    if (!focus) return;
    // Let the target section (and any auto-opened <details>) render first. A timer, not
    // requestAnimationFrame, which never fires while the tab is in the background.
    const timer = setTimeout(
      () => document.getElementById(focusDomId(focus))?.scrollIntoView({ block: "center" }),
      50,
    );
    return () => clearTimeout(timer);
    // Topic groups and legal-basis text load later and move the target; scroll again then.
  }, [tab, focus, namesById, basisById]);

  return (
    <ReportPresentationContext.Provider value={presentation}>
    <LawyerEditsContext.Provider value={edits}>
    <PickedContext.Provider value={picked}>
    <ReportIndexContext.Provider value={index}>
      <RequirementNamesContext.Provider value={namesById}>
        <LegalBasisContext.Provider value={basisById}>
          <LegalDrawerProvider baoCaoId={report.bao_cao_id}>
          <EvidenceProvider
            caseInfo={content.case}
            runId={record.run_id}
            onLocate={readable ? locate : undefined}
          >
            {/* One tree for both layouts: toggling the PDF must not remount the report, which
                would close every opened topic and lose the reader's place. */}
            <div className={split ? "split-layout" : undefined}>
              {split && (
                <SourcePane
                  caseInfo={content.case}
                  runId={record.run_id}
                  source={source}
                  target={pdfTarget}
                  marks={marks}
                  current={current}
                  onCheck={openCheck}
                  onLocate={locate}
                />
              )}
              <div className={split ? "split-report" : undefined}>
                <ReportBody record={record} report={shown} />
              </div>
            </div>
          </EvidenceProvider>
          </LegalDrawerProvider>
        </LegalBasisContext.Provider>
      </RequirementNamesContext.Provider>
    </ReportIndexContext.Provider>
    </PickedContext.Provider>
    </LawyerEditsContext.Provider>
    </ReportPresentationContext.Provider>
  );
}

const isPdf = (caseInfo: AssessmentCase) => caseInfo.source.mime_type === "application/pdf";

/** The original PDF as a same-origin blob URL (checks tenant access; one download per page). */
function useContractSource(caseInfo: AssessmentCase) {
  const url = contractSourceUrl(caseInfo.hop_dong_id);
  const source = useQuery({
    queryKey: ["contract-source", caseInfo.hop_dong_id],
    enabled: isPdf(caseInfo),
    staleTime: Infinity,
    retry: false,
    queryFn: async () => {
      const response = await fetch(url);
      if (!response.ok) {
        const body = await response.json().catch(() => null);
        throw new Error(body?.error?.message ?? `HTTP ${response.status}`);
      }
      return URL.createObjectURL(await response.blob());
    },
  });
  return source;
}

const SPLIT_KEY = "lc.splitContract";

const targetOf = ({ page, pageEnd, quote, doanId, start }: MarkPart) => ({
  page,
  pageEnd,
  quote,
  doanId,
  start,
});

/** What the colours in the contract mean, and a way to walk through them one by one. */
function MarkBar({
  marks,
  current,
  hidden,
  onHidden,
  onLocate,
  onStep,
  still,
}: {
  marks: ContractMark[];
  current: ContractMark | null;
  hidden: Bucket[];
  onHidden: (tones: Bucket[]) => void;
  onLocate: (target: Omit<PdfTarget, "nonce">) => void;
  onStep: (mark: ContractMark) => void;
  /** The reader is already at a passage: do not move the page. */
  still: boolean;
}) {
  const list = marks.filter((m) => !hidden.includes(m.tone));
  const at = current ? list.indexOf(current) : -1;
  const urgent = list.findIndex((m) => m.tone === "attention");
  // Open the contract at the first passage to look at, not at its cover.
  const opened = useRef(false);
  useEffect(() => {
    if (opened.current) return;
    opened.current = true;
    // The report keeps showing its conclusion until the reader picks a passage.
    if (!still && list[urgent]) onLocate(targetOf(list[urgent].places[0]![0]!));
  });
  const step = (by: number) => {
    const next =
      at >= 0 ? (at + by + list.length) % list.length : by > 0 ? Math.max(0, urgent) : list.length - 1;
    const mark = list[next];
    if (mark) onStep(mark);
  };
  return (
    <div className="mark-bar">
      {BUCKETS.map((tone) => {
        return (
          marks.some((m) => m.tone === tone) && (
            <button
              key={tone}
              type="button"
              className="mark-key"
              aria-pressed={!hidden.includes(tone)}
              title={hidden.includes(tone) ? "Bấm để tô lại" : "Bấm để ẩn màu này"}
              onClick={() =>
                onHidden(hidden.includes(tone) ? hidden.filter((t) => t !== tone) : [...hidden, tone])
              }
            >
              <i className={`swatch b-${tone}`} />
              {BUCKET_TEXT[tone]}
            </button>
          )
        );
      })}
      {list.length > 0 && (
        <span className="mark-steps">
          <button type="button" className="circle-btn" aria-label="Kết quả trước" onClick={() => step(-1)}>
            <Icon name="chevronLeft" />
          </button>
          {at >= 0 && `${at + 1}/${list.length}`}
          <button type="button" className="circle-btn" aria-label="Kết quả sau" onClick={() => step(1)}>
            <Icon name="chevronRight" />
          </button>
        </span>
      )}
    </div>
  );
}

/** Original contract beside the findings; evidence clicks highlight the quote in it. */
function SourcePane({
  caseInfo,
  runId,
  source,
  target,
  marks,
  current,
  onCheck,
  onLocate,
}: {
  caseInfo: AssessmentCase;
  runId: string;
  source: ReturnType<typeof useContractSource>;
  target: PdfTarget | null;
  marks: ContractMark[];
  current: ContractMark | null;
  onCheck: (check: MarkCheck) => void;
  onLocate: (target: Omit<PdfTarget, "nonce">) => void;
}) {
  const [hidden, setHidden] = useState<Bucket[]>([]);
  // Least urgent first, so the passages to look at are drawn on top.
  const shown = useMemo(
    () =>
      [...BUCKETS]
        .reverse()
        .filter((tone) => !hidden.includes(tone))
        .flatMap((tone) => marks.filter((m) => m.tone === tone))
        .flatMap((m) => m.places.flat().map((p, part) => ({ ...p, part, id: m.id, tone: m.tone }))),
    [marks, hidden],
  );
  const pdf = isPdf(caseInfo);
  const results = useRunResults(caseInfo.ca_id, runId, !pdf);
  const [closed, setClosed] = useState<number | null>(null);
  const close = useCallback(() => setClosed(target?.nonce ?? null), [target]);
  // Other places the opened rule rests on, when they also belong to other rules.
  const { focus } = useReportNav();
  const opened =
    current?.checks.find((c) => [c.requirement, c.criterion, c.citation].includes(focus ?? "")) ??
    current?.checks[0];
  const rule = opened && (opened.requirement ?? opened.key);
  const places = useMemo(() => (rule ? placesOf(marks, rule) : []), [marks, rule]);
  const related = useMemo(
    () =>
      marks
        .filter((m) => m !== current && m.checks.some((c) => (c.requirement ?? c.key) === rule))
        .map((m) => m.id),
    [marks, current, rule],
  );
  const openMark = (id: string, part = 0) => {
    const mark = marks.find((m) => m.id === id);
    if (!mark) return;
    onLocate({ ...targetOf(mark.places.flat()[part]!), picked: true });
    if (mark.checks[0]) onCheck(mark.checks[0]);
  };
  const stepTo = (mark: ContractMark) => {
    onLocate(targetOf(mark.places[0]![0]!));
    if (mark.checks[0]) onCheck(mark.checks[0]);
  };
  const url = contractSourceUrl(caseInfo.hop_dong_id);
  return (
    <aside className="pdf-pane" aria-label="Hợp đồng gốc">
      {(source.data || results.data) && marks.length > 0 && (
        <MarkBar
          marks={marks}
          current={current}
          hidden={hidden}
          onHidden={setHidden}
          onLocate={onLocate}
          onStep={stepTo}
          still={target !== null}
        />
      )}
      {pdf ? (
        source.data ? (
          <PdfViewer
            url={source.data}
            target={target}
            marks={shown}
            current={current?.id ?? null}
            related={related}
            onMark={openMark}
          />
        ) : source.error ? (
          <Notice tone="warn">
            <strong>Chưa xem được tệp gốc ở đây.</strong> Tệp PDF của ca này nằm trên máy chủ lưu
            trữ của dataset, hiện không truy cập được. Báo cáo, trích dẫn và vị trí trang vẫn dùng
            bình thường; hợp đồng tải lên hệ thống thì xem được trực tiếp.
            {caseInfo.source.url_nguon && (
              <div className="actions">
                <a
                  className="button"
                  href={caseInfo.source.url_nguon}
                  target="_blank"
                  rel="noreferrer"
                >
                  Mở bản công khai tại nguồn
                </a>
                <span className="small muted">
                  Có thể khác bản đã băm SHA-256 trong báo cáo.
                </span>
              </div>
            )}
            <MachineText text={source.error.message} />
          </Notice>
        ) : (
          <p className="muted small">Đang tải tệp gốc…</p>
        )
      ) : (
        <>
          {results.data ? (
            <ContractText
              chunks={results.data.chunks}
              target={target}
              marks={shown}
              current={current?.id ?? null}
              related={related}
              onMark={openMark}
            />
          ) : (
            <p className="muted small">
              {results.error ? "Chưa tải được nội dung hợp đồng." : "Đang tải hợp đồng…"}
            </p>
          )}
          <p className="contract-source">
            Nội dung đọc từ tệp Word. <a href={url}>Tải tệp gốc</a>
          </p>
        </>
      )}
      {current && closed !== target?.nonce && (
        <MarkPanel
          mark={current}
          opened={opened ?? null}
          places={places}
          at={places.findIndex((place) =>
            place.some((p) => p.doanId === target?.doanId && p.quote === target?.quote),
          )}
          onPlace={(place) => onLocate(targetOf(place[0]!))}
          onOpen={onCheck}
          onClose={close}
        />
      )}
    </aside>
  );
}

/** `report` is the one to read, with the lawyer's edits; `record` is as stored. */
function ReportBody({ record, report }: { record: ReportRecord; report: ReportRecord["report"] }) {
  const content = report.report_json;
  const { tab } = useReportNav();
  const client = useWorkspaceMode() === "client";
  // Clients always read the plain-language report; the technical views are the office's.
  const simple = useViewMode() === "simple" || client;
  const [reviewDialogOpen, setReviewDialogOpen] = useState(false);
  const unread = notRead(content);
  const reviewRequest = useReviewRequest(content.case.ca_id, client && !mockEnabled);
  const canRequestReview =
    client &&
    !mockEnabled &&
    !unread &&
    report.report_status !== "PUBLISHED" &&
    (!reviewRequest.data || reviewRequest.data.status === "DECLINED");
  const status = client ? (
    <ClientReviewPanel
      record={record}
      unread={unread}
      dialogOpen={reviewDialogOpen}
      onDialogOpenChange={setReviewDialogOpen}
    />
  ) : null;
  // The conclusion comes first, except on a draft a lawyer's official report has replaced.
  const replaced = useOfficialReportId(record, client) !== null;
  return (
    <>
      <ReportHeader record={record} />
      {!client && <LawyerRequestPanel record={record} />}
      {replaced && status}
      {mockEnabled && (
        <Notice tone="info">
          Dữ liệu mẫu (mock): báo cáo tham chiếu dùng để dựng giao diện, không phải kết quả chạy thật.
        </Notice>
      )}
      {simple ? (
        <div className="report-content simple">
          <SimpleReport
            report={report}
            status={replaced ? null : status}
            onRequestReview={canRequestReview ? () => setReviewDialogOpen(true) : undefined}
          />
        </div>
      ) : (
      <div className="report-layout">
        <SectionNav content={content} />
        <div className="report-content">
          {tab === "overview" && <OverviewSection report={report} />}
          {tab === "topics" && <TopicsSection content={content} />}
          {tab === "contract" && (
            <>
              <ProfileSection profile={content.contract_profile} />
              <CitationsSection citations={content.citation_validation} />
            </>
          )}
          {tab === "review" &&
            (mockEnabled ? (
              <Notice tone="info">Rà soát cần máy chủ thật; chế độ dữ liệu mẫu chỉ đọc.</Notice>
            ) : (
              <ReviewWorkbench record={record} />
            ))}
          {tab === "technical" && <TechnicalSection record={record} />}
        </div>
      </div>
      )}
    </>
  );
}

/** Document name from the case list; the report itself only stores IDs. */
function useDocumentName(caId: string, fallback: string) {
  const { data } = useCases({ q: caId, page_size: 1 });
  const item = data?.items.find((i) => i.case.ca_id === caId);
  return item?.ten_tai_lieu ?? fallback;
}

function ReportHeader({ record }: { record: ReportRecord }) {
  const { report } = record;
  const kase = report.report_json.case;
  const name = useDocumentName(kase.ca_id, `Hợp đồng ${kase.hop_dong_id}`);
  const published = report.report_status === "PUBLISHED";
  const client = useWorkspaceMode() === "client";
  const simple = useViewMode() === "simple" || client;
  const exportUrl = (query: string) =>
    `/api/v1/reports/${encodeURIComponent(report.bao_cao_id)}/export?format=${query}`;
  return (
    <header className="report-header">
      <p className="crumbs">
        {client ? <Link to="/">Hợp đồng của tôi</Link> : <Link to="/cases">Danh sách hợp đồng</Link>} / Báo cáo
      </p>
      <h1>{name}</h1>
      <div className="header-meta">
        <span className={`badge tone-${published ? "good" : "warn"}`}>
          {published
            ? client
              ? "Bản chính thức · Luật sư đã xác nhận"
              : "Đã phát hành"
            : client
              ? "Báo cáo sơ bộ · Chưa qua luật sư thẩm định"
              : "Báo cáo sơ bộ · Chưa phát hành"}
        </span>
        {kase.assessment_context.review_mode === "DRAFT_REVIEW" && (
          <span className="badge tone-neutral">Rà soát dự thảo trước khi ký</span>
        )}
        <span>Đánh giá ngày {viDate(kase.assessment_context.ngay_danh_gia)}</span>
        {!simple && (
          <Link to="/help#doc-bao-cao" className="small">
            Cách đọc báo cáo này
          </Link>
        )}
      </div>
      <div className="actions">
        {!client && <ModeSwitch />}
        {!mockEnabled && <SplitToggle />}
        {/* The client's official report has its downloads next to the lawyer's confirmation. */}
        {!mockEnabled && simple && !(client && published) && (
          // The short file holds what this view shows; the full one is in the advanced view.
          <a className="button" href={exportUrl("pdf&detail=summary")}>
            <Icon name="download" />
            {published ? "Tải báo cáo (PDF)" : "Tải báo cáo sơ bộ (PDF)"}
          </a>
        )}
        {!mockEnabled && !simple && (
          <details className="menu">
            <summary className="button">
              <Icon name="download" />
              Tải báo cáo
            </summary>
            <div className="menu-list">
              {(
                [
                  ["pdf", "PDF đầy đủ"],
                  ["docx", "Word đầy đủ"],
                  ["pdf&detail=summary", "PDF rút gọn – gửi khách"],
                  ["docx&detail=summary", "Word rút gọn – gửi khách"],
                  ["json", "JSON – dữ liệu gốc có dấu xác thực"],
                ] as const
              ).map(([format, text]) => (
                <a key={format} href={exportUrl(format)}>
                  {text}
                </a>
              ))}
            </div>
          </details>
        )}
      </div>
    </header>
  );
}

function SplitToggle() {
  const { split, setSplit } = useReportNav();
  return (
    <button type="button" className="button" aria-pressed={split} onClick={() => {
        localStorage.setItem(SPLIT_KEY, split ? "off" : "on");
        setSplit(!split);
      }}>
      {split ? "Đóng hợp đồng gốc" : "Xem cùng hợp đồng gốc"}
    </button>
  );
}

/** Left table of contents: four reading steps, then engineering detail apart. */
function SectionNav({ content }: { content: ReportRecord["report"]["report_json"] }) {
  const { tab, go } = useReportNav();
  const { attention, assessed } = useConclusion(content);
  const counts: Partial<Record<TabId, number>> = { topics: assessed };
  const steps = TABS.filter((t) => t.id !== "technical");
  return (
    <nav className="section-nav" aria-label="Mục lục báo cáo">
      {steps.map((t, i) => (
        <button
          key={t.id}
          type="button"
          className={t.id === tab ? "active" : undefined}
          aria-current={t.id === tab ? "page" : undefined}
          onClick={() => go(t.id)}
        >
          <span className="section-num">{i + 1}</span>
          <span className="section-title">{t.title}</span>
          {t.id === "overview" && attention.total > 0 && (
            <span className="section-count hot" title="Điểm cần xem lại">
              {attention.total}
            </span>
          )}
          {counts[t.id] !== undefined && <span className="section-count">{counts[t.id]}</span>}
        </button>
      ))}
      <button
        type="button"
        className={`muted-item${tab === "technical" ? " active" : ""}`}
        aria-current={tab === "technical" ? "page" : undefined}
        onClick={() => go("technical")}
      >
        <span className="section-title">Chi tiết kỹ thuật</span>
      </button>
    </nav>
  );
}
