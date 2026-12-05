import { useRef, useState } from "react";
import { ChevronUp, Clapperboard, FolderOpen, Home as HomeIcon, Palette, Plus } from "lucide-react";
import type { Profile, Project } from "../api";

/**
 * Premiere-style start screen: the app's initial view before a project
 * is opened. Everything rendered here comes from the worker's real
 * project list — the Recent table's size column is the project's total
 * media bytes on disk (labelled "Media size"), not a project-file size,
 * because Splice projects live in the worker database, not in files.
 */

const HIDE_KEY = "splice.home.hideSuggestions";

export function relativeTime(iso?: string): string {
  if (!iso) return "";
  const then = Date.parse(iso);
  if (Number.isNaN(then)) return "";
  const seconds = Math.max(0, Math.floor((Date.now() - then) / 1000));
  if (seconds < 60) return "just now";
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes} minute${minutes === 1 ? "" : "s"} ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours} hour${hours === 1 ? "" : "s"} ago`;
  const days = Math.floor(hours / 24);
  if (days < 30) return `${days} day${days === 1 ? "" : "s"} ago`;
  const months = Math.floor(days / 30);
  if (months < 12) return `${months} month${months === 1 ? "" : "s"} ago`;
  const years = Math.floor(months / 12);
  return `${years} year${years === 1 ? "" : "s"} ago`;
}

export function fmtBytes(bytes?: number | null): string {
  if (bytes == null) return "—";
  if (bytes <= 0) return "0 KB";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let value = bytes;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  return `${value >= 100 || unit === 0 ? Math.round(value) : value.toFixed(1)} ${units[unit]}`;
}

function projectType(project: Project): string {
  const clips = project.clips_count || 0;
  if (clips > 0) return `Studio + ${clips} clip${clips === 1 ? "" : "s"}`;
  return "Project";
}

export function HomeScreen({
  projects,
  profiles,
  health,
  onOpen,
  onCreate,
  onBrowseStyles,
}: {
  projects: Project[];
  profiles: Profile[];
  health: Record<string, unknown> | null;
  onOpen: (id: string) => void;
  onCreate: () => void;
  onBrowseStyles: () => void;
}) {
  const [hideSuggestions, setHideSuggestions] = useState(() => {
    try {
      return localStorage.getItem(HIDE_KEY) === "1";
    } catch {
      return false;
    }
  });
  const recentRef = useRef<HTMLElement | null>(null);
  const recentHeadingRef = useRef<HTMLHeadingElement | null>(null);

  const toggleSuggestions = () => {
    setHideSuggestions((current) => {
      try {
        localStorage.setItem(HIDE_KEY, current ? "0" : "1");
      } catch {
        /* storage unavailable; the toggle still works for this session */
      }
      return !current;
    });
  };

  const focusRecent = () => {
    recentRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
    recentHeadingRef.current?.focus();
  };

  const dataDir = typeof health?.data_dir === "string" ? health.data_dir : null;
  const inboxPath = dataDir ? `${dataDir}/Inbox` : null;
  const latest = projects[0] || null;

  return (
    <div className="home">
      <aside className="home-rail">
        <div className="brand home-brand">splice.</div>
        <button type="button" className="primary home-new" onClick={onCreate}>
          <Plus size={15} /> New Project
        </button>
        <button type="button" className="home-open" onClick={focusRecent}>
          <FolderOpen size={15} /> Open Project
        </button>
        <nav className="home-nav" aria-label="Home">
          <button type="button" className="active" aria-current="page">
            <HomeIcon size={15} /> Home
          </button>
          <button type="button" onClick={onBrowseStyles}>
            <Palette size={15} /> Styles
          </button>
        </nav>
        <p className="muted fine home-rail-note">Projects live in Splice — open one from Recent, or start a new one.</p>
      </aside>

      <main className="home-main">
        <div className="home-head">
          <h1>Welcome to Splice, Scorchy</h1>
          <button type="button" className="ghost home-hide" onClick={toggleSuggestions} aria-expanded={!hideSuggestions}>
            <ChevronUp size={14} className={hideSuggestions ? "flip" : ""} /> {hideSuggestions ? "Show suggestions" : "Hide suggestions"}
          </button>
        </div>

        {!hideSuggestions && (
          <div className="home-cards">
            <article className="home-card">
              <h2>Drop footage in the Inbox</h2>
              <p className="secondary">
                Files dropped in the watch folder are imported and analysed automatically — no import dialog, no setup.
              </p>
              {inboxPath && <p className="home-path" title={inboxPath}>{inboxPath}</p>}
            </article>
            <article className="home-card">
              <h2>Start from a style profile</h2>
              <p className="secondary">
                {profiles.length
                  ? `${profiles.length} style profile${profiles.length === 1 ? "" : "s"} on this machine — starter styles plus anything Splice has learned from your edits.`
                  : "Starter styles plus anything Splice learns from your edits, saved and reusable."}
              </p>
              <button type="button" onClick={onBrowseStyles}>Browse style profiles</button>
            </article>
            <article className="home-card">
              <h2>{latest ? "Pick up where you left off" : "Your first project"}</h2>
              {latest ? (
                <>
                  <p className="secondary">
                    <strong>{latest.name}</strong>
                    {latest.updated_at ? ` — updated ${relativeTime(latest.updated_at)}` : ""}
                  </p>
                  <button type="button" onClick={() => onOpen(latest.id)}>
                    <Clapperboard size={14} /> Open {latest.name}
                  </button>
                </>
              ) : (
                <>
                  <p className="secondary">A project holds the footage, the sequence, and the renders. Original files stay where they are.</p>
                  <button type="button" className="primary" onClick={onCreate}>New project</button>
                </>
              )}
            </article>
          </div>
        )}

        <section className="home-recent" ref={recentRef} aria-label="Recent projects">
          <h2 ref={recentHeadingRef} tabIndex={-1} className="home-recent-title">Recent</h2>
          {projects.length === 0 ? (
            <div className="home-empty">
              <p><strong>No projects yet</strong></p>
              <p className="secondary">Create your first project to start editing — or drop footage in the Inbox and let Splice set one up.</p>
              <button type="button" className="primary" onClick={onCreate}>Create your first project</button>
            </div>
          ) : (
            <table className="home-table">
              <thead>
                <tr>
                  <th scope="col">Name</th>
                  <th scope="col">Type</th>
                  <th scope="col">Recent</th>
                  <th scope="col" className="num">Media size</th>
                </tr>
              </thead>
              <tbody>
                {projects.map((project) => (
                  <tr
                    key={project.id}
                    className="home-row"
                    tabIndex={0}
                    onClick={() => onOpen(project.id)}
                    onKeyDown={(event) => {
                      if (event.key === "Enter" || event.key === " ") {
                        event.preventDefault();
                        onOpen(project.id);
                      }
                    }}
                  >
                    <td>
                      <span className="home-name">{project.name}</span>
                      {project.game_name && <span className="home-game">{project.game_name}</span>}
                    </td>
                    <td>{projectType(project)}</td>
                    <td title={project.updated_at ? new Date(project.updated_at).toLocaleString() : undefined}>
                      {relativeTime(project.updated_at)}
                    </td>
                    <td className="num">{fmtBytes(project.media_bytes)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </section>
      </main>
    </div>
  );
}
