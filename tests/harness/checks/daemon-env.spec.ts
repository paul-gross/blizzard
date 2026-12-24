import { expect, test } from '@playwright/test';
import { daemonEnv, dropAmbientSession } from '../env';

test('an ambient BLIZZARD_CRASH_POINT never reaches a daemon, while an explicit one does', () => {
  process.env.BLIZZARD_CRASH_POINT = 'ambient-point';
  try {
    expect(daemonEnv().BLIZZARD_CRASH_POINT).toBeUndefined();
    expect(daemonEnv({ BLIZZARD_CRASH_POINT: 'explicit-point' }).BLIZZARD_CRASH_POINT).toBe('explicit-point');
  } finally {
    delete process.env.BLIZZARD_CRASH_POINT;
  }
});

test('an ambient BLIZZARD_CLOCK never reaches a daemon, while an explicit one does, beside the fence', () => {
  process.env.BLIZZARD_CLOCK = 'controlled';
  try {
    expect(daemonEnv().BLIZZARD_CLOCK).toBeUndefined();
    expect(daemonEnv({ BLIZZARD_CLOCK: 'controlled' }).BLIZZARD_CLOCK).toBe('controlled');
    expect(daemonEnv().BLIZZARD_CLOCK_FENCE).toBe('1');
  } finally {
    delete process.env.BLIZZARD_CLOCK;
  }
});

test('a live worker session reaches neither a daemon nor any other command the suite starts', () => {
  const session = {
    WR_WORKER_URL: 'http://127.0.0.1:9', BLIZZARD_RUNNER_URL: 'http://127.0.0.1:9', WR_LEASE_ID: 'lease', BLIZZARD_LEASE_ID: 'lease',
    WR_LEASE_TOKEN: 'token', BLIZZARD_LEASE_TOKEN: 'token', WH_URL: 'http://127.0.0.1:9', OTEL_EXPORTER_OTLP_ENDPOINT: 'http://127.0.0.1:9',
  };
  Object.assign(process.env, session);
  try {
    expect(Object.keys(daemonEnv())).not.toEqual(expect.arrayContaining([expect.stringMatching(/LEASE|WORKER_URL|RUNNER_URL|WH_URL|OTEL_/)]));
    dropAmbientSession();
    expect(Object.keys(session).filter((name) => name in process.env)).toEqual([]);
  } finally {
    for (const name of Object.keys(session)) delete process.env[name];
  }
});
