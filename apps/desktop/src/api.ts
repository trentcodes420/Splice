export type Session = { base: string; token: string };

export type Probe = {
  duration_ms: number;
  width: number | null;
  height: number | null;
  fps_num: number;
  fps_den: number;
  video_codec: string | null;
  audio_codec: string | null;
  hdr: boolean;
  vfr: boolean;
  sample_rate: number | null;
  channels: number | null;
};

export type Media = {
  id: string;
  project_id: string;
  path: string;
  kind: string;
  name: string;
  probe: Probe;
  proxy_path: string | null;
  proxy_mapping: string | null;
};

export type Project = {
  id: string;
  name: string;
  game_name: string | null;
  // Present on the project-list payload (home screen Recent table);
  // media_bytes is the total size of media files still on disk, or
  // null when the project has media records none of which can be sized.
  created_at?: string;
  updated_at?: string;
  media_count?: number;
  clips_count?: number;
  media_bytes?: number | null;
  settings: { quality?: string; profile_id?: string; caption_scale?: number; preserve_silence?: boolean };
  media?: Media[];
  timeline?: Timeline | null;
  clips?: ShortClip[];
  renders?: Render[];
};

export type ShortClip = {
  id: string;
  project_id: string;
  timeline_id: string;
  media_id: string;
  start_ms: number;
  end_ms: number;
  rank: number;
  status: string;
  platform_id: string;
  title: string | null;
  evidence: { reason?: string; evidence?: string[]; confidence?: number; score?: number; model?: string };
  metadata: { description?: string | null; hashtags?: string[] };
  render_id: string | null;
  timeline: Timeline | null;
};

export type Timeline = {
  revision: number;
  width: number;
  height: number;
  fps_num: number;
  fps_den: number;
  sequence: {
    aspect: string;
    width: number;
    height: number;
    layout?: string;
    keyframes?: { at_ms: number; cx: number; cy: number }[];
    note?: string | null;
  };
  tracks: Track[];
  markers: { id: string; at_ms: number; comment: string }[];
};

export type Track = {
  id: string;
  kind: string;
  name: string;
  hidden: boolean;
  mute: boolean;
  solo: boolean;
  locked: boolean;
  clips: Clip[];
};

export type Clip = {
  id: string;
  media_id?: string | null;
  role?: string;
  text?: string;
  source_in_ms?: number;
  source_out_ms?: number;
  timeline_in_ms: number;
  timeline_out_ms: number;
  effects?: { id: string; type: string; start_ms: number; end_ms: number; scale?: number; factor?: number }[];
  gain_db?: number;
  transform?: { cx?: number; cy?: number; scale?: number };
  style?: { font_size?: number; font_family?: string; color?: string; outline?: number; fade?: boolean; margin_v?: number };
  words?: { text: string; start_ms: number; end_ms: number }[];
};

export type FontFace = {
  id: string;
  family: string;
  style: string;
  path: string;
  // Present on faces the worker merges from the font registry
  // (bundled faces); plain system/user faces may omit them.
  source?: string;
  registry_id?: string;
  registry_family?: string;
  weights?: number | number[];
  styles?: string[];
  variable_axes?: { tag: string; min?: number; max?: number; default?: number }[];
  categories?: string[];
  license_type?: string;
  verification_status?: string;
};

export type FontRegistryEntry = {
  family: string;
  registry_id: string;
  source: string;
  available_as_face: boolean;
  detect_only: boolean;
  verification_status: string;
  license_type: string | null;
  license_file: string | null;
  redistribution_eligible: boolean;
  weights: number[];
  styles: string[];
  variable_axes: { tag: string; min?: number; max?: number; default?: number }[];
  categories: string[];
  languages: string[];
  file_path: string | null;
  version: string | null;
};

export type EndChoice = "upload" | "premiere" | "render";

export type ExportResult = { path: string; format: string; bytes: number };

export type Render = { id: string; path: string; preset: string; label?: string | null; warnings: string[]; probe: Probe | null; created_at: string };

export type Job = {
  id: string;
  kind: string;
  status: string;
  progress: number;
  message: string | null;
  error: string | null;
  result: Record<string, unknown> | null;
};

export type Profile = {
  id: string;
  name: string;
  version: number;
  form?: string;
  description: string;
  genres: string[];
  formats: string[];
  cutting: { dead_air_tolerance_ms: number; median_shot_ms: number | null; source: string; rule?: string | null };
  camera: { zoom_per_minute: number; source: string; note?: string | null };
  captions: { enabled: boolean; source: string };
  audio: { sfx_per_minute: number; measured_lufs: number | null; source: string };
  references: { media_id: string; weight: number; modalities?: Record<string, boolean> }[];
  conflicts: { field: string; existing: number; incoming: number; resolution: string }[];
  confidence?: { notes?: string };
  updated_at?: string;
};

let session: Session | null = null;

export async function connect(): Promise<Session> {
  if (session) return session;
  const tauri = "__TAURI_INTERNALS__" in window;
  if (tauri) {
    const { invoke } = await import("@tauri-apps/api/core");
    const value = await invoke<Session>("worker_session");
    session = { base: value.base.replace(/\/$/, ""), token: value.token };
    return session;
  }
  session = {
    base: (import.meta.env.VITE_SPLICE_URL || "http://127.0.0.1:47321").replace(/\/$/, ""),
    token: import.meta.env.VITE_SPLICE_TOKEN || "",
  };
  return session;
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const current = await connect();
  const headers = new Headers(init.headers);
  headers.set("Authorization", `Bearer ${current.token}`);
  if (init.body && !headers.has("Content-Type")) headers.set("Content-Type", "application/json");
  const response = await fetch(`${current.base}${path}`, { ...init, headers });
  const text = await response.text();
  const payload = text ? JSON.parse(text) : null;
  if (!response.ok) throw new Error(payload?.error || payload?.detail || response.statusText);
  return payload as T;
}

export const api = {
  health: () => request<Record<string, unknown>>("/health"),
  fonts: () => request<FontFace[]>("/fonts"),
  fontRegistry: () => request<FontRegistryEntry[]>("/fonts/registry"),
  exportTimeline: (projectId: string, format: "premiere-xml" | "otio-json") =>
    request<ExportResult>(`/projects/${projectId}/export`, { method: "POST", body: JSON.stringify({ format }) }),
  importFonts: (paths: string[]) => request<FontFace[]>("/fonts", { method: "POST", body: JSON.stringify({ paths }) }),
  fontFileUrl: async (id: string) => {
    const current = await connect();
    return `${current.base}/fonts/${id}/file?access_token=${encodeURIComponent(current.token)}`;
  },
  models: () => request<{
    reachable: boolean;
    installed: { name: string; size: number }[];
    roles: { director: string | null; vision: string | null; reviewer: string | null; reviewer_is_fallback: boolean };
    speech: { installed: boolean; silero: boolean; activity: string };
  }>("/models"),
  projects: () => request<Project[]>("/projects"),
  project: (id: string) => request<Project>(`/projects/${id}`),
  createProject: (name: string, game_name: string) =>
    request<Project>("/projects", { method: "POST", body: JSON.stringify({ name, game_name: game_name || null }) }),
  updateProject: (id: string, patch: Record<string, unknown>) =>
    request<Project>(`/projects/${id}`, { method: "PATCH", body: JSON.stringify(patch) }),
  importMedia: (id: string, paths: string[], kind?: string) =>
    request<Media[]>(`/projects/${id}/import`, { method: "POST", body: JSON.stringify({ paths, kind }) }),
  analyze: (projectId: string, mediaId: string, quality: string) =>
    request<Job>(`/projects/${projectId}/analyze`, { method: "POST", body: JSON.stringify({ media_id: mediaId, quality }) }),
  analysis: (mediaId: string) => request<Record<string, unknown>>(`/media/${mediaId}/analysis`),
  edit: (projectId: string, instruction: string, profileId: string, quality: string) =>
    request<Job>(`/projects/${projectId}/edit`, {
      method: "POST",
      body: JSON.stringify({ instruction, profile_id: profileId, quality }),
    }),
  chat: (projectId: string, message: string, profileId: string, quality: string) =>
    request<Job>(`/projects/${projectId}/chat`, {
      method: "POST",
      body: JSON.stringify({ message, profile_id: profileId, quality }),
    }),
  timeline: (projectId: string) => request<Timeline | null>(`/projects/${projectId}/timeline`),
  operate: (projectId: string, body: Record<string, unknown>) =>
    request<Timeline>(`/projects/${projectId}/operations`, { method: "POST", body: JSON.stringify(body) }),
  undo: (projectId: string) => request<Timeline>(`/projects/${projectId}/undo`, { method: "POST" }),
  redo: (projectId: string) => request<Timeline>(`/projects/${projectId}/redo`, { method: "POST" }),
  render: (projectId: string, preset: string) =>
    request<Job>(`/projects/${projectId}/render`, { method: "POST", body: JSON.stringify({ preset }) }),
  approve: (projectId: string, save_to_profile: boolean) =>
    request<Record<string, unknown>>(`/projects/${projectId}/approve`, {
      method: "POST",
      body: JSON.stringify({ save_to_profile }),
    }),
  profiles: () => request<Profile[]>("/profiles"),
  profile: (id: string) => request<Profile>(`/profiles/${id}`),
  updateProfile: (id: string, patch: Record<string, unknown>) =>
    request<Profile>(`/profiles/${id}`, { method: "PATCH", body: JSON.stringify({ patch }) }),
  duplicateProfile: (id: string) => request<Profile>(`/profiles/${id}/duplicate`, { method: "POST" }),
  deleteProfile: (id: string) => request(`/profiles/${id}`, { method: "DELETE" }),
  rollback: (id: string, version: number) =>
    request<Profile>(`/profiles/${id}/rollback`, { method: "POST", body: JSON.stringify({ version }) }),
  versions: (id: string) => request<{ version: number; reason: string }[]>(`/profiles/${id}/versions`),
  blend: (name: string, items: unknown[]) => request<Profile>("/profiles/blend", { method: "POST", body: JSON.stringify({ name, items }) }),
  profileFromMedia: (name: string, mediaId: string) =>
    request<Profile>("/profiles/from-media", { method: "POST", body: JSON.stringify({ name, media_id: mediaId }) }),
  addReference: (profileId: string, mediaId: string) =>
    request<Profile>(`/profiles/${profileId}/references`, { method: "POST", body: JSON.stringify({ media_id: mediaId, weight: 1 }) }),
  referenceUrl: (url: string, projectId: string | null) =>
    request<Record<string, unknown>>("/references/url", { method: "POST", body: JSON.stringify({ url, project_id: projectId }) }),
  referenceLocal: (projectId: string, path: string) =>
    request<Record<string, unknown>>("/references/local", { method: "POST", body: JSON.stringify({ project_id: projectId, path }) }),
  platforms: () => request<{ id: string; label: string; target_ms: number; max_ms: number }[]>("/platforms"),
  discoverClips: (projectId: string, body: Record<string, unknown>) =>
    request<Job>(`/projects/${projectId}/clips`, { method: "POST", body: JSON.stringify(body) }),
  clips: (projectId: string) => request<ShortClip[]>(`/projects/${projectId}/clips`),
  approveClip: (clipId: string, save_to_profile: boolean) =>
    request<Record<string, unknown>>(`/clips/${clipId}/approve`, { method: "POST", body: JSON.stringify({ save_to_profile }) }),
  rejectClip: (clipId: string, reason: string) =>
    request<Record<string, unknown>>(`/clips/${clipId}/reject`, { method: "POST", body: JSON.stringify({ reason }) }),
  regenerateClip: (clipId: string) => request<ShortClip>(`/clips/${clipId}/regenerate`, { method: "POST" }),
  cropClip: (clipId: string, keyframes: { at_ms: number; cx: number; cy: number }[], layout: string, webcam: Record<string, unknown> | null) =>
    request<ShortClip>(`/clips/${clipId}/crop`, { method: "POST", body: JSON.stringify({ keyframes, layout, webcam }) }),
  renderClip: (clipId: string, preset: string) =>
    request<Job>(`/clips/${clipId}/render`, { method: "POST", body: JSON.stringify({ preset }) }),
  renderClips: (projectId: string, clipIds: string[], preset: string) =>
    request<Job>(`/projects/${projectId}/clips/render`, { method: "POST", body: JSON.stringify({ clip_ids: clipIds, preset }) }),
  preferences: (projectId: string) => request<Record<string, unknown>[]>(`/preferences?project_id=${projectId}`),
  events: (projectId: string) => request<Record<string, unknown>[]>(`/projects/${projectId}/events`),
  performance: (text: string, projectId: string | null) =>
    request<Record<string, unknown>>("/performance", { method: "POST", body: JSON.stringify({ text, project_id: projectId, source: "manual" }) }),
  jobs: (projectId?: string) => request<Job[]>(projectId ? `/jobs?project_id=${projectId}` : "/jobs"),
  job: (id: string) => request<Job>(`/jobs/${id}`),
  cancel: (id: string) => request<Job>(`/jobs/${id}/cancel`, { method: "POST" }),
  retry: (id: string) => request<Job>(`/jobs/${id}/retry`, { method: "POST" }),
  relink: (mediaId: string, path: string) =>
    request<Media>(`/media/${mediaId}/relink`, { method: "POST", body: JSON.stringify({ path }) }),
  fileUrl: async (kind: "media" | "renders", id: string) => {
    const current = await connect();
    return `${current.base}/${kind}/${id}/file?access_token=${encodeURIComponent(current.token)}`;
  },
  posterUrl: async (id: string) => {
    const current = await connect();
    return `${current.base}/media/${id}/poster?access_token=${encodeURIComponent(current.token)}`;
  },
};

export function fpsOf(probe?: { fps_num?: number; fps_den?: number } | null) {
  const num = probe?.fps_num || 0;
  const den = probe?.fps_den || 1;
  if (num <= 0 || den <= 0) return 30;
  return num / den;
}

export function renderRevision(label?: string | null) {
  const match = label?.match(/@(\d+)$/);
  return match ? Number(match[1]) : null;
}

export function fmtTime(ms: number) {
  const sign = ms < 0 ? "-" : "";
  const value = Math.max(0, Math.round(ms));
  const minutes = Math.floor(value / 60000);
  const seconds = Math.floor((value % 60000) / 1000);
  const frames = Math.floor((value % 1000) / 10);
  return `${sign}${minutes}:${String(seconds).padStart(2, "0")}.${String(frames).padStart(2, "0")}`;
}

export function fmtTimecode(ms: number, fps = 30) {
  const rate = Math.max(1, Math.round(fps));
  const total = Math.max(0, Math.round((ms / 1000) * rate));
  const frames = total % rate;
  const secondsTotal = Math.floor(total / rate);
  const seconds = secondsTotal % 60;
  const minutes = Math.floor(secondsTotal / 60) % 60;
  const hours = Math.floor(secondsTotal / 3600);
  return `${String(hours).padStart(2, "0")}:${String(minutes).padStart(2, "0")}:${String(seconds).padStart(2, "0")}:${String(frames).padStart(2, "0")}`;
}
