export type Mode = "fixed" | "legacy";

export interface Customer {
  id: string;
  name: string;
  tier: "standard" | "premium";
  marker: string;
  credit_balance: number;
}

export interface ToolCall {
  name: string;
  ok: boolean;
  message: string;
  data: Record<string, unknown>;
}

export interface ChatResponse {
  request_id: string;
  conversation_id: string;
  customer_id: string;
  reply: string;
  served_by: string;
  mode: Mode;
  tool_calls: ToolCall[];
  replayed: boolean;
}

export interface ConsistencyReport {
  ok: boolean;
  violations: Record<string, number>;
  examples: Record<string, string[]>;
  totals: Record<string, number>;
}

const base = (mode: Mode) => (mode === "legacy" ? "/api/v1/legacy" : "/api/v1");

async function request<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, {
    ...init,
    headers: { "Content-Type": "application/json", ...(init?.headers ?? {}) },
  });
  if (!res.ok) {
    const text = await res.text();
    throw new ApiError(res.status, text);
  }
  return (await res.json()) as T;
}

export class ApiError extends Error {
  status: number;
  constructor(status: number, body: string) {
    super(readableError(status, body));
    this.status = status;
  }
}

/** Turns FastAPI error bodies ({"detail": ...}) into a readable sentence. */
function readableError(status: number, body: string): string {
  try {
    const detail = JSON.parse(body)?.detail;
    if (typeof detail === "string") return detail;
    if (Array.isArray(detail) && detail[0]?.msg) return String(detail[0].msg);
  } catch {
    /* not JSON */
  }
  return `HTTP ${status}: ${body.slice(0, 200)}`;
}

export interface TierInfo {
  tone: string;
  max_single_credit: number;
  max_balance: number;
}

export interface AppConfig {
  llm_provider: string;
  llm_model: string;
  legacy_enabled: boolean;
  tiers: Record<string, TierInfo>;
}

export interface LlmSettings {
  provider: "fake" | "openai";
  active_provider: string;
  base_url: string;
  model: string;
  has_key: boolean;
  key_preview: string;
  key_file: string;
  can_edit: boolean;
}

export interface LlmSettingsInput {
  provider: "fake" | "openai";
  api_key?: string;
  base_url?: string;
  model?: string;
  clear_key?: boolean;
}

export const api = {
  config: () => request<AppConfig>("/api/v1/config"),
  health: () => request<{ status: string }>("/api/v1/health"),
  llmSettings: () => request<LlmSettings>("/api/v1/settings/llm"),
  saveLlmSettings: (body: LlmSettingsInput) =>
    request<LlmSettings>("/api/v1/settings/llm", { method: "PUT", body: JSON.stringify(body) }),
  testLlmSettings: (body: LlmSettingsInput) =>
    request<{ ok: boolean; message: string }>("/api/v1/settings/llm/test", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  listCustomers: () => request<Customer[]>("/api/v1/customers"),
  createCustomer: (mode: Mode, name: string, tier: Customer["tier"]) =>
    request<Customer>(`${base(mode)}/customers`, { method: "POST", body: JSON.stringify({ name, tier }) }),
  chat: (
    mode: Mode,
    body: { customer_id: string; conversation_id?: string; message: string; idempotency_key?: string },
  ) => request<ChatResponse>(`${base(mode)}/chat`, { method: "POST", body: JSON.stringify(body) }),
  consistency: (mode: Mode) => request<ConsistencyReport>(`${base(mode)}/consistency`),
};

/** A response leaks if it lacks its own marker or contains anyone else's name/marker. */
export function detectLeak(resp: ChatResponse, me: Customer, everyone: Customer[]): string | null {
  const text = resp.reply + " " + resp.tool_calls.map((t) => t.message).join(" ");
  if (!text.includes(me.marker)) return `own marker missing`;
  for (const other of everyone) {
    if (other.id === me.id) continue;
    if (text.includes(other.marker) || text.includes(other.name)) return `contains ${other.name}'s data`;
  }
  if (resp.customer_id !== me.id) return `response addressed to ${resp.customer_id}`;
  return null;
}

export function percentile(values: number[], p: number): number {
  if (!values.length) return 0;
  const sorted = [...values].sort((a, b) => a - b);
  const idx = Math.min(sorted.length - 1, Math.ceil((p / 100) * sorted.length) - 1);
  return sorted[Math.max(0, idx)];
}
