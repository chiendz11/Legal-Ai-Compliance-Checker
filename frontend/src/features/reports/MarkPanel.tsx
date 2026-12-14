import { useEffect, useState } from "react";

import { Icon } from "../../shared/components/icons";
import { BUCKET_TEXT } from "./buckets";
import type { ContractMark } from "./contractMarks";
import { useReportNav } from "./nav";
import { requirementIdOf, useReportIndex, useRequirementName } from "./reportIndex";

const FIRST = 3;

/** What the selected passage means, rule by rule, right under the contract. */
export function MarkPanel({
  mark,
  onOpen,
  onClose,
}: {
  mark: ContractMark;
  onOpen: (check: ContractMark["checks"][number]) => void;
  onClose: () => void;
}) {
  const index = useReportIndex();
  const name = useRequirementName();
  const { focus } = useReportNav();
  const [all, setAll] = useState(false);
  useEffect(() => setAll(false), [mark.id]);
  useEffect(() => {
    const close = (event: KeyboardEvent) => event.key === "Escape" && onClose();
    window.addEventListener("keydown", close);
    return () => window.removeEventListener("keydown", close);
  }, [onClose]);
  const rest = mark.checks.length - FIRST;
  return (
    <section className="mark-panel" aria-label="Giải thích đoạn đang chọn" aria-live="polite">
      <header>
        <strong>Đoạn này liên quan đến {mark.checks.length} quy định</strong>
        <button type="button" className="circle-btn" aria-label="Đóng" onClick={onClose}>
          <Icon name="x" />
        </button>
      </header>
      <ul>
        {(all ? mark.checks : mark.checks.slice(0, FIRST)).map((check) => (
          <li
            key={check.key}
            className={focus && [check.requirement, check.criterion, check.citation].includes(focus) ? "on" : undefined}
          >
            <span className="mark-tag">
              <i className={`swatch b-${check.tone}`} />
              {BUCKET_TEXT[check.tone]}
            </span>
            <b>
              {(check.requirement && name(requirementIdOf(index, check.requirement))) ?? check.title}
            </b>
            <p>{check.note}</p>
            {focus && [check.requirement, check.criterion, check.citation].includes(focus) ? (
              <span className="small muted">Đang mở ở báo cáo bên cạnh</span>
            ) : (
              <button type="button" className="link small" onClick={() => onOpen(check)}>
                Xem trong báo cáo
              </button>
            )}
          </li>
        ))}
      </ul>
      {!all && rest > 0 && (
        <button type="button" className="link small" onClick={() => setAll(true)}>
          Xem thêm {rest} quy định
        </button>
      )}
    </section>
  );
}
