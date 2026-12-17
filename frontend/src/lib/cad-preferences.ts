export interface CadApi {
  request<T>(method: string, params?: Record<string, unknown>): Promise<T>;
}

type Preferences = Record<string, unknown>;
type PreferencesReply = Preferences & { apply_enabled: boolean; theme_ids: string[] };

const DEFAULT_THEME = "light";
const THEME_FIELDS = new Set([
  "theme", "theme_day", "theme_night", "custom_themes", "accent", "color_vision", "logo_accent",
  "viewport_theme", "viewport_background", "viewport_background_bottom", "viewport_background_middle",
]);

// ui.prefs returns UI status and temporary approvals alongside preference values.
const SESSION_FIELDS = new Set([
  "apply_enabled", "dark", "dialog", "policy", "stand_up_note", "stand_up_offer",
  "theme_follow", "theme_followed", "theme_follow_error", "theme_ids", "theme_option_defs",
  "theme_option_notices", "theme_option_values", "viewport_dark", "update",
  "agents", "agent_allowed_paths", "agent_always_allow", "agent_permissions", "ai_permissions",
  "network_hosts", "network_locations", "plugin_grants",
]);

function readPreferences(key: string): Preferences {
  try {
    const raw = window.localStorage.getItem(key);
    const saved: unknown = raw && JSON.parse(raw);
    if (saved && typeof saved === "object" && !Array.isArray(saved)) {
      return saved as Preferences;
    }
  } catch {
    // The editor can start with its defaults when browser storage is unavailable.
  }
  return {};
}

export async function connectCadPreferences(
  api: CadApi,
  view: Window,
  userId: number,
  signal: AbortSignal,
  onSaveError: () => void,
) {
  const key = `qcs-cad-preferences:${userId}`;
  const initial = await api.request<PreferencesReply>("ui.prefs", { theme: DEFAULT_THEME }).catch(() => null);
  if (!initial || signal.aborted) return;

  const fields = Object.keys(initial).filter((field) => !SESSION_FIELDS.has(field));
  const saved = readPreferences(key);
  let committed = initial;

  async function restore(values: Preferences) {
    if (signal.aborted || !Object.keys(values).length) return;
    const restored = await api.request<PreferencesReply>("ui.prefs", values).catch(() => null);
    if (restored) committed = restored;
  }

  const savedEntries = fields
    .filter((field) => field !== "theme_options" && Object.hasOwn(saved, field))
    .map((field) => [field, saved[field]] as const);

  // An obsolete option must not prevent a valid theme or its palette from loading.
  await restore(Object.fromEntries(savedEntries.filter(([field]) => THEME_FIELDS.has(field))));
  await restore(Object.fromEntries(savedEntries.filter(([field]) => !THEME_FIELDS.has(field))));

  const options = saved.theme_options;
  if (options && typeof options === "object" && !Array.isArray(options)) {
    for (const [theme, values] of Object.entries(options)) {
      if (committed.theme_ids.includes(theme)) await restore({ theme_options: { [theme]: values } });
    }
  }

  if (signal.aborted) return;

  async function save() {
    const live = await api.request<PreferencesReply>("ui.prefs").catch(() => null);
    // The dialog previews changes live. Apply and OK clear apply_enabled, and Cancel rolls back.
    if (!live || signal.aborted || live.apply_enabled) return;

    const changes = Object.fromEntries(fields
      .filter((field) => JSON.stringify(live[field]) !== JSON.stringify(committed[field]))
      .map((field) => [field, live[field]]));
    if (!Object.keys(changes).length) return;

    try {
      // Merge only this tab's changes so tabs opened earlier do not overwrite other settings.
      window.localStorage.setItem(key, JSON.stringify({ ...readPreferences(key), ...changes }));
      committed = live;
    } catch {
      onSaveError();
    }
  }

  let saving = false;
  let inputPending = false;
  async function saveAfterInput() {
    inputPending = true;
    if (saving) return;

    saving = true;
    try {
      while (inputPending && !signal.aborted) {
        inputPending = false;
        // The first reply can precede the canvas processing the click. Read again on the next editor frame.
        await save();
        if (!signal.aborted) await save();
      }
    } finally {
      saving = false;
    }
  }

  for (const event of ["pointerup", "keyup", "change"]) {
    view.addEventListener(event, saveAfterInput, { capture: true, signal });
  }
}
