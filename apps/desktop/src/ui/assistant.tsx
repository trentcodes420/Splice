import { useEffect, useState } from "react";
import { SendHorizontal } from "lucide-react";
import type { Job, Profile } from "../api";

export type Turn = { id: string; role: "user" | "result"; title: string; body: string };

const EXAMPLES = [
  "Cut the dead air and keep the joke.",
  "Tighten the pauses, and leave the setup intact.",
  "Make the captions smaller.",
];

export function Assistant({
  projectId,
  profile,
  quality,
  instruction,
  onInstruction,
  context,
  turns,
  job,
  onSend,
  onEdit,
  onApprove,
  onUndo,
  onRedo,
  onCancel,
}: {
  projectId: string | null;
  profile: Profile | undefined;
  quality: string;
  instruction: string;
  onInstruction: (value: string) => void;
  context: string;
  turns: Turn[];
  job: Job | null;
  onSend: () => void;
  onEdit: () => void;
  onApprove: (remember: boolean) => void;
  onUndo: () => void;
  onRedo: () => void;
  onCancel: () => void;
}) {
  const [open, setOpen] = useState(false);
  const running = job && !["succeeded", "failed", "cancelled", "interrupted"].includes(job.status);
  useEffect(() => setOpen(false), [projectId]);
  return (
    <div className="assistant">
      <div className="assistant-meta">
        <span>{quality} · {profile ? `${profile.name} · ${profile.form || "long"} · v${profile.version}` : "No profile"}</span>
        <span>{context}</span>
      </div>
      <div className="transcript">
        {turns.length === 0 && (
          <div className="examples">
            <p className="muted fine">Replies appear only after the worker returns one. These are example instructions.</p>
            {EXAMPLES.map((example) => (
              <button key={example} type="button" onClick={() => onInstruction(example)}>{example}</button>
            ))}
          </div>
        )}
        {turns.map((turn) => (
          <article key={turn.id} className={turn.role === "user" ? "turn user" : "turn"}>
            <header>{turn.title}</header>
            <p>{turn.body}</p>
          </article>
        ))}
        {job && (
          <div className="job-line">
            <div className="row">
              <strong>{job.kind}</strong>
              <span className="muted">{job.status} · {Math.round((job.progress || 0) * 100)}%</span>
              {running && <button type="button" onClick={onCancel}>Cancel</button>}
            </div>
            <p className="fine">{job.message || "Waiting for the worker."}</p>
            {job.error && <p className="error fine">{job.error}</p>}
          </div>
        )}
      </div>
      <div className="composer">
        <textarea
          value={instruction}
          aria-label="Instruction"
          placeholder="Tell Splice what to change."
          onChange={(event) => onInstruction(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) {
              event.preventDefault();
              if (projectId && instruction.trim()) onSend();
            }
          }}
        />
        <button type="button" className="primary icon" title="Revise" aria-label="Revise" disabled={!projectId || !instruction.trim()} onClick={onSend}>
          <SendHorizontal size={16} />
        </button>
      </div>
      <div className="assistant-actions">
        <button type="button" disabled={!projectId} onClick={onEdit}>Edit</button>
        <button type="button" disabled={!projectId} onClick={() => onApprove(false)}>Approve</button>
        <button type="button" disabled={!projectId} onClick={() => onApprove(true)}>Remember</button>
        <button type="button" disabled={!projectId} onClick={onUndo}>Undo</button>
        <button type="button" disabled={!projectId} onClick={onRedo}>Redo</button>
        <button type="button" className="ghost" onClick={() => setOpen((value) => !value)}>{open ? "Hide diagnostics" : "Diagnostics"}</button>
      </div>
      {open && <p className="muted fine" style={{ padding: "0 12px 12px" }}>A studio edit is kept or undone. Rejection is recorded on a clip, not on this timeline. Premiere export, transitions, and publishing are not implemented. Submit with the arrow or Command-Enter.</p>}
    </div>
  );
}
