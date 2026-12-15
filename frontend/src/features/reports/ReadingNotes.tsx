import { Disclosure, stripEngineMarks } from "../../shared/components/ui";
import { readableReason } from "./explain";
import { readingNotes } from "./plainText";

/** Notes of one machine explanation; a translated engine trace is a single sentence. */
export function machineNotes(raw: string | null | undefined): string[] {
  const reason = readableReason(raw);
  if (!reason) return [];
  return reason === stripEngineMarks(raw ?? "") ? [...new Set(readingNotes(reason))] : [reason];
}

/** What the other parts of the contract said, after the first note already shown. */
export function OtherNotes({ raw }: { raw: string | null | undefined }) {
  const notes = machineNotes(raw).slice(1);
  if (!notes.length) return null;
  return (
    <Disclosure summary={`${notes.length} ghi nhận khác khi đọc từng phần hợp đồng`}>
      <NoteList notes={notes} />
    </Disclosure>
  );
}

export function NoteList({ notes }: { notes: string[] }) {
  if (!notes.length) return null;
  return (
    <ul className="small">
      {notes.map((note) => (
        <li key={note}>{note}</li>
      ))}
    </ul>
  );
}
