import { afterEach, describe, expect, it, vi } from 'vitest';

// The Docker build's side of dockerNotify.ts: WXT_DOCKER=1 is read once, when
// the module loads, so each case sets it first and imports the module afresh.
const GAMES = [
    { title: 'Other Game', link: 'https://store.epicgames.com/en-US/p/other-game' },
    { title: 'A Game', link: 'https://store.epicgames.com/en-US/p/a-game/' },
];

async function loadAsDockerBuild() {
    vi.resetModules();
    vi.stubEnv('WXT_DOCKER', '1');
    vi.doMock('@/entrypoints/hooks/useStorage.ts', () => ({ getStorageItem: vi.fn(async () => GAMES) }));
    return import('@/entrypoints/utils/dockerNotify.ts');
}

describe('dockerNotify in the Docker build', () => {
    afterEach(() => {
        vi.unstubAllEnvs();
        vi.unstubAllGlobals();
        vi.doUnmock('@/entrypoints/hooks/useStorage.ts');
        vi.resetModules();
    });

    it('posts the event as JSON to the notifier', async () => {
        const fetchSpy = vi.fn(() => Promise.resolve(new Response('ok')));
        vi.stubGlobal('fetch', fetchSpy);
        const { dockerNotify, isDockerBuild, DOCKER_NOTIFIER_URL } = await loadAsDockerBuild();
        expect(isDockerBuild).toBe(true);
        dockerNotify({ type: 'needs_user', store: 'Epic', message: 'signed out' });
        expect(fetchSpy).toHaveBeenCalledTimes(1);
        const [url, init] = fetchSpy.mock.calls[0] as unknown as [string, RequestInit];
        expect(url).toBe(DOCKER_NOTIFIER_URL);
        expect(init.method).toBe('POST');
        expect(JSON.parse(String(init.body))).toEqual({ type: 'needs_user', store: 'Epic', message: 'signed out' });
    });

    it('swallows a notifier that is down', async () => {
        vi.stubGlobal('fetch', vi.fn(() => Promise.reject(new Error('connection refused'))));
        const { dockerNotify } = await loadAsDockerBuild();
        expect(() => dockerNotify({ type: 'started' })).not.toThrow();
        await Promise.resolve();
    });

    it('names a claimed game from the store list by its page path, and sends no query string', async () => {
        const fetchSpy = vi.fn(() => Promise.resolve(new Response('ok')));
        vi.stubGlobal('fetch', fetchSpy);
        const { notifyClaimed } = await loadAsDockerBuild();
        await notifyClaimed('Epic' as never, 'https://store.epicgames.com/en-US/p/a-game?token=secret');
        const [, init] = fetchSpy.mock.calls[0] as unknown as [string, RequestInit];
        const sent = JSON.parse(String(init.body));
        expect(sent).toEqual({
            type: 'claimed',
            store: 'Epic',
            title: 'A Game',
            url: 'https://store.epicgames.com/en-US/p/a-game',
        });
    });
});
