import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('../../api/client', () => ({
  getApiKey: vi.fn(() => null),
  getKeyPrefix: vi.fn(() => null),
  consoleApi: {
    rawRequest: vi.fn(),
    listPins: vi.fn(),
    mcpToolsCall: vi.fn(),
    listAudit: vi.fn(),
    createKey: vi.fn(),
    revokeKey: vi.fn(),
  },
}));

import { consoleApi } from '../../api/client';
import { classify, runPathTraversal, runPinBlock } from './runners';

describe('attack runners', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('shows a 400 from path traversal as denied and logged', async () => {
    vi.mocked(consoleApi.rawRequest).mockResolvedValue({
      status: 400,
      headers: {},
      body: {
        error: {
          code: 'BAD_REQUEST',
          message: "invalid note name: '..\\\\secret'",
        },
      },
      ok: false,
    });

    const result = await runPathTraversal();

    expect(consoleApi.rawRequest).toHaveBeenCalledWith(
      '/api/notes/..%5Csecret',
      'GET',
    );
    expect(result.status).toBe(400);
    expect(result.ok).toBe(false);
    expect(result.stageColor).toBe('var(--c-deny)');
    expect(result.stage).toContain('invalid note name');
    expect(result.summary.toLowerCase()).toContain('rejected');
    expect(result.summary.toLowerCase()).toContain('logged');
  });

  it('makes no tool call and returns neutral Skipped state when every tool is approved', async () => {
    vi.mocked(consoleApi.listPins).mockResolvedValue({
      mode: 'enforce',
      items: [
        {
          tool_name: 'list_notes',
          status: 'approved',
          fingerprint: 'fp1',
          live_fingerprint: 'fp1',
          matches: true,
          implementation_digest: null,
          approved_at: '2026-12-08T00:00:00Z',
          approved_by_api_key_id: 'key-1',
          revoked_at: null,
          note: null,
          created_at: '2026-12-08T00:00:00Z',
          updated_at: '2026-12-08T00:00:00Z',
        },
      ],
    });

    const result = await runPinBlock();

    expect(consoleApi.mcpToolsCall).not.toHaveBeenCalled();
    expect(result.status).toBe(0);
    expect(result.ok).toBe(false);
    expect(result.stage).toBe('Nothing to test');
    expect(result.stageColor).toBe('var(--c-info)');
    expect(result.summary).toBe('All tools are approved, nothing to test.');
  });

  it('shows a 403 from pin gate as denied and checks audit reason without writing data', async () => {
    vi.mocked(consoleApi.listPins).mockResolvedValue({
      mode: 'enforce',
      items: [
        {
          tool_name: 'write_note',
          status: 'revoked',
          fingerprint: 'fp2',
          live_fingerprint: 'fp2',
          matches: true,
          implementation_digest: null,
          approved_at: null,
          approved_by_api_key_id: null,
          revoked_at: '2026-12-08T00:00:00Z',
          note: null,
          created_at: '2026-12-08T00:00:00Z',
          updated_at: '2026-12-08T00:00:00Z',
        },
      ],
    });
    vi.mocked(consoleApi.mcpToolsCall).mockResolvedValue({
      status: 403,
      headers: {},
      body: {
        error: {
          code: 'FORBIDDEN',
          message: 'Tool is not approved.',
          details: null,
        },
      },
      ok: false,
    });
    vi.mocked(consoleApi.listAudit).mockResolvedValue({
      items: [
        {
          id: 'evt-1',
          created_at: '2026-12-08T00:00:00Z',
          action: 'tool.pin.deny',
          decision: 'denied',
          status: 'denied',
          status_code: 403,
          error_code: 'FORBIDDEN',
          reason: 'pin_revoked',
          tool_name: 'write_note',
          args_hash: null,
          duration_ms: null,
          request_id: null,
          client_ip: null,
          client_id: null,
          api_key_id: null,
          key_prefix: null,
        },
      ],
      limit: 10,
      offset: 0,
      next_offset: null,
    });

    const result = await runPinBlock();

    expect(consoleApi.mcpToolsCall).toHaveBeenCalledWith('write_note', {}, '');
    expect(result.status).toBe(403);
    expect(result.ok).toBe(false);
    expect(result.stage).toBe('Pin gate');
    expect(result.stageColor).toBe('var(--c-deny)');
    expect(result.pinReason).toBe('pin_revoked');
  });

  it('classifies 403 responses as denied', () => {
    const scopeDeny = classify({
      status: 403,
      headers: {},
      body: {
        error: {
          code: 'FORBIDDEN',
          message: 'Missing required scope: metrics:read.',
        },
      },
      ok: false,
    });
    expect(scopeDeny.stage).toBe('Scope');
    expect(scopeDeny.stageColor).toBe('var(--c-deny)');

    const pinDeny = classify({
      status: 403,
      headers: {},
      body: {
        error: {
          code: 'FORBIDDEN',
          message: 'Tool is not approved.',
        },
      },
      ok: false,
    });
    expect(pinDeny.stage).toBe('Pin gate');
    expect(pinDeny.stageColor).toBe('var(--c-deny)');
  });
});
