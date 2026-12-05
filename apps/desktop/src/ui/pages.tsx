import { useEffect, useState } from "react";
import { api, fmtTime, type EndChoice, type Job, type Profile, type Project, type Timeline } from "../api";
import { Monitor } from "./monitor";
import { TimelineView } from "./timeline-view";

export function ClipsPage({
  project,
  profiles,
  quality,
  profileId,
  runJob,
  onRefresh,
  onError,
}: {
  project: Project | null;
  profiles: Profile[];
  quality: string;
  profileId: string;
  runJob: (starter: Promise<Job>) => Promise<Job>;
  onRefresh: () => Promise<void>;
  onError: (message: string) => void;
}) {
  const [count, setCount] = useState(3);
  const [instruction, setInstruction] = useState("Find distinct moments.");
  const [platform, setPlatform] = useState("youtube-shorts");
  const [allowLong, setAllowLong] = useState(false);
  const [allowUpscale, setAllowUpscale] = useState(false);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [cx, setCx] = useState("0.5");
  const [cy, setCy] = useState("0.5");
  const [layout, setLayout] = useState("full");
  const [notes, setNotes] = useState<string[]>([]);
  const [preview, setPreview] = useState("");
  const [playhead, setPlayhead] = useState(0);
  const clips = project?.clips || [];
  const clip = clips.find((item) => item.id === selectedId) || clips[0] || null;
  const duration = clip?.timeline ? Math.max(...clip.timeline.tracks.flatMap((track) => track.clips.map((item) => item.timeline_out_ms)), 0) : 0;

  useEffect(() => {
    if (!clip?.render_id) {
      setPreview("");
      return;
    }
    void api.fileUrl("renders", clip.render_id).then(setPreview);
  }, [clip?.render_id]);

  async function discover() {
    if (!project) return;
    const finished = await runJob(api.discoverClips(project.id, {
      count, instruction, profile_id: profileId, quality, platform_id: platform, allow_long: allowLong, allow_upscale: allowUpscale,
    }));
    setNotes((finished.result?.notes as string[]) || []);
    await onRefresh();
  }

  return (
    <div className="workspace clips-page">
      <div className="clip-list">
        <div className="row tight">
          <input type="number" min={1} max={30} value={count} onChange={(event) => setCount(Number(event.target.value))} />
          <select value={platform} onChange={(event) => setPlatform(event.target.value)}>
            <option value="youtube-shorts">YouTube Shorts</option>
            <option value="reels">Instagram Reels</option>
            <option value="tiktok">TikTok</option>
            <option value="custom">Custom</option>
          </select>
        </div>
        <textarea value={instruction} onChange={(event) => setInstruction(event.target.value)} />
        <div className="row tight">
          <label className="check"><input type="checkbox" checked={allowLong} onChange={(event) => setAllowLong(event.target.checked)} /> Allow a long-form profile</label>
          <label className="check"><input type="checkbox" checked={allowUpscale} onChange={(event) => setAllowUpscale(event.target.checked)} /> Allow upscale</label>
        </div>
        <div className="row tight">
          <button type="button" disabled={!project} onClick={() => void discover().catch((exc: Error) => onError(exc.message))}>Find clips</button>
          <button type="button" disabled={!project} onClick={() => project && void runJob(api.renderClips(project.id, [], "preview")).then(onRefresh).catch((exc: Error) => onError(exc.message))}>Render batch</button>
        </div>
        <p className="muted fine">Profile {profiles.find((item) => item.id === profileId)?.name || profileId}. Fast mode does not call a model.</p>
        {notes.map((note) => <p key={note} className="note tight">{note}</p>)}
        {clips.map((item) => (
          <button key={item.id} type="button" className={clip?.id === item.id ? "bin-item on" : "bin-item"} onClick={() => setSelectedId(item.id)}>
            <strong>#{item.rank} {item.title || `${fmtTime(item.start_ms)}–${fmtTime(item.end_ms)}`}</strong>
            <span className="muted">{item.status} · {item.platform_id} · {item.evidence.model || "measured"}</span>
            <span className="muted">{item.evidence.reason}</span>
          </button>
        ))}
        {clips.length === 0 && <p className="muted">No clips yet.</p>}
      </div>
      <div className="clip-stage">
        {clip ? (
          <>
            <Monitor
              title="Clip"
              src={preview}
              empty="Render this clip to preview it. The frame stays empty until a file exists."
              fps={clip.timeline && clip.timeline.fps_den ? clip.timeline.fps_num / clip.timeline.fps_den : 30}
              aspect={9 / 16}
              playheadMs={playhead}
              onPlayhead={setPlayhead}
              follow
            />
            <p className="muted fine">{clip.timeline ? `${clip.timeline.sequence.width}×${clip.timeline.sequence.height}` : "No timeline"} {clip.timeline?.sequence.note || ""}</p>
            {clip.metadata.description && <p>{clip.metadata.description}</p>}
            <div className="row tight">
              <input value={cx} onChange={(event) => setCx(event.target.value)} />
              <input value={cy} onChange={(event) => setCy(event.target.value)} />
              <select value={layout} onChange={(event) => setLayout(event.target.value)}>
                <option value="full">Full vertical</option>
                <option value="stack">Stacked</option>
              </select>
              <button type="button" onClick={() => void api.cropClip(clip.id, [{ at_ms: 0, cx: Number(cx), cy: Number(cy) }], layout, layout === "stack" ? { region: { cx: Number(cx), cy: Number(cy), rw: 0.45, rh: 0.35 } } : null).then(onRefresh).catch((exc: Error) => onError(exc.message))}>Save crop</button>
            </div>
            <div className="row tight">
              <button type="button" onClick={() => void runJob(api.renderClip(clip.id, "preview")).then(onRefresh).catch((exc: Error) => onError(exc.message))}>Preview</button>
              <button type="button" onClick={() => void api.approveClip(clip.id, false).then(onRefresh).catch((exc: Error) => onError(exc.message))}>Approve</button>
              <button type="button" onClick={() => void api.approveClip(clip.id, true).then(onRefresh).catch((exc: Error) => onError(exc.message))}>Approve and remember</button>
              <button type="button" onClick={() => {
                const reason = window.prompt("Why reject this clip?", "Not this moment.");
                if (!reason) return;
                void api.rejectClip(clip.id, reason).then(onRefresh).catch((exc: Error) => onError(exc.message));
              }}>Reject</button>
              <button type="button" onClick={() => void api.regenerateClip(clip.id).then(onRefresh).catch((exc: Error) => onError(exc.message))}>Regenerate</button>
            </div>
            {clip.timeline && (
              <TimelineView
                timeline={clip.timeline}
                duration={duration}
                media={project?.media || []}
                peaks={{}}
                durations={{}}
                playheadMs={playhead}
                onPlayhead={setPlayhead}
                selected={[]}
                onSelect={() => undefined}
                readOnly
              />
            )}
          </>
        ) : <p className="muted">Find clips from the imported session.</p>}
        <p className="muted fine">Transitions, automatic face or HUD tracking, and publishing are not implemented. Music is added only from a local file.</p>
      </div>
    </div>
  );
}

export function StylesPage({
  project,
  profiles,
  selectedMedia,
  pathText,
  onPath,
  onSelectMedia,
  quality,
  runJob,
  onImported,
  onChange,
  onError,
}: {
  project: Project | null;
  profiles: Profile[];
  selectedMedia: string | null;
  pathText: string;
  onPath: (value: string) => void;
  onSelectMedia: (id: string) => void;
  quality: string;
  runJob: (starter: Promise<Job>) => Promise<Job>;
  onImported: () => Promise<void>;
  onChange: () => Promise<void>;
  onError: (message: string) => void;
}) {
  const [selected, setSelected] = useState<Profile | null>(null);
  const [refUrl, setRefUrl] = useState("");
  const [refResult, setRefResult] = useState<Record<string, unknown> | null>(null);
  const [analysis, setAnalysis] = useState<Record<string, unknown> | null>(null);
  const [versions, setVersions] = useState<{ version: number; reason: string }[]>([]);
  const [name, setName] = useState("Blended style");
  const [cutting, setCutting] = useState(profiles[0]?.id || "");
  const [audio, setAudio] = useState(profiles[1]?.id || profiles[0]?.id || "");

  useEffect(() => {
    if (!selected) return;
    void api.versions(selected.id).then(setVersions).catch((exc: Error) => onError(exc.message));
  }, [selected, onError]);

  return (
    <div className="workspace two">
      <div>
        <h2>Reference</h2>
        <p className="muted">A YouTube, Shorts, Reels, TikTok, or Vimeo link can supply public metadata only. Video and audio are analyzed from a local file. Splice does not download social video.</p>
        <div className="row tight">
          <input value={refUrl} placeholder="https://www.youtube.com/watch?v=…" onChange={(event) => setRefUrl(event.target.value)} />
          <button type="button" onClick={() => void api.referenceUrl(refUrl, project?.id || null).then(setRefResult).catch((exc: Error) => onError(exc.message))}>Fetch metadata</button>
        </div>
        <div className="row tight">
          <input value={pathText} placeholder="Local reference path" onChange={(event) => onPath(event.target.value)} />
          <button type="button" disabled={!project} onClick={() => project && void api.referenceLocal(project.id, pathText.trim()).then(async () => { await onImported(); }).catch((exc: Error) => onError(exc.message))}>Import local</button>
        </div>
        {project?.media?.filter((item) => item.kind === "reference").map((item) => (
          <button key={item.id} type="button" className={selectedMedia === item.id ? "bin-item on" : "bin-item"} onClick={() => onSelectMedia(item.id)}>
            <strong>{item.name}</strong>
            <span className="muted">reference · {fmtTime(item.probe.duration_ms)}</span>
          </button>
        ))}
        {selectedMedia && project && (
          <div className="row tight">
            <button type="button" onClick={() => void runJob(api.analyze(project.id, selectedMedia, quality)).then(() => api.analysis(selectedMedia)).then(setAnalysis).catch((exc: Error) => onError(exc.message))}>Analyze selected</button>
            <button type="button" onClick={() => {
              const profileName = window.prompt("Profile name", "Learned style");
              if (!profileName) return;
              void api.profileFromMedia(profileName, selectedMedia).then(async (profile) => {
                await onChange();
                setSelected(profile);
              }).catch((exc: Error) => onError(exc.message));
            }}>Create profile from analysis</button>
          </div>
        )}
        {refResult && <ModalityReport value={refResult} />}
        {analysis && <Measured analysis={analysis} />}
      </div>
      <div>
        <h2>Style library</h2>
        <div className="stack">
          {profiles.map((profile) => (
            <button key={profile.id} type="button" className="bin-item" onClick={() => setSelected(profile)}>
              <strong>{profile.name}</strong>
              <span className="muted">v{profile.version} · {profile.form || "long"} · dead air {profile.cutting?.dead_air_tolerance_ms ?? "—"} ms</span>
              <span className="muted">zoom {profile.camera?.zoom_per_minute ?? "—"}/min · {profile.cutting?.source || "template"} · {profile.references?.length ?? 0} references</span>
            </button>
          ))}
        </div>
        {selected && (
          <div className="note">
            <h2>{selected.name}</h2>
            <p>{selected.description}</p>
            <p className="muted">{selected.confidence?.notes}</p>
            <p className="muted">{selected.camera?.note}</p>
            {(selected.conflicts ?? []).map((conflict, index) => <p key={index}>Conflict on {conflict.field}: kept {conflict.existing}, incoming {conflict.incoming}. {conflict.resolution}</p>)}
            <div className="row tight">
              <button type="button" onClick={() => void api.duplicateProfile(selected.id).then(onChange).catch((exc: Error) => onError(exc.message))}>Duplicate</button>
              <button type="button" onClick={() => void api.deleteProfile(selected.id).then(onChange).catch((exc: Error) => onError(exc.message))}>Delete</button>
              <button type="button" onClick={() => void api.rollback(selected.id, 1).then(onChange).catch((exc: Error) => onError(exc.message))}>Roll back to v1</button>
            </div>
            <h2>Versions</h2>
            {versions.map((item) => <p key={item.version} className="muted">v{item.version} · {item.reason}</p>)}
          </div>
        )}
        <h2>Blend by category</h2>
        <p className="muted fine">This uses the stored pacing and audio numbers from the profiles you pick. It does not invent a new measurement.</p>
        <div className="row tight">
          <input value={name} onChange={(event) => setName(event.target.value)} />
          <select value={cutting} onChange={(event) => setCutting(event.target.value)}>{profiles.map((profile) => <option key={profile.id} value={profile.id}>{profile.name} pacing</option>)}</select>
          <select value={audio} onChange={(event) => setAudio(event.target.value)}>{profiles.map((profile) => <option key={profile.id} value={profile.id}>{profile.name} audio</option>)}</select>
          <button type="button" onClick={() => void api.blend(name, [{ id: cutting, weights: { cutting: 1 } }, { id: audio, weights: { audio: 1 } }]).then(onChange).catch((exc: Error) => onError(exc.message))}>Blend</button>
        </div>
      </div>
    </div>
  );
}

function Measured({ analysis }: { analysis: Record<string, unknown> }) {
  const cuts = (analysis.cuts_ms as number[]) || [];
  const shots = (analysis.shots_ms as number[]) || [];
  const speech = analysis.speech as { available?: boolean; words?: unknown[] } | undefined;
  const vision = analysis.vision as { notes?: unknown[] } | undefined;
  return (
    <div className="note">
      <p>Cuts {cuts.length} · shots {shots.length} · loudness {analysis.loudness_lufs == null ? "not measured" : `${analysis.loudness_lufs} LUFS`}</p>
      <p className="muted">Speech words: {speech?.available ? (speech.words || []).length : "unavailable"} · vision notes: {(vision?.notes || []).length}</p>
      <p className="muted">Zoom rate is not inferred from frame differences.</p>
    </div>
  );
}

export function ModalityReport({ value }: { value: Record<string, unknown> }) {
  const modalities = (value.modalities as Record<string, boolean>) || {};
  return (
    <div className="note">
      <div>{String(value.note || "")}</div>
      {Object.entries(modalities).map(([key, on]) => <div key={key}>{key}: {on ? "analyzed" : "not analyzed"}</div>)}
      {value.metadata != null && <pre>{JSON.stringify(value.metadata, null, 2)}</pre>}
    </div>
  );
}

export function MemoryPage({ projectId, profiles, onError }: { projectId: string | null; profiles: Profile[]; onError: (message: string) => void }) {
  const [rows, setRows] = useState<Record<string, unknown>[]>([]);
  useEffect(() => {
    if (!projectId) return;
    void api.preferences(projectId).then(setRows).catch((exc: Error) => onError(exc.message));
  }, [projectId, onError]);
  return (
    <div className="workspace">
      <h2>Memory</h2>
      <p className="muted">Short-form and long-form lessons stay separate. One project cannot rewrite a profile.</p>
      {rows.length === 0 && <p className="muted">No stored preferences for this project yet.</p>}
      {rows.map((row) => (
        <div key={String(row.id)} className="bin-item static">
          <strong>{String(row.form || "long")} · {String(row.scope)} · {String(row.key)}</strong>
          <span className="muted">{String(row.detail || "")}</span>
        </div>
      ))}
      <h2>Profile versions</h2>
      {profiles.map((profile) => <p key={profile.id} className="muted">{profile.name} · {profile.form || "long"} · v{profile.version}</p>)}
    </div>
  );
}

export function VisionPage({ projectId, onError }: { projectId: string | null; onError: (message: string) => void }) {
  const [rows, setRows] = useState<Record<string, unknown>[]>([]);
  useEffect(() => {
    if (!projectId) return;
    void api.events(projectId).then(setRows).catch((exc: Error) => onError(exc.message));
  }, [projectId, onError]);
  return (
    <div className="workspace">
      <h2>Vision</h2>
      <p className="muted">Facts come from the detectors. Interpretations are labeled separately. Still frames are not a claim that a model watched the file as video.</p>
      {rows.length === 0 && <p className="muted">No events yet. Analyze or edit the footage first.</p>}
      {rows.map((row) => (
        <div key={String(row.id)} className="bin-item static">
          <strong>{String(row.event_type)} · {fmtTime(Number(row.start_ms))}</strong>
          <span>Fact: {String(row.fact || "")}</span>
          {row.interpretation ? <span className="muted">Interpretation: {String(row.interpretation)}</span> : null}
        </div>
      ))}
    </div>
  );
}

export function EnginePage({
  project,
  models,
  jobs,
  health,
  onRefreshModels,
  onRefreshJobs,
  onOpenRender,
}: {
  project: Project | null;
  models: Awaited<ReturnType<typeof api.models>> | null;
  jobs: Job[];
  health: Record<string, unknown> | null;
  onRefreshModels: () => void;
  onRefreshJobs: () => void;
  onOpenRender: (id: string) => void;
}) {
  return (
    <div className="workspace two">
      <div>
        <h2>Models</h2>
        <button type="button" onClick={onRefreshModels}>Refresh</button>
        {models ? (
          <>
            <p className={models.reachable ? "ok" : "error"}>{models.reachable ? "Ollama is reachable on this machine." : "Ollama is not reachable."}</p>
            <p>Director: {models.roles.director || "not installed"}</p>
            <p>Vision: {models.roles.vision || "not installed"} · still frames, not a video file</p>
            <p>Reviewer: {models.roles.reviewer || "not installed"}{models.roles.reviewer_is_fallback ? " (fallback)" : ""}</p>
            <p>Speech package installed: {models.speech.installed ? "yes" : "no"}. Silero: {models.speech.silero ? "yes" : "no"}. Activity detector: {models.speech.activity}.</p>
            <p className="muted fine">Resident memory, hardware acceleration, and tokens per second are not reported on this screen. Disk size is the Ollama tag size.</p>
            {models.installed.map((item) => <div key={item.name} className="bin-item static"><strong>{item.name}</strong><span className="muted">{(item.size / 1e9).toFixed(1)} GB on disk</span></div>)}
          </>
        ) : <p className="muted">No model report yet.</p>}
        {health && (
          <div className="note">
            <p>FFmpeg: {String(health.ffmpeg || "missing")}</p>
            <p>Data: {String(health.data_dir || "")}</p>
            <p>Free disk: {typeof health.disk_free_bytes === "number" ? `${(health.disk_free_bytes / 1e9).toFixed(1)} GB` : "unknown"}</p>
          </div>
        )}
      </div>
      <div>
        <h2>Jobs and renders</h2>
        <button type="button" onClick={onRefreshJobs}>Refresh</button>
        {jobs.map((item) => (
          <div key={item.id} className="bin-item static">
            <strong>{item.kind}</strong>
            <span className="muted">{item.status} · {Math.round((item.progress || 0) * 100)}%</span>
            <span>{item.message}</span>
            {item.error && <span className="error">{item.error}</span>}
            <span className="row tight">
              {item.status === "running" && <button type="button" onClick={() => void api.cancel(item.id).then(onRefreshJobs)}>Cancel</button>}
              {["failed", "interrupted", "cancelled"].includes(item.status) && <button type="button" onClick={() => void api.retry(item.id).then(onRefreshJobs)}>Retry</button>}
            </span>
          </div>
        ))}
        {(project?.renders || []).map((item) => (
          <div key={item.id} className="bin-item static">
            <strong>{item.preset}</strong>
            <span className="muted">{item.label || item.path}</span>
            <span className="muted">{item.probe ? fmtTime(item.probe.duration_ms) : "no probe"} {item.warnings?.join("; ")}</span>
            <button type="button" onClick={() => onOpenRender(item.id)}>Open in program</button>
          </div>
        ))}
      </div>
    </div>
  );
}

const END_CHOICE_KEY = "splice.endChoice";

function loadEndChoice(): EndChoice {
  try {
    const saved = localStorage.getItem(END_CHOICE_KEY);
    return saved === "upload" || saved === "premiere" || saved === "render" ? saved : "render";
  } catch {
    return "render";
  }
}

export function PublishPage({
  projectId,
  onRenderFinal,
  onError,
}: {
  projectId: string | null;
  onRenderFinal: () => Promise<unknown>;
  onError: (message: string) => void;
}) {
  const [platforms, setPlatforms] = useState<{ id: string; label: string; target_ms: number; max_ms: number }[]>([]);
  const [endChoice, setEndChoice] = useState<EndChoice>(loadEndChoice);
  const [exportPath, setExportPath] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    void api.platforms().then(setPlatforms).catch(() => setPlatforms([]));
  }, []);

  function choose(choice: EndChoice) {
    setEndChoice(choice);
    setExportPath("");
    try {
      localStorage.setItem(END_CHOICE_KEY, choice);
    } catch {
      // The choice then applies to this session only.
    }
  }

  async function runEndChoice() {
    if (endChoice === "upload") return; // Disabled in the UI; guarded here too.
    setBusy(true);
    try {
      if (endChoice === "premiere") {
        if (!projectId) throw new Error("Open a project first.");
        const result = await api.exportTimeline(projectId, "premiere-xml");
        setExportPath(result.path);
      } else {
        await onRenderFinal();
      }
    } catch (exc) {
      onError(exc instanceof Error ? exc.message : "The chosen output failed");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="workspace">
      <h1 className="page-title">Publish</h1>
      <h2>When the edit is done</h2>
      <p className="secondary">Your choice, per project — Splice never picks for you.</p>
      <div className="end-choices" role="radiogroup" aria-label="What happens when the edit is done">
        <label className="end-choice">
          <input type="radio" name="end-choice" value="render" checked={endChoice === "render"} onChange={() => choose("render")} />
          <span>
            <strong>Just render on this Mac</strong>
            <span className="muted">Render the final video to this MacBook and stop. Nothing leaves the machine.</span>
          </span>
        </label>
        <label className="end-choice">
          <input type="radio" name="end-choice" value="premiere" checked={endChoice === "premiere"} onChange={() => choose("premiere")} />
          <span>
            <strong>Export to Premiere</strong>
            <span className="muted">Write a Premiere XML project of the timeline (the worker's export endpoint) next to the project's other exports.</span>
          </span>
        </label>
        <label className="end-choice">
          <input type="radio" name="end-choice" value="upload" checked={endChoice === "upload"} onChange={() => choose("upload")} />
          <span>
            <strong>Upload</strong>
            <span className="muted">Not configured in this build — the worker has no upload route or connected account, so this choice cannot run yet.</span>
          </span>
        </label>
      </div>
      <div className="row tight">
        <button
          type="button"
          className="primary"
          disabled={busy || endChoice === "upload" || !projectId}
          onClick={() => void runEndChoice()}
        >
          {endChoice === "premiere" ? "Export to Premiere" : endChoice === "upload" ? "Upload (not configured)" : "Render final"}
        </button>
        {endChoice === "render" && <span className="muted">Uses the same final render as the Export button in the toolbar.</span>}
      </div>
      {exportPath && <p className="note tight">Premiere project written: {exportPath}</p>}
      <h2>Output presets</h2>
      <p className="muted fine">These durations are the targets Clips uses. They do not publish anywhere.</p>
      {platforms.map((item) => (
        <div key={item.id} className="bin-item static">
          <strong>{item.label}</strong>
          <span className="muted">{item.target_ms / 1000}s target · {item.max_ms / 1000}s maximum</span>
        </div>
      ))}
    </div>
  );
}

export function StoragePage({ health }: { health: Record<string, unknown> | null }) {
  const free = typeof health?.disk_free_bytes === "number" ? `${(Number(health.disk_free_bytes) / 1e9).toFixed(1)} GB free` : "Free space was not reported.";
  return (
    <div className="workspace">
      <h1 className="page-title">Storage</h1>
      <p className="secondary">Cache cleanup is not implemented. This view only shows what the worker reported.</p>
      <div className="note">
        <p>Application data: {String(health?.data_dir || "unknown")}</p>
        <p>{free}</p>
      </div>
      <p className="muted fine">Original media is never deleted from here. A cleanup control will only be offered after it can limit itself to files this app created.</p>
    </div>
  );
}

export function SettingsPage({ health }: { health: Record<string, unknown> | null }) {
  return (
    <div className="workspace">
      <h1 className="page-title">Settings</h1>
      <p className="secondary">Quality and the editing profile are in the toolbar. They are saved on the project when an edit runs.</p>
      <div className="note">
        <p>Data directory: {String(health?.data_dir || "unknown")}</p>
        <p>FFmpeg: {String(health?.ffmpeg || "missing")}</p>
        <p className="muted">Panel sizes are saved in this window. There is no separate settings file yet.</p>
      </div>
    </div>
  );
}

export function timelineDuration(timeline: Timeline | null) {
  if (!timeline) return 0;
  const ends = timeline.tracks.flatMap((track) => track.clips.map((clip) => clip.timeline_out_ms));
  return ends.length ? Math.max(...ends) : 0;
}
