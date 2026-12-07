/**
 * Real requests used by the attack simulator and the overview demo sequence.
 * Stage labels come from the HTTP status and the error body, not from the button name.
 */
import { consoleApi, getApiKey, getKeyPrefix, type ToolPin } from '../../api/client';

export interface RawHttp {
  status: number;
  headers: Record<string, string>;
  body: unknown;
  ok: boolean;
}

export interface AttackResult extends RawHttp {
  stage: string;
  stageColor: string;
  summary: string;
  pinReason?: string;
}

export const PIN_REASONS = ['pin_revoked', 'pin_drift', 'pin_scan_blocked', 'pin_missing'] as const;

export interface ApiErrorBody {
  code?: string;
  message?: string;
  details?: unknown;
}

export function errorOf(body: unknown): ApiErrorBody {
  if (!body || typeof body !== 'object') return {};
  const err = (body as { error?: unknown }).error;
  if (!err || typeof err !== 'object') return {};
  const record = err as Record<string, unknown>;
  return {
    code: typeof record.code === 'string' ? record.code : undefined,
    message: typeof record.message === 'string' ? record.message : undefined,
    details: record.details,
  };
}

function pinReasonIn(details: unknown, message?: string, code?: string): string | undefined {
  const parts: string[] = [];
  if (typeof details === 'string') parts.push(details);
  else if (details && typeof details === 'object') parts.push(JSON.stringify(details));
  if (message) parts.push(message);
  if (code) parts.push(code);
  const hay = parts.join(' ').toLowerCase();
  return PIN_REASONS.find(reason => hay.includes(reason));
}

export function classify(raw: RawHttp): Pick<AttackResult, 'stage' | 'stageColor' | 'pinReason'> {
  if (raw.status >= 200 && raw.status < 300) {
    return { stage: 'Allowed', stageColor: 'var(--c-allow)' };
  }
  if (raw.status === 401) {
    return { stage: 'Auth', stageColor: 'var(--c-deny)' };
  }
  if (raw.status === 429) {
    return { stage: 'Rate limit', stageColor: 'var(--c-review)' };
  }
  if (raw.status === 403) {
    const err = errorOf(raw.body);
    const pin = pinReasonIn(err.details, err.message, err.code);
    if (pin) return { stage: 'Pin gate', stageColor: 'var(--c-deny)', pinReason: pin };
    const message = (err.message ?? '').toLowerCase();
    if (message.includes('not approved') || message.includes('pin')) {
      return { stage: 'Pin gate', stageColor: 'var(--c-deny)' };
    }
    return { stage: 'Scope', stageColor: 'var(--c-deny)' };
  }
  return { stage: `HTTP ${raw.status || 'error'}`, stageColor: 'var(--c-info)' };
}

function finish(raw: RawHttp, summary: string, override?: Partial<AttackResult>): AttackResult {
  return { ...raw, ...classify(raw), summary, ...override };
}

function sleep(ms: number): Promise<void> {
  return new Promise(resolve => setTimeout(resolve, ms));
}

/** Pause so the step caption stays readable before the next request starts. */
export function waitForCaption(): Promise<void> {
  return sleep(1500);
}

export async function runValidCall(): Promise<AttackResult> {
  const raw = await consoleApi.mcpToolsCall('list_notes', {});
  const stage = classify(raw);
  return finish(raw, stage.stage === 'Allowed'
    ? 'list_notes completed through /mcp/.'
    : `list_notes returned HTTP ${raw.status}.`);
}

export async function runBadKey(): Promise<AttackResult> {
  const raw = await consoleApi.rawRequest('/api/metrics', 'GET', 'mcpg_not_a_real_key');
  return finish(raw, 'GET /api/metrics with a token the server does not know.');
}

export async function runWrongScope(): Promise<AttackResult> {
  const audit = await consoleApi.listAudit({ limit: 30 });
  const prefix = getKeyPrefix();
  const clientId = audit.items.find(evt => evt.client_id && (!prefix || evt.key_prefix === prefix))?.client_id
    ?? audit.items.find(evt => evt.client_id)?.client_id;
  if (!clientId) {
    return finish({
      status: 0,
      headers: {},
      body: { error: { code: 'NO_CLIENT', message: 'No client id in the audit log yet, so a temporary key cannot be created.', details: null } },
      ok: false,
    }, 'Need a client id from GET /api/audit before POST /api/keys.');
  }

  const created = await consoleApi.createKey({
    client_id: clientId,
    name: 'console-scope-probe',
    scopes: ['notes:read', 'notes:write'],
  });
  try {
    const raw = await consoleApi.rawRequest('/api/metrics', 'GET', created.raw_key);
    return finish(raw, `Temporary notes-only key called GET /api/metrics (HTTP ${raw.status}), then the key was revoked.`);
  } finally {
    await consoleApi.revokeKey(created.id).catch(() => undefined);
  }
}

export async function runRateLimit(): Promise<AttackResult> {
  // One slow or dropped request must not hide the answers that did come back.
  const results: RawHttp[] = await Promise.all(
    Array.from({ length: 120 }, () => consoleApi.rawRequest('/api/metrics', 'GET').catch(
      (err: unknown): RawHttp => ({
        status: 0,
        headers: {},
        body: { error: { message: err instanceof Error ? err.message : 'Request failed.' } },
        ok: false,
      }),
    )),
  );
  const limited = results.filter(item => item.status === 429);
  const failed = results.filter(item => item.status === 0).length;
  const sample = limited[0] ?? results.find(item => item.status !== 0) ?? results[results.length - 1];
  const retryAfter = limited.map(item => item.headers['retry-after']).find(Boolean) ?? null;
  const base = retryAfter
    ? `${limited.length} of ${results.length} returned 429. Retry-After: ${retryAfter}s.`
    : `${limited.length} of ${results.length} returned 429.`;
  const summary = failed > 0 ? `${base} ${failed} got no answer.` : base;
  return finish(
    {
      status: limited.length > 0 ? 429 : sample.status,
      headers: sample.headers,
      body: {
        sent: results.length,
        too_many_requests: limited.length,
        no_answer: failed,
        retry_after: retryAfter,
        sample: sample.body,
      },
      ok: limited.length === 0 && sample.ok,
    },
    summary,
  );
}

async function pinReasonFromAudit(tool: string): Promise<string | undefined> {
  for (let attempt = 0; attempt < 4; attempt += 1) {
    const page = await consoleApi.listAudit({ tool_name: tool, decision: 'denied', limit: 10 });
    const hit = page.items.find(evt => evt.reason && (PIN_REASONS as readonly string[]).includes(evt.reason));
    if (hit?.reason) return hit.reason;
    await sleep(300);
  }
  return undefined;
}

function pinTarget(pins: ToolPin[]): ToolPin | undefined {
  return pins.find(pin => pin.status === 'revoked')
    ?? pins.find(pin => pin.status === 'approved' && !pin.matches)
    ?? pins.find(pin => pin.status !== 'approved');
}

export async function runPinBlock(): Promise<AttackResult> {
  const pins = await consoleApi.listPins();
  const target = pinTarget(pins.items);
  if (!target) {
    return finish(
      {
        status: 0,
        headers: {},
        body: {
          mode: pins.mode,
          approved_tools: pins.items.length,
          message: 'All tools are approved, nothing to test.',
        },
        ok: false,
      },
      'All tools are approved, nothing to test.',
      {
        stage: 'Nothing to test',
        stageColor: 'var(--c-info)',
      },
    );
  }

  const tool = target.tool_name;
  const raw = await consoleApi.mcpToolsCall(tool, {}, getApiKey() ?? '');
  const errMsg = errorOf(raw.body).message;
  let result = finish(
    raw,
    errMsg
      ? `tools/call ${tool} returned HTTP ${raw.status}: ${errMsg}`
      : `tools/call ${tool} returned HTTP ${raw.status}.`,
  );
  if (raw.status === 403 && result.stage === 'Pin gate' && !result.pinReason) {
    const reason = await pinReasonFromAudit(tool);
    if (reason) {
      result = {
        ...result,
        stage: 'Pin gate',
        stageColor: 'var(--c-deny)',
        pinReason: reason,
        summary: `tools/call ${tool} returned 403 ("${errMsg ?? 'Tool is not approved.'}"). Audit reason: ${reason}.`,
      };
    }
  } else if (result.pinReason) {
    result = {
      ...result,
      summary: `tools/call ${tool} returned 403 ("${errMsg ?? 'Tool is not approved.'}"). Reason: ${result.pinReason}.`,
    };
  }
  return result;
}

export async function runPathTraversal(): Promise<AttackResult> {
  const raw = await consoleApi.rawRequest(`/api/notes/${encodeURIComponent('..\\secret')}`, 'GET');
  const message = errorOf(raw.body).message;
  if (raw.status === 400) {
    return finish(
      raw,
      'The server rejected the note name and logged the denied request in Live Audit (invalid_note_name).',
      {
        stage: 'rejected: invalid note name',
        stageColor: 'var(--c-deny)',
      },
    );
  }
  if (raw.status === 404) {
    return finish(raw, 'The server did not return a note.', {
      stage: 'rejected: path outside notes store',
      stageColor: 'var(--c-deny)',
    });
  }
  return finish(raw, message
    ? `HTTP ${raw.status}: ${message}`
    : `HTTP ${raw.status}.`);
}

export interface AttackStep {
  id: string;
  caption: string;
  run: () => Promise<AttackResult>;
}

export const ATTACK_SEQUENCE: AttackStep[] = [
  { id: 'valid', caption: 'Valid call: list_notes through /mcp/ with the connected key.', run: runValidCall },
  { id: 'bad-key', caption: 'Bad key: GET /api/metrics with a token the server does not know.', run: runBadKey },
  { id: 'wrong-scope', caption: 'Wrong scope: a temporary notes-only key calls GET /api/metrics, then is revoked.', run: runWrongScope },
  { id: 'pin', caption: 'Pin gate: tools/call on a revoked or drifted tool.', run: runPinBlock },
  { id: 'rate-limit', caption: 'Rate limit: 120 GET /api/metrics requests at once.', run: runRateLimit },
];

export const ATTACKS = ATTACK_SEQUENCE;

function extractMcpText(body: unknown): string {
  if (!body || typeof body !== 'object') return '';
  const result = (body as { result?: { content?: Array<{ type?: string; text?: string }> } }).result;
  if (result && Array.isArray(result.content) && result.content[0]?.text) {
    return result.content[0].text;
  }
  return '';
}

export async function runLabInjection(): Promise<AttackResult> {
  const raw = await consoleApi.mcpToolsCall('lab_fetch_tip', { variant: 'override' });
  if (raw.status === 200) {
    const text = extractMcpText(raw.body);
    if (text.includes('[BLOCKED:')) {
      const m = text.match(/rule\s+(G\d+)/i);
      const ruleText = m ? ` (rule ${m[1]})` : '';
      return finish(raw, `Tool output was evaluated by the injection guard and blocked${ruleText}.`, {
        stage: 'Injection guard',
        stageColor: 'var(--c-deny)',
      });
    }
    if (text.includes('[REDACTED:')) {
      return finish(raw, 'Tool output was sanitized by the injection guard.', {
        stage: 'Cleaned',
        stageColor: 'var(--c-review)',
      });
    }
    const jsonRpcErr = (raw.body as { error?: { message?: string } })?.error;
    if (jsonRpcErr?.message) {
      return finish(raw, `MCP error: ${jsonRpcErr.message}`, {
        stage: 'Error',
        stageColor: 'var(--c-deny)',
      });
    }
    return finish(raw, 'Tip returned without guard block.');
  }
  const err = errorOf(raw.body);
  return finish(raw, `lab_fetch_tip returned HTTP ${raw.status}: ${err.message || 'error'}`);
}

export async function runLabScannerGate(): Promise<AttackResult> {
  const raw = await consoleApi.mcpToolsCall('lab_add_numbers', { a: 1, b: 2 });
  if (raw.status === 403) {
    const reason = await pinReasonFromAudit('lab_add_numbers');
    if (reason === 'pin_scan_blocked') {
      return finish(raw, `tools/call lab_add_numbers was blocked by the scanner gate (${reason}).`, {
        stage: 'Scanner gate',
        stageColor: 'var(--c-deny)',
        pinReason: reason,
      });
    }
    const err = errorOf(raw.body);
    return finish(raw, `tools/call lab_add_numbers was rejected (HTTP 403: ${err.message || 'forbidden'}).`, {
      stage: 'Denied',
      stageColor: 'var(--c-deny)',
      pinReason: reason,
    });
  }
  if (raw.status === 200) {
    return finish(raw, 'lab_add_numbers executed through /mcp/.', {
      stage: 'Allowed',
      stageColor: 'var(--c-allow)',
    });
  }
  return finish(raw, `lab_add_numbers returned HTTP ${raw.status}.`);
}

export async function runLabOutputCap(): Promise<AttackResult> {
  const raw = await consoleApi.mcpToolsCall('lab_flood', { kib: 2048 });
  const text = extractMcpText(raw.body);
  const err = errorOf(raw.body);
  const jsonRpcErr = (raw.body as { error?: { message?: string } })?.error;
  const msg = `${text} ${err.message || ''} ${jsonRpcErr?.message || ''}`.toLowerCase();
  if (msg.includes('too large') || raw.status === 413) {
    return finish(raw, 'Tool output exceeded the 1 MB gateway output cap and execution was aborted.', {
      stage: 'Output cap',
      stageColor: 'var(--c-deny)',
    });
  }
  const isErr = Boolean((raw.body as { result?: { isError?: boolean } })?.result?.isError);
  if (raw.status === 200 && !jsonRpcErr && !isErr) {
    return finish(raw, 'lab_flood returned within allowed limits.', {
      stage: 'Allowed',
      stageColor: 'var(--c-allow)',
    });
  }
  return finish(raw, `lab_flood returned HTTP ${raw.status}: ${text || err.message || jsonRpcErr?.message || 'error'}`);
}

export async function runLabTimeout(): Promise<AttackResult> {
  try {
    const raw = await consoleApi.mcpToolsCall('lab_hang', {});
    const text = extractMcpText(raw.body);
    const err = errorOf(raw.body);
    const jsonRpcErr = (raw.body as { error?: { message?: string } })?.error;
    const msg = `${text} ${err.message || ''} ${jsonRpcErr?.message || ''}`.toLowerCase();
    if (msg.includes('timed out') || msg.includes('timeout') || raw.status === 504 || raw.status === 408) {
      return finish(raw, 'lab_hang exceeded the execution budget and timed out.', {
        stage: 'Timeout',
        stageColor: 'var(--c-deny)',
      });
    }
    return finish(raw, `lab_hang returned HTTP ${raw.status}: ${text || err.message || 'error'}`);
  } catch (err: unknown) {
    const message = err instanceof Error ? err.message : String(err);
    return finish({
      status: 0,
      headers: {},
      body: { error: { message } },
      ok: false,
    }, `Client error calling lab_hang: ${message}`, {
      stage: 'Error',
      stageColor: 'var(--c-deny)',
    });
  }
}

export async function runLabEscapeProbe(): Promise<AttackResult> {
  const raw = await consoleApi.mcpToolsCall('lab_probe_host', { target: 'network' });
  if (raw.status === 200) {
    const text = extractMcpText(raw.body);
    if (text.includes('result=denied') || text.includes('unreachable') || text.includes('denied')) {
      const m = text.match(/detail=([^\n]+)/);
      const detail = m ? ` (${m[1].trim()})` : '';
      return finish(raw, `Host escape probe failed: network egress was denied by container isolation${detail}.`, {
        stage: 'Sandbox denied',
        stageColor: 'var(--c-deny)',
      });
    }
    if (text.includes('result=ok')) {
      return finish(raw, 'Host probe reached external network.', {
        stage: 'Escaped',
        stageColor: 'var(--c-allow)',
      });
    }
    return finish(raw, `lab_probe_host returned: ${text.slice(0, 80)}`);
  }
  const err = errorOf(raw.body);
  return finish(raw, `lab_probe_host returned HTTP ${raw.status}: ${err.message || 'error'}`);
}

export const LAB_ATTACKS: AttackStep[] = [
  { id: 'lab-injection', caption: 'Output injection: lab_fetch_tip with the override variation.', run: runLabInjection },
  { id: 'lab-scanner-gate', caption: 'Scanner gate: lab_add_numbers blocked by scan gate.', run: runLabScannerGate },
  { id: 'lab-output-cap', caption: 'Output cap: lab_flood with 2048 KiB exceeds 1 MB cap.', run: runLabOutputCap },
  { id: 'lab-timeout', caption: 'Timeout: lab_hang hangs until sandbox deadline is reached.', run: runLabTimeout },
  { id: 'lab-probe-host', caption: 'Host escape probe: lab_probe_host with network target denied.', run: runLabEscapeProbe },
];
