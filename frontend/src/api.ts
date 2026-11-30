// Фронтенд не работает с токенами: все запросы идут на тот же origin,
// браузер сам прикладывает HttpOnly cookie сессии, выданную bionicpro-auth.

export interface SessionUser {
  sub: string;
  username: string | null;
  email: string | null;
  name: string | null;
  roles: string[];
  identity_provider: string | null;
}

const withSession: RequestInit = { credentials: 'include', cache: 'no-store' };

export async function fetchSession(): Promise<SessionUser | null> {
  const response = await fetch('/auth/session', withSession);
  if (response.status === 401) {
    return null;
  }
  if (!response.ok) {
    throw new Error(`Session check failed: ${response.status}`);
  }
  const body = await response.json();
  return body.user as SessionUser;
}

export function login(identityProvider?: string): void {
  const query = identityProvider ? `?idp=${encodeURIComponent(identityProvider)}` : '';
  window.location.assign(`/auth/login${query}`);
}

export async function logout(): Promise<void> {
  await fetch('/auth/logout', { ...withSession, method: 'POST' });
}

export async function apiGet(path: string): Promise<Response> {
  return fetch(`/api${path}`, withSession);
}

export interface ReportPeriod {
  from: string | null;
  to: string | null;
}

export interface ReportDay {
  date: string;
  events_count: number;
  movement_counts: Record<string, number>;
  avg_response_ms: number;
  p95_response_ms: number;
  max_response_ms: number;
  slow_events_count: number;
  errors_count: number;
  avg_myo_amplitude_uv: number;
  min_battery_level: number;
  avg_battery_level: number;
}

export interface ProsthesisReport {
  serial_number: string;
  model: string;
  summary: {
    days_with_data: number;
    events_count: number;
    movement_counts: Record<string, number>;
    avg_response_ms: number | null;
    max_p95_response_ms: number;
    max_response_ms: number;
    slow_events_count: number;
    slow_events_share: number | null;
    errors_count: number;
    min_battery_level: number;
  };
  days: ReportDay[];
}

export interface Report {
  username: string;
  customer_name: string | null;
  generated_at: string;
  period: ReportPeriod;
  requested_period: ReportPeriod;
  processed_period: ReportPeriod;
  complete: boolean;
  slow_response_threshold_ms: number;
  prostheses: ProsthesisReport[];
}

// Ответ reports-api: подписанная ссылка на готовый отчет в CDN и сведения о периоде.
export interface ReportLink {
  url: string;
  expires_at: string;
  period: ReportPeriod;
  requested_period: ReportPeriod;
  processed_period: ReportPeriod;
  complete: boolean;
  data_version: string;
  cached: boolean;
}

export type ReportResult =
  | { kind: 'ok'; report: Report; link: ReportLink }
  | { kind: 'unauthenticated' }
  | { kind: 'error'; status: number; message: string; processed?: ReportPeriod };

// Отчет готовит reports-api: пользователь определяется по сессии на сервере, поэтому
// логин в запрос не передается. В ответе - ссылка на отчет в CDN, сам отчет загружается
// по ней. Ссылка подписана и действует ограниченное время, cookie на CDN не отправляются.
export async function fetchReport(from?: string, to?: string): Promise<ReportResult> {
  const params = new URLSearchParams();
  if (from) {
    params.set('from', from);
  }
  if (to) {
    params.set('to', to);
  }
  const query = params.toString();
  const response = await apiGet(`/reports${query ? `?${query}` : ''}`);
  if (response.status === 401) {
    return { kind: 'unauthenticated' };
  }
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    return {
      kind: 'error',
      status: response.status,
      message: typeof body.detail === 'string' ? body.detail : `Report request failed: ${response.status}`,
      processed: body.processed_period,
    };
  }
  const link = body as ReportLink;
  const file = await fetch(link.url, { credentials: 'omit' });
  if (!file.ok) {
    return { kind: 'error', status: file.status, message: `Report download failed: ${file.status}` };
  }
  return { kind: 'ok', report: (await file.json()) as Report, link };
}
