export function inTauri() {
  return typeof window !== "undefined" && "__TAURI_INTERNALS__" in window;
}

export async function choosePaths(directory: boolean): Promise<string[]> {
  if (!inTauri()) return [];
  const { open } = await import("@tauri-apps/plugin-dialog");
  const selected = await open({
    multiple: !directory,
    directory,
    title: directory ? "Import folder" : "Import files",
  });
  if (!selected) return [];
  return Array.isArray(selected) ? selected.map(String) : [String(selected)];
}

export async function listenMenu(handler: (id: string) => void): Promise<() => void> {
  if (!inTauri()) return () => undefined;
  const { listen } = await import("@tauri-apps/api/event");
  const unlisten = await listen<string>("menu-action", (event) => handler(String(event.payload)));
  return () => {
    unlisten();
  };
}

export async function listenDrops(handler: (paths: string[]) => void): Promise<() => void> {
  if (!inTauri()) return () => undefined;
  const { getCurrentWebview } = await import("@tauri-apps/api/webview");
  const unlisten = await getCurrentWebview().onDragDropEvent((event) => {
    if (event.payload.type === "drop") handler(event.payload.paths);
  });
  return () => {
    unlisten();
  };
}
