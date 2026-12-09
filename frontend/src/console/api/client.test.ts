import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ALL_SCOPES } from '../utils/helpers';
import { consoleApi, detectAccess } from './client';

function ownKey(scopes: string[]) {
  return {
    id: 'key-1',
    name: 'test',
    client_id: 'client-1',
    scopes,
  };
}

describe('detectAccess', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it('expands an admin key to every scope, including analyst:run and admin', async () => {
    vi.spyOn(consoleApi, 'getOwnKey').mockResolvedValue(ownKey(['admin']));

    const access = await detectAccess();

    expect(access.scopes).toEqual([...ALL_SCOPES]);
    expect(access.scopes).toContain('analyst:run');
    expect(access.scopes).toContain('admin');
    expect(access.clientId).toBe('client-1');
  });

  it('returns a non-admin scope list unchanged', async () => {
    vi.spyOn(consoleApi, 'getOwnKey').mockResolvedValue(ownKey(['audit:read']));

    const access = await detectAccess();

    expect(access.scopes).toEqual(['audit:read']);
  });
});
