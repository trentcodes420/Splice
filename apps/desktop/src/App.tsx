import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Brain, Clapperboard, Cpu, Eye, Film, HardDrive, Palette, Plus, Settings, Share2 } from "lucide-react";
import { api, connect, fpsOf, renderRevision, type FontFace, type Job, type Media, type Profile, type Project, type Render, type Timeline } from "./api";
import { Assistant, type Turn } from "./ui/assistant";
import { ClipMixer, MarkerList, MediaInfo, MeterColumn, PanelNote, ToolWell, type EditTool } from "./ui/dock";
import { Inspector } from "./ui/inspector";
import { choosePaths, inTauri, listenDrops, listenMenu } from "./ui/import";
import { MediaBin } from "./ui/media-bin";
import { Monitor, type MonitorHandle } from "./ui/monitor";
import { FontBrowser } from "./ui/font-browser";
import { HomeScreen } from "./ui/home";
import { ClipsPage, EnginePage, MemoryPage, PublishPage, SettingsPage, StoragePage, StylesPage, timelineDuration, VisionPage } from "./ui/pages";
import { EmptyTimeline, TimelineView } from "./ui/timeline-view";
import "./styles.css";

type Workspace = "edit" | "clips" | "styles" | "memory" | "vision" | "publish" | "storage" | "engine" | "settings";
type SourceTab = "source" | "controls" | "mixer" | "metadata";
type ProjectTab = "project" | "browser" | "libraries" | "info" | "effects" | "markers" | "history";
type SideTab = "properties" | "graphics" | "text" | "assistant";

const WORKSPACES: { id: Workspace; label: string; icon: typeof Clapperboard }[] = [
  { id: "edit", label: "Editing", icon: Clapperboard },
  { id: "clips", label: "Clips", icon: Film },
  { id: "styles", label: "Styles", icon: Palette },
  { id: "memory", label: "Memory", icon: Brain },
  { id: "vision", label: "Vision", icon: Eye },
  { id: "publish", label: "Publish", icon: Share2 },
  { id: "storage", label: "Storage", icon: HardDrive },
  { id: "engine", label: "Engine", icon: Cpu },
  { id: "settings", label: "Settings", icon: Settings },
];

export default function App() {
  const [ready, setReady] = useState("Connecting to the local worker");
  const [view, setView] = useState<"home" | "studio">("home");
  const [workspace, setWorkspace] = useState<Workspace>("edit");
  const [projects, setProjects] = useState<Project[]>([]);
  const [project, setProject] = useState<Project | null>(null);
  const [profiles, setProfiles] = useState<Profile[]>([]);
  const [quality, setQuality] = useState("maximum");
  const [profileId, setProfileId] = useState("starter-funny");
  const [pathText, setPathText] = useState("");
  const [instruction, setInstruction] = useState("Cut the dead air and keep the joke.");
  const [binSelection, setBinSelection] = useState<string[]>([]);
  const [sourceUrl, setSourceUrl] = useState("");
  const [programUrl, setProgramUrl] = useState("");
  const [programRender, setProgramRender] = useState<Render | null>(null);
  const [job, setJob] = useState<Job | null>(null);
  const [error, setError] = useState("");
  const [models, setModels] = useState<Awaited<ReturnType<typeof api.models>> | null>(null);
  const [fonts, setFonts] = useState<FontFace[]>([]);
  const [jobs, setJobs] = useState<Job[]>([]);
  const [health, setHealth] = useState<Record<string, unknown> | null>(null);
  const [peaks, setPeaks] = useState<Record<string, number[]>>({});
  const [playheadMs, setPlayheadMs] = useState(0);
  const [selectedClips, setSelectedClips] = useState<string[]>([]);
  const [turns, setTurns] = useState<Turn[]>([]);
  const [sourceMarks, setSourceMarks] = useState<{ inMs: number | null; outMs: number | null }>({ inMs: null, outMs: null });
  const [playing, setPlaying] = useState(false);
  const [editTool, setEditTool] = useState<EditTool>("select");
  const [sourceTab, setSourceTab] = useState<SourceTab>("source");
  const [projectTab, setProjectTab] = useState<ProjectTab>("project");
  const [sideTab, setSideTab] = useState<SideTab>("properties");
  const programTransport = useRef<MonitorHandle | null>(null);
  const setProgramTransport = useCallback((handle: MonitorHandle | null) => {
    programTransport.current = handle;
  }, []);
  const playheadRef = useRef(0);
  playheadRef.current = playheadMs;

  const refresh = useCallback(async (id?: string) => {
    const list = await api.projects();
    setProjects(list);
    const nextId = id || project?.id;
    if (!nextId) return null;
    const full = await api.project(nextId);
    setProject(full);
    setJobs(await api.jobs(nextId));
    return full;
  }, [project?.id]);

  useEffect(() => {
    let stop = false;
    (async () => {
      try {
        await connect();
        for (let attempt = 0; attempt < 40; attempt += 1) {
          try {
            const status = await api.health();
            if (stop) return;
            setHealth(status);
            setProfiles(await api.profiles());
            setProjects(await api.projects());
            setModels(await api.models());
            setFonts(await api.fonts());
            setReady("");
            return;
          } catch {
            await new Promise((resolve) => setTimeout(resolve, 400));
          }
        }
        if (!stop) setReady("The local worker did not answer. Start it from the desktop app or the dev script.");
      } catch (exc) {
        if (!stop) setReady(exc instanceof Error ? exc.message : "Could not connect");
      }
    })();
    return () => {
      stop = true;
    };
  }, []);

  useEffect(() => {
    if (!project) return;
    try {
      const saved = localStorage.getItem(`splice.assistant.${project.id}`);
      setTurns(saved ? JSON.parse(saved) as Turn[] : []);
    } catch {
      setTurns([]);
    }
  }, [project?.id]);

  useEffect(() => {
    if (!project) return;
    localStorage.setItem(`splice.assistant.${project.id}`, JSON.stringify(turns.slice(-40)));
  }, [project?.id, turns]);

  useEffect(() => {
    const ids = (project?.media || []).map((item) => item.id).join(",");
    if (!ids) return;
    let stop = false;
    for (const item of project?.media || []) {
      void api.analysis(item.id).then((document) => {
        if (stop || !Array.isArray(document.waveform)) return;
        setPeaks((current) => ({ ...current, [item.id]: document.waveform as number[] }));
      }).catch(() => undefined);
    }
    return () => {
      stop = true;
    };
  }, [project?.id, project?.media]);

  const remember = useCallback((turn: Turn) => {
    setTurns((current) => [...current, turn].slice(-40));
  }, []);

  const operate = useCallback(async (body: Record<string, unknown>) => {
    if (!project) return;
    const updated = await api.operate(project.id, body);
    await refresh(project.id);
    return updated;
  }, [project, refresh]);

  const runOperate = useCallback(async (body: Record<string, unknown>) => {
    try {
      return await operate(body);
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : "The operation failed");
    }
  }, [operate]);

  const undo = useCallback(async () => {
    if (!project) return;
    await api.undo(project.id);
    await refresh(project.id);
  }, [project, refresh]);

  const redo = useCallback(async () => {
    if (!project) return;
    await api.redo(project.id);
    await refresh(project.id);
  }, [project, refresh]);

  const importPaths = useCallback(async (given: string[], kind?: string) => {
    if (!project) return;
    let paths = given;
    if (!paths.length) {
      if (!inTauri()) {
        setError("This browser session cannot read a file dialog path. Open Advanced and paste the absolute path.");
        return;
      }
      paths = await choosePaths(kind === "folder");
    }
    if (!paths.length) return;
    const imported = await api.importMedia(project.id, paths, kind === "reference" ? "reference" : undefined);
    await refresh(project.id);
    if (imported[0]) {
      setBinSelection([imported[0].id]);
      setSourceUrl(await api.fileUrl("media", imported[0].id));
    }
  }, [project, refresh]);

  useEffect(() => {
    let stop: () => void = () => undefined;
    void listenMenu((id) => {
      if (id === "import-files") void importPaths([]).catch((exc: Error) => setError(exc.message));
      if (id === "import-folder") void importPaths([], "folder").catch((exc: Error) => setError(exc.message));
      if (id === "undo") void undo().catch((exc: Error) => setError(exc.message));
      if (id === "redo") void redo().catch((exc: Error) => setError(exc.message));
    }).then((unlisten) => {
      stop = unlisten;
    });
    return () => stop();
  }, [importPaths, redo, undo]);

  useEffect(() => {
    let stop: () => void = () => undefined;
    void listenDrops((paths) => {
      void importPaths(paths).catch((exc: Error) => setError(exc.message));
    }).then((unlisten) => {
      stop = unlisten;
    });
    return () => stop();
  }, [importPaths]);

  const timeline = project?.timeline || null;
  const duration = useMemo(() => timelineDuration(timeline), [timeline]);
  const sourceMedia = project?.media?.find((item) => item.id === binSelection[binSelection.length - 1]) || null;
  const selectedClip = useMemo(() => findClip(timeline, selectedClips[0]), [timeline, selectedClips]);

  useEffect(() => {
    if (!timeline) return;
    const ids = new Set(timeline.tracks.flatMap((track) => track.clips.map((clip) => clip.id)));
    setSelectedClips((current) => current.filter((id) => ids.has(id)));
    setPlayheadMs((current) => Math.min(current, Math.max(duration, 0)));
  }, [timeline, duration]);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      const tag = (event.target as HTMLElement | null)?.tagName;
      const typing = tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT";
      const meta = event.metaKey || event.ctrlKey;
      if (meta && event.key.toLowerCase() === "z") {
        if (inTauri() || !project) return;
        event.preventDefault();
        void (event.shiftKey ? redo() : undo()).catch((exc: Error) => setError(exc.message));
        return;
      }
      if (typing || workspace !== "edit") return;
      if (event.key === " ") {
        event.preventDefault();
        programTransport.current?.toggle();
      } else if (event.key === "ArrowLeft") {
        event.preventDefault();
        programTransport.current?.step(-1);
      } else if (event.key === "ArrowRight") {
        event.preventDefault();
        programTransport.current?.step(1);
      } else if (event.key.toLowerCase() === "s") {
        const clip = clipAt(timeline, playheadRef.current);
        if (clip) void operate({ type: "SplitClip", start_ms: Math.round(playheadRef.current), params: { clip_id: clip.id }, reason: "Split" }).catch((exc: Error) => setError(exc.message));
      } else if (event.key.toLowerCase() === "m") {
        void operate({ type: "CreateMarker", start_ms: Math.round(playheadRef.current), params: { comment: "Marker" }, reason: "Marker" }).catch((exc: Error) => setError(exc.message));
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [operate, project, redo, timeline, undo, workspace]);

  async function runJob(starter: Promise<Job>) {
    setError("");
    let current = await starter;
    setJob(current);
    while (!["succeeded", "failed", "cancelled", "interrupted"].includes(current.status)) {
      await new Promise((resolve) => setTimeout(resolve, 500));
      current = await api.job(current.id);
      setJob(current);
    }
    if (current.status !== "succeeded") throw new Error(current.error || current.message || current.status);
    return current;
  }

  async function openProject(id: string) {
    const full = await api.project(id);
    setView("studio");
    setProject(full);
    setJobs(await api.jobs(id));
    setProfileId(full.settings.profile_id || "starter-funny");
    setQuality(full.settings.quality || "maximum");
    const render = full.renders?.[0] || null;
    setProgramRender(render);
    setProgramUrl(render ? await api.fileUrl("renders", render.id) : "");
    if (full.media?.[0]) {
      setBinSelection([full.media[0].id]);
      setSourceUrl(await api.fileUrl("media", full.media[0].id));
    } else {
      setBinSelection([]);
      setSourceUrl("");
    }
  }

  async function createProject() {
    const name = window.prompt("Project name", "Untitled session");
    if (!name) return;
    const game = window.prompt("Game name, if you want it recorded. Leave this blank for an unknown game.", "") || "";
    const created = await api.createProject(name, game);
    await refresh(created.id);
    await openProject(created.id);
  }

  async function edit() {
    if (!project) return;
    remember({ id: crypto.randomUUID(), role: "user", title: "Edit", body: instruction });
    await api.updateProject(project.id, { settings: { ...project.settings, quality, profile_id: profileId } });
    const finished = await runJob(api.edit(project.id, instruction, profileId, quality));
    remember({ id: crypto.randomUUID(), role: "result", title: "Edit", body: jobText(finished) });
    await refresh(project.id);
  }

  async function chat() {
    if (!project || !instruction.trim()) return;
    remember({ id: crypto.randomUUID(), role: "user", title: "You", body: instruction });
    const finished = await runJob(api.chat(project.id, instruction, profileId, quality));
    remember({ id: crypto.randomUUID(), role: "result", title: "Revise", body: jobText(finished) });
    await refresh(project.id);
  }

  async function render(preset: string) {
    if (!project) return;
    const finished = await runJob(api.render(project.id, preset));
    const full = await refresh(project.id);
    const id = (finished.result as { id?: string } | null)?.id;
    const match = full?.renders?.find((item) => item.id === id) || full?.renders?.[0] || null;
    if (match) {
      setProgramRender(match);
      setProgramUrl(await api.fileUrl("renders", match.id));
    }
    remember({ id: crypto.randomUUID(), role: "result", title: "Render", body: jobText(finished) });
  }

  async function approve(rememberProfile: boolean) {
    if (!project) return;
    const result = await api.approve(project.id, rememberProfile);
    remember({ id: crypto.randomUUID(), role: "result", title: rememberProfile ? "Approve and remember" : "Approve", body: summarize(result) });
    await refresh(project.id);
  }

  async function applySourceMarks() {
    if (!timeline || !sourceMedia || sourceMarks.inMs == null || sourceMarks.outMs == null) return;
    const clip = timeline.tracks.find((track) => track.kind === "video")?.clips.find((item) => selectedClips.includes(item.id) && item.media_id === sourceMedia.id);
    if (!clip || clip.source_in_ms == null || clip.source_out_ms == null) {
      setError("Select a timeline clip from the source file before trimming to the marks.");
      return;
    }
    const inMs = sourceMarks.inMs;
    const outMs = sourceMarks.outMs;
    if (inMs < 0 || outMs > sourceMedia.probe.duration_ms) {
      setError("The marks are outside the source file.");
      return;
    }
    const timelineIn = clip.timeline_in_ms + (inMs - clip.source_in_ms);
    const timelineOut = clip.timeline_out_ms - (clip.source_out_ms - outMs);
    await operate({
      type: "TrimClip",
      start_ms: timelineIn,
      end_ms: timelineOut,
      params: { clip_id: clip.id, timeline_in_ms: timelineIn, timeline_out_ms: timelineOut },
      reason: "Trim to source marks",
    });
  }

  const stale = programNote(timeline, programRender, duration);
  const profile = profiles.find((item) => item.id === profileId);
  const durations = Object.fromEntries((project?.media || []).map((item) => [item.id, item.probe.duration_ms || 1]));

  if (ready) {
    return <div className="workspace center-note"><h1 className="brand">splice.</h1><p>{ready}</p></div>;
  }

  const importFootage = (kind?: string) => void importPaths([], kind).catch((exc: Error) => setError(exc.message));
  const emptyProgram: ReactNode = project?.media?.length ? (
    <div className="empty-stage">
      <h2>No current picture</h2>
      <p className="secondary">Render a preview to see this sequence. An older export is not shown as the current picture.</p>
      <button type="button" disabled={!project} onClick={() => void render("preview").catch((exc: Error) => setError(exc.message))}>Render preview</button>
    </div>
  ) : project ? (
    <div className="empty-stage">
      <h2>Import footage</h2>
      <p className="secondary">Drop a file on the media panel, or import from here. Original files stay where they are.</p>
      <div className="row" style={{ justifyContent: "center" }}>
        <button type="button" className="primary" onClick={() => importFootage()}>Import footage</button>
        <button type="button" onClick={() => importFootage("reference")}>Import reference</button>
      </div>
      {!inTauri() && <p className="muted fine">This browser session cannot open a file dialog. Use Advanced in the media panel and paste a path.</p>}
    </div>
  ) : (
    <div className="empty-stage">
      <h2>Start a project</h2>
      <p className="secondary">A project holds the footage, the sequence, and the renders. Original files stay where they are.</p>
      <button type="button" className="primary" onClick={() => void createProject().catch((exc: Error) => setError(exc.message))}>New project</button>
    </div>
  );

  if (view === "home") {
    return (
      <div className="app home-app">
        <HomeScreen
          projects={projects}
          profiles={profiles}
          health={health}
          onOpen={(id) => void openProject(id).catch((exc: Error) => setError(exc.message))}
          onCreate={() => void createProject().catch((exc: Error) => setError(exc.message))}
          onBrowseStyles={() => {
            setView("studio");
            setWorkspace("styles");
          }}
        />
        <footer className="status">
          <span>{projects.length ? `${projects.length} project${projects.length === 1 ? "" : "s"}` : "No projects"}</span>
          <span>{project ? `Last open: ${project.name}` : "Home"}</span>
          {error && <span className="error">{error}</span>}
        </footer>
      </div>
    );
  }

  return (
    <div className="app">
      <header className="top">
        <button type="button" className="brand brand-button" title="Home" onClick={() => setView("home")}>splice.</button>
        <select aria-label="Project" value={project?.id || ""} onChange={(event) => event.target.value && void openProject(event.target.value).catch((exc: Error) => setError(exc.message))}>
          {!project && <option value="">No project</option>}
          {projects.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
        </select>
        <button type="button" className="icon" title="New project" aria-label="New project" onClick={() => void createProject().catch((exc: Error) => setError(exc.message))}><Plus size={16} /></button>
        <nav className="nav">
          {WORKSPACES.map((item) => {
            const Icon = item.icon;
            return (
              <button key={item.id} type="button" className={workspace === item.id ? "active" : ""} title={item.label} onClick={() => setWorkspace(item.id)}>
                <Icon size={15} />
                <span>{item.label}</span>
              </button>
            );
          })}
        </nav>
        <div className="grow" />
        <select aria-label="Quality" value={quality} onChange={(event) => setQuality(event.target.value)}>
          <option value="fast">Fast</option>
          <option value="professional">Professional</option>
          <option value="maximum">Maximum</option>
        </select>
        <select aria-label="Editing profile" value={profileId} onChange={(event) => setProfileId(event.target.value)}>
          {profiles.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
        </select>
        <button type="button" className="primary" disabled={!project || !timeline} onClick={() => void render("final").catch((exc: Error) => setError(exc.message))}>Export</button>
      </header>
      <div className="shell">
        {workspace === "edit" && (
          <div className="studio">
            <div className="monitor-row">
              <section className="dock">
                <div className="dock-tabs" role="tablist" aria-label="Source panels">
                  {([
                    ["source", "Source"],
                    ["controls", "Effect Controls"],
                    ["mixer", "Audio Clip Mixer"],
                    ["metadata", "Metadata"],
                  ] as [SourceTab, string][]).map(([id, label]) => (
                    <button key={id} type="button" role="tab" aria-selected={sourceTab === id} className={sourceTab === id ? "active" : ""} onClick={() => setSourceTab(id)}>{label}</button>
                  ))}
                </div>
                <div className="dock-body">
                  {sourceTab === "source" && (
                    <Monitor
                      title="Source"
                      src={sourceUrl}
                      empty="Select a file in the project panel."
                      fps={fpsOf(sourceMedia?.probe)}
                      aspect={aspectOf(sourceMedia)}
                      marks={sourceMarks}
                      onMarks={setSourceMarks}
                      markAction="Trim clip to marks"
                      onMarkAction={() => void applySourceMarks().catch((exc: Error) => setError(exc.message))}
                    />
                  )}
                  {sourceTab === "controls" && (
                    <div className="dock-scroll">
                      <Inspector timeline={timeline} selected={selectedClips} section="clip" onOperate={runOperate} />
                      <Inspector timeline={timeline} selected={selectedClips} section="effects" onOperate={runOperate} />
                    </div>
                  )}
                  {sourceTab === "mixer" && <ClipMixer timeline={timeline} selected={selectedClips} onOperate={runOperate} />}
                  {sourceTab === "metadata" && <MediaInfo media={sourceMedia} />}
                </div>
              </section>
              <section className="dock program-dock">
                <div className="dock-tabs"><span className="dock-label">Program</span></div>
                <div className="dock-body">
                  <Monitor
                    title="Program"
                    src={programUrl}
                    empty={emptyProgram}
                    fps={timeline ? fpsOf({ fps_num: timeline.fps_num, fps_den: timeline.fps_den }) : 30}
                    aspect={timeline ? timeline.sequence.width / Math.max(timeline.sequence.height, 1) : 16 / 9}
                    playheadMs={playheadMs}
                    onPlayhead={setPlayheadMs}
                    follow
                    stale={stale}
                    onReady={setProgramTransport}
                    onPlaying={setPlaying}
                  />
                </div>
              </section>
              <section className="dock">
                <div className="dock-tabs" role="tablist" aria-label="Properties">
                  {([
                    ["properties", "Properties"],
                    ["graphics", "Graphics"],
                    ["text", "Text"],
                    ["assistant", "Assistant"],
                  ] as [SideTab, string][]).map(([id, label]) => (
                    <button key={id} type="button" role="tab" aria-selected={sideTab === id} className={sideTab === id ? "active" : ""} onClick={() => setSideTab(id)}>{label}</button>
                  ))}
                </div>
                <div className="dock-body">
                  {sideTab === "properties" && <div className="dock-scroll"><Inspector timeline={timeline} selected={selectedClips} section="clip" onOperate={runOperate} /></div>}
                  {sideTab === "graphics" && <PanelNote title="Graphics" body="Essential graphics are not implemented." />}
                  {sideTab === "text" && (
                    <div className="dock-scroll text-dock">
                      {selectedClip?.track.kind === "captions"
                        ? <Inspector timeline={timeline} selected={selectedClips} section="clip" onOperate={runOperate} />
                        : <p className="muted fine">Titles are not implemented. Select a caption clip to edit its text.</p>}
                      <FontBrowser
                        clip={selectedClip?.track.kind === "captions" ? selectedClip.clip : null}
                        fonts={fonts}
                        onOperate={runOperate}
                        onImported={setFonts}
                      />
                    </div>
                  )}
                  {sideTab === "assistant" && (
                    <Assistant
                      projectId={project?.id || null}
                      profile={profile}
                      quality={quality}
                      instruction={instruction}
                      onInstruction={setInstruction}
                      context={selectedClip ? `${selectedClip.track.name} · ${selectedClip.clip.id.slice(0, 8)}` : timeline ? `Revision ${timeline.revision}` : "No sequence"}
                      turns={turns}
                      job={job}
                      onSend={() => void chat().catch((exc: Error) => setError(exc.message))}
                      onEdit={() => void edit().catch((exc: Error) => setError(exc.message))}
                      onApprove={(rememberProfile) => void approve(rememberProfile).catch((exc: Error) => setError(exc.message))}
                      onUndo={() => void undo().catch((exc: Error) => setError(exc.message))}
                      onRedo={() => void redo().catch((exc: Error) => setError(exc.message))}
                      onCancel={() => job && void api.cancel(job.id).then(setJob).catch((exc: Error) => setError(exc.message))}
                    />
                  )}
                </div>
              </section>
            </div>
            <div className="edit-row">
              <section className="dock">
                <div className="dock-tabs" role="tablist" aria-label="Project panels">
                  {([
                    ["project", "Project"],
                    ["browser", "Media Browser"],
                    ["libraries", "Libraries"],
                    ["info", "Info"],
                    ["effects", "Effects"],
                    ["markers", "Markers"],
                    ["history", "History"],
                  ] as [ProjectTab, string][]).map(([id, label]) => (
                    <button key={id} type="button" role="tab" aria-selected={projectTab === id} className={projectTab === id ? "active" : ""} onClick={() => setProjectTab(id)}>{label}</button>
                  ))}
                </div>
                <div className="dock-body">
                  {projectTab === "project" && (
                    <MediaBin
                      items={project?.media || []}
                      selected={binSelection}
                      peaks={peaks}
                      onSelect={(ids) => {
                        setBinSelection(ids);
                        const id = ids[ids.length - 1];
                        if (id) void api.fileUrl("media", id).then(setSourceUrl);
                      }}
                      onImport={(paths, kind) => void importPaths(paths, kind).catch((exc: Error) => setError(exc.message))}
                      onAnalyze={(media) => {
                        if (!project) return;
                        void runJob(api.analyze(project.id, media.id, quality)).then(() => api.analysis(media.id)).then((document) => {
                          if (Array.isArray(document.waveform)) setPeaks((current) => ({ ...current, [media.id]: document.waveform as number[] }));
                          remember({ id: crypto.randomUUID(), role: "result", title: "Analyze", body: `${media.name}: ${((document.cuts_ms as number[]) || []).length} cuts.` });
                        }).catch((exc: Error) => setError(exc.message));
                      }}
                      onRelink={(media, path) => void api.relink(media.id, path).then(() => project && refresh(project.id)).catch((exc: Error) => setError(exc.message))}
                      onDropPaths={(paths) => {
                        if (!paths.length) setError("This browser session cannot read a dropped file's path. Open Advanced and paste the absolute path.");
                        else void importPaths(paths).catch((exc: Error) => setError(exc.message));
                      }}
                    />
                  )}
                  {projectTab === "browser" && <PanelNote title="Media Browser" body="Browsing a disk from this panel is not implemented. Import in the Project panel. Original files stay where they are." />}
                  {projectTab === "libraries" && <PanelNote title="Libraries" body="Libraries are not implemented." />}
                  {projectTab === "info" && <MediaInfo media={sourceMedia} />}
                  {projectTab === "effects" && (
                    <div className="dock-scroll">
                      <PanelNote title="Effects" body="An effect browser is not implemented. Flash, shake, speed, color, and vignette are stored when an edit adds them. Transitions are not implemented." />
                      <Inspector timeline={timeline} selected={selectedClips} section="effects" onOperate={runOperate} />
                    </div>
                  )}
                  {projectTab === "markers" && <MarkerList timeline={timeline} />}
                  {projectTab === "history" && <PanelNote title="History" body="A history list is not implemented. Undo and redo stay available from the assistant and the Edit menu." />}
                </div>
              </section>
              <ToolWell tool={editTool} onTool={setEditTool} />
              <section className="dock timeline-dock">
                <div className="dock-tabs">
                  <span className="dock-label">Timeline</span>
                  <button type="button" disabled={!project || !timeline} onClick={() => void render("preview").catch((exc: Error) => setError(exc.message))}>Render preview</button>
                </div>
                <div className="dock-body">
                  {timeline ? (
                    <TimelineView
                      timeline={timeline}
                      duration={duration}
                      media={project?.media || []}
                      peaks={peaks}
                      durations={durations}
                      playheadMs={playheadMs}
                      onPlayhead={setPlayheadMs}
                      selected={selectedClips}
                      onSelect={setSelectedClips}
                      onOperate={runOperate}
                      playing={playing}
                      tool={editTool}
                    />
                  ) : <EmptyTimeline />}
                </div>
              </section>
              <MeterColumn />
            </div>
          </div>
        )}
        {workspace === "clips" && (
          <ClipsPage project={project} profiles={profiles} quality={quality} profileId={profileId} runJob={runJob} onRefresh={async () => { if (project) await refresh(project.id); }} onError={setError} />
        )}
        {workspace === "styles" && (
          <StylesPage
            project={project}
            profiles={profiles}
            selectedMedia={binSelection[0] || null}
            pathText={pathText}
            onPath={setPathText}
            onSelectMedia={(id) => { setBinSelection([id]); }}
            quality={quality}
            runJob={runJob}
            onImported={async () => { if (project) await refresh(project.id); }}
            onChange={async () => setProfiles(await api.profiles())}
            onError={setError}
          />
        )}
        {workspace === "memory" && <MemoryPage projectId={project?.id || null} profiles={profiles} onError={setError} />}
        {workspace === "vision" && <VisionPage projectId={project?.id || null} onError={setError} />}
        {workspace === "publish" && (
          <PublishPage
            projectId={project?.id || null}
            onRenderFinal={() => render("final")}
            onError={setError}
          />
        )}
        {workspace === "storage" && <StoragePage health={health} />}
        {workspace === "settings" && <SettingsPage health={health} />}
        {workspace === "engine" && (
          <EnginePage
            project={project}
            models={models}
            jobs={jobs}
            health={health}
            onRefreshModels={() => void api.models().then(setModels)}
            onRefreshJobs={() => void api.jobs(project?.id).then(setJobs)}
            onOpenRender={(id) => {
              const match = project?.renders?.find((item) => item.id === id) || null;
              setProgramRender(match);
              void api.fileUrl("renders", id).then((url) => {
                setProgramUrl(url);
                setWorkspace("edit");
              });
            }}
          />
        )}
      </div>
      <footer className="status">
        <span>{job ? `${job.kind}: ${job.message || job.status}` : "Idle"}</span>
        <div className="bar"><span style={{ width: `${Math.round((job?.progress || 0) * 100)}%` }} /></div>
        <span>{project ? project.name : "No project"}</span>
        {timeline && <span>rev {timeline.revision}</span>}
        {error && <span className="error">{error}</span>}
      </footer>
    </div>
  );
}

function jobText(finished: Job) {
  const result = finished.result || {};
  const lines: string[] = [];
  if (typeof result.message === "string" && result.message) lines.push(result.message);
  if (Array.isArray(result.notes)) lines.push(...result.notes.map(String).filter(Boolean));
  if (typeof result.revision === "number") lines.push(`Timeline revision ${result.revision}.`);
  if (!lines.length) lines.push(finished.message || finished.status);
  return lines.join("\n");
}

function summarize(result: Record<string, unknown>) {
  const lines = Object.entries(result).map(([key, value]) => `${key}: ${typeof value === "string" ? value : JSON.stringify(value)}`);
  return lines.join("\n") || "The worker returned an empty approval record.";
}

function programNote(timeline: Timeline | null, render: Render | null, duration: number) {
  if (!timeline || !render) return null;
  const stored = renderRevision(render.label);
  if (stored != null && stored !== timeline.revision) return "This picture is from a previous export.";
  const frame = 1000 / Math.max(fpsOf({ fps_num: timeline.fps_num, fps_den: timeline.fps_den }), 1);
  if (render.probe && Math.abs(render.probe.duration_ms - duration) > frame + 80) return "This picture is from a previous export.";
  return null;
}

function aspectOf(media: Media | null) {
  const width = media?.probe.width || 16;
  const height = media?.probe.height || 9;
  return width / Math.max(height, 1);
}

function clipAt(timeline: Timeline | null, ms: number) {
  return timeline?.tracks.flatMap((track) => track.clips).find((clip) => clip.timeline_in_ms < ms && ms < clip.timeline_out_ms);
}

function findClip(timeline: Timeline | null, id?: string) {
  if (!timeline || !id) return null;
  for (const track of timeline.tracks) {
    const clip = track.clips.find((item) => item.id === id);
    if (clip) return { track, clip };
  }
  return null;
}
