import { afterEach, describe, expect, it, vi } from 'vitest';
import { Platforms } from '@/entrypoints/enums/platforms.ts';
import type { FreeGame } from '@/entrypoints/types/freeGame.ts';

// The Docker build's side of dockerNotify.ts: WXT_DOCKER=1 is read once, when
// the module loads, so each case sets it first and imports the module afresh.
// The addresses below are the ones each store really uses: a store's list and
// its claim tab spell the same game differently.
async function loadAsDockerBuild(listed: readonly Pick<FreeGame, 'title' | 'link'>[]) {
    vi.resetModules();
    vi.stubEnv('WXT_DOCKER', '1');
    vi.doMock('@/entrypoints/hooks/useStorage.ts', () => ({ getStorageItem: vi.fn(async () => listed) }));
    return import('@/entrypoints/utils/dockerNotify.ts');
}

// The one event the notifier receives for a claim tab reporting `url`.
async function claimedEvent(listed: readonly Pick<FreeGame, 'title' | 'link'>[], platform: Platforms, url: string) {
    const fetchSpy = vi.fn(() => Promise.resolve(new Response('ok')));
    vi.stubGlobal('fetch', fetchSpy);
    const { notifyClaimed, DOCKER_NOTIFIER_URL } = await loadAsDockerBuild(listed);
    await notifyClaimed(platform, url);
    expect(fetchSpy).toHaveBeenCalledTimes(1);
    const [address, init] = fetchSpy.mock.calls[0] as unknown as [string, RequestInit];
    expect(address).toBe(DOCKER_NOTIFIER_URL);
    return JSON.parse(String(init.body)) as { type: string; store: string; title?: string; url?: string };
}

// Epic's own pair: the background builds the list's link with the locale, and
// the claim page it opens lands without one and with ?lang=en-US.
const SKULL = {
    title: 'Skull and Bones Deluxe Edition',
    link: 'https://store.epicgames.com/en-US/p/skull-and-bones--deluxe-edition',
};
const SKULL_TAB = 'https://store.epicgames.com/p/skull-and-bones--deluxe-edition?lang=en-US';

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
        const { dockerNotify, isDockerBuild, DOCKER_NOTIFIER_URL } = await loadAsDockerBuild([]);
        expect(isDockerBuild).toBe(true);
        dockerNotify({ type: 'needs_user', store: 'Epic Games', message: 'signed out' });
        expect(fetchSpy).toHaveBeenCalledTimes(1);
        const [url, init] = fetchSpy.mock.calls[0] as unknown as [string, RequestInit];
        expect(url).toBe(DOCKER_NOTIFIER_URL);
        expect(init.method).toBe('POST');
        expect(JSON.parse(String(init.body))).toEqual({ type: 'needs_user', store: 'Epic Games', message: 'signed out' });
    });

    it('swallows a notifier that is down', async () => {
        vi.stubGlobal('fetch', vi.fn(() => Promise.reject(new Error('connection refused'))));
        const { dockerNotify } = await loadAsDockerBuild([]);
        expect(() => dockerNotify({ type: 'started' })).not.toThrow();
        await Promise.resolve();
    });

    it('sends the image build id in the "started" event', async () => {
        const fetchSpy = vi.fn(() => Promise.resolve(new Response('ok')));
        vi.stubGlobal('fetch', fetchSpy);
        vi.resetModules();
        vi.stubEnv('WXT_DOCKER', '1');
        vi.stubEnv('WXT_DOCKER_BUILD', '200');
        vi.doMock('@/entrypoints/hooks/useStorage.ts', () => ({ getStorageItem: vi.fn(async () => []) }));
        const { dockerBuild, dockerNotify, DOCKER_NOTIFIER_URL } = await import('@/entrypoints/utils/dockerNotify.ts');
        expect(dockerBuild).toBe('200');
        // The background's start-up notice, as background.ts sends it: the
        // notifier compares this number with the image's own (docker/notifier.py).
        dockerNotify({ type: 'started', message: 'Free Game Claimer 4.2.0.200', build: dockerBuild });
        expect(fetchSpy).toHaveBeenCalledTimes(1);
        const [url, init] = fetchSpy.mock.calls[0] as unknown as [string, RequestInit];
        expect(url).toBe(DOCKER_NOTIFIER_URL);
        expect(JSON.parse(String(init.body))).toEqual({
            type: 'started',
            message: 'Free Game Claimer 4.2.0.200',
            build: '200',
        });
    });

    it('sends an empty build id when the build stage set none', async () => {
        const { dockerBuild } = await loadAsDockerBuild([]);
        expect(dockerBuild).toBe('');
    });

    // The one event whose answer the caller waits for: the popup reloads the
    // extension only when the notifier heard, because the reload alone leaves
    // this Chromium's extension switched off (docker/notifier.py).
    it('reports the notifier\'s 2xx for the "reloading" event', async () => {
        const fetchSpy = vi.fn(() => Promise.resolve(new Response('ok')));
        vi.stubGlobal('fetch', fetchSpy);
        const { dockerNotifyAndWait, DOCKER_NOTIFIER_URL } = await loadAsDockerBuild([]);

        const answered = await dockerNotifyAndWait({ type: 'reloading', build: '200', message: 'the popup is build 200' });

        expect(answered).toBe(true);
        const [url, init] = fetchSpy.mock.calls[0] as unknown as [string, RequestInit];
        expect(url).toBe(DOCKER_NOTIFIER_URL);
        expect(JSON.parse(String(init.body))).toEqual({
            type: 'reloading',
            build: '200',
            message: 'the popup is build 200',
        });
    });

    it('says no to an answer that is not a 2xx', async () => {
        vi.stubGlobal('fetch', vi.fn(() => Promise.resolve(new Response('busy', { status: 503 }))));
        const { dockerNotifyAndWait } = await loadAsDockerBuild([]);
        expect(await dockerNotifyAndWait({ type: 'reloading', build: '200' })).toBe(false);
    });

    it('says no to a notifier that never answers, after the wait', async () => {
        vi.useFakeTimers();
        try {
            // A notifier that took the request and went quiet: only the abort
            // ends this fetch.
            const fetchSpy = vi.fn((_url: string, init: RequestInit) => new Promise<Response>((_resolve, reject) => {
                init.signal?.addEventListener('abort', () => reject(new Error('aborted')));
            }));
            vi.stubGlobal('fetch', fetchSpy);
            const { dockerNotifyAndWait, NOTIFIER_ANSWER_TIMEOUT_MS } = await loadAsDockerBuild([]);

            const answered = dockerNotifyAndWait({ type: 'reloading', build: '200' });
            await vi.advanceTimersByTimeAsync(NOTIFIER_ANSWER_TIMEOUT_MS);

            expect(await answered).toBe(false);
            expect(fetchSpy).toHaveBeenCalledTimes(1);
        } finally {
            vi.useRealTimers();
        }
    });

    it("names Epic's claimed game by its product key, and sends no query string", async () => {
        const sent = await claimedEvent([SKULL], Platforms.Epic, SKULL_TAB);
        expect(sent).toEqual({
            type: 'claimed',
            store: 'Epic Games',
            title: 'Skull and Bones Deluxe Edition',
            url: 'https://store.epicgames.com/p/skull-and-bones--deluxe-edition',
        });
    });

    it("matches an Epic bundle by its key too", async () => {
        const listed = [{ title: 'Some Bundle', link: 'https://store.epicgames.com/en-US/bundle/some-bundle' }];
        const sent = await claimedEvent(listed, Platforms.Epic, 'https://store.epicgames.com/bundle/some-bundle?lang=en-US');
        expect(sent.title).toBe('Some Bundle');
    });

    it("falls back to Epic's slug when the store's list no longer has the game", async () => {
        const sent = await claimedEvent([], Platforms.Epic, SKULL_TAB);
        expect(sent.title).toBe('skull and bones deluxe edition');
    });

    it("names Steam's claimed game by its app id, whatever slug the tab ends up with", async () => {
        const listed = [{ title: 'Call of Juarez: Gunslinger', link: 'https://store.steampowered.com/app/204450/Call_of_Juarez_Gunslinger/' }];
        const fromList = await claimedEvent(listed, Platforms.Steam, 'https://store.steampowered.com/app/204450/Call_of_Juarez_Gunslinger/?snr=1_7_7_2300_150_1');
        expect(fromList.title).toBe('Call of Juarez: Gunslinger');
        // Steam redirects to the id alone, or to a renamed page.
        const redirected = await claimedEvent(listed, Platforms.Steam, 'https://store.steampowered.com/app/204450/');
        expect(redirected.title).toBe('Call of Juarez: Gunslinger');
        const fallback = await claimedEvent([], Platforms.Steam, 'https://store.steampowered.com/app/674750/Yet_Another_Zombie_Defense_HD/');
        expect(fallback.title).toBe('Yet Another Zombie Defense HD');
    });

    it("names IndieGala's claimed freebie from the list, and its slug otherwise", async () => {
        const listed = [{ title: 'Leaper', link: 'https://freebies.indiegala.com/leaper' }];
        const fromList = await claimedEvent(listed, Platforms.IndieGala, 'https://freebies.indiegala.com/leaper?dev_id=7');
        expect(fromList.title).toBe('Leaper');
        const fallback = await claimedEvent(listed, Platforms.IndieGala, 'https://freebies.indiegala.com/last-room');
        expect(fallback.title).toBe('last room');
    });

    it("ignores a locale prefix on either side of another store's path", async () => {
        const listed = [{ title: 'Some Game', link: 'https://www.gog.com/en/game/some_game' }];
        const sent = await claimedEvent(listed, Platforms.GOG, 'https://www.gog.com/game/some_game');
        expect(sent.title).toBe('Some Game');
    });

    it("makes up no title from a store's own hub page", async () => {
        const listed = [{ title: 'Home', link: 'https://gaming.amazon.com/home' }];
        const sent = await claimedEvent(listed, Platforms.PrimeGaming, 'https://gaming.amazon.com/home');
        expect(sent.title).toBeUndefined();
    });
});
