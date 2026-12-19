// @vitest-environment node
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fakeBrowser } from 'wxt/testing';
import { getStorageItem, setStorageItem } from '@/entrypoints/hooks/useStorage';
import { readActivityLog } from '@/entrypoints/utils/activityLog';
import type { BackgroundCheckDeps } from '@/entrypoints/utils/dockerBackgroundCheck';

// The popup's build check (see dockerBackgroundCheck.ts). WXT_DOCKER and
// WXT_DOCKER_BUILD are read once, when dockerNotify.ts loads, so each case
// stubs them first and imports the module afresh. The waits are the browser's
// own minutes, so the sleep is injected: a test reads the intervals it was
// asked for instead of waiting for them.
type CheckModule = typeof import('./dockerBackgroundCheck');

async function loadPopup(build = '200'): Promise<CheckModule> {
    vi.resetModules();
    vi.stubEnv('WXT_DOCKER', '1');
    vi.stubEnv('WXT_DOCKER_BUILD', build);
    return import('./dockerBackgroundCheck');
}

// What the background answers, and the reload the check would do.
function backgroundAnswers(answer: unknown) {
    return vi.spyOn(fakeBrowser.runtime, 'sendMessage').mockResolvedValue(answer as never);
}

// The notifier's answer to the "reloading" event: only a 2xx is true
// (dockerNotify.ts's dockerNotifyAndWait).
function notifierAnswers(answered = true) {
    return vi.fn(async () => answered);
}

function deps(answered = true) {
    const sleeps: number[] = [];
    const reload = vi.fn();
    const notify = notifierAnswers(answered);
    // Typed as the check's own deps, so a case can replace any of them with a
    // plain function that records what it was asked.
    const options: Partial<BackgroundCheckDeps> = {
        sleep: async (ms: number) => {
            sleeps.push(ms);
        },
        reload,
        notify,
    };
    return { sleeps, reload, notify, options };
}

const reloadRecord = () => getStorageItem<{ build: string; count: number }>('dockerBackgroundCheck');

const reloadLines = async () => (await readActivityLog()).filter((entry) => entry.text.includes('reloading the extension'));

describe('checkBackgroundBuild', () => {
    beforeEach(() => {
        fakeBrowser.reset();
    });

    afterEach(() => {
        vi.unstubAllEnvs();
        vi.restoreAllMocks();
    });

    it('does nothing when the background is this same build', async () => {
        const { checkBackgroundBuild } = await loadPopup('200');
        const send = backgroundAnswers({ build: '200' });
        const { options, sleeps, reload } = deps();

        await checkBackgroundBuild(options);

        // One question, no waiting and no reload: the browser runs this image.
        expect(send).toHaveBeenCalledTimes(1);
        expect(send).toHaveBeenCalledWith({ target: 'background', action: 'dockerBuild' });
        expect(sleeps).toEqual([]);
        expect(reload).not.toHaveBeenCalled();
        expect(await reloadRecord()).toBeNull();
        expect(await readActivityLog()).toEqual([]);
    });

    it('reloads the extension, once, when the background is an older build', async () => {
        const { checkBackgroundBuild } = await loadPopup('200');
        backgroundAnswers({ build: '100' });
        const { options, reload } = deps();

        await checkBackgroundBuild(options);

        expect(reload).toHaveBeenCalledTimes(1);
        expect(await reloadRecord()).toEqual({ build: '200', count: 1 });
        // The owner's log says which two builds and which attempt (docker/README.md).
        expect((await reloadLines()).map((entry) => entry.text)).toEqual([
            'docker: the background runs code build 100, the popup is build 200: reloading the extension (attempt 1 of 2)',
        ]);
    });

    it('tells the notifier before reloading, and reloads only after its 2xx', async () => {
        const { checkBackgroundBuild } = await loadPopup('200');
        backgroundAnswers({ build: '100' });
        const order: string[] = [];
        const { options } = deps();

        // The reload closes the popup, so the notifier has to hear first: it is
        // the one that asks the container to restart the browser
        // (docker/notifier.py), and a reload without that leaves the extension
        // switched off.
        options.notify = async (event) => {
            order.push(`notifier heard ${event.type} for build ${event.build}`);
            return true;
        };
        options.reload = () => {
            order.push('reloaded');
        };

        await checkBackgroundBuild(options);

        expect(order).toEqual(['notifier heard reloading for build 200', 'reloaded']);
    });

    it('sends the two builds in the reloading event, as the log says them', async () => {
        const { checkBackgroundBuild } = await loadPopup('200');
        backgroundAnswers({ build: '100' });
        const { options, notify } = deps();

        await checkBackgroundBuild(options);

        expect(notify).toHaveBeenCalledTimes(1);
        expect(notify).toHaveBeenCalledWith({
            type: 'reloading',
            build: '200',
            message: 'docker: the background runs code build 100, the popup is build 200: reloading the extension (attempt 1 of 2)',
        });
    });

    it('does not reload when the notifier does not answer, and logs why', async () => {
        const { checkBackgroundBuild } = await loadPopup('200');
        backgroundAnswers({ build: '100' });
        // No 2xx: the notifier is down, refused the event or took longer than
        // the wait (dockerNotifyAndWait).
        const { options, reload, notify } = deps(false);

        await checkBackgroundBuild(options);

        expect(notify).toHaveBeenCalledTimes(1);
        expect(reload).not.toHaveBeenCalled();
        // No attempt counted: nothing was reloaded, so the next popup tries
        // again, and until then the notifier's "BUILD MISMATCH" is the warning.
        expect(await reloadRecord()).toBeNull();
        expect((await readActivityLog()).map((entry) => entry.text)).toEqual([
            'docker: the background runs code build 100, the popup is build 200: the notifier did not answer, so the extension was not reloaded; without the browser restart it asks for, a reload would leave it switched off (docker/README.md)',
        ]);
    });

    it('reloads once more when the first reload left the background behind', async () => {
        const { checkBackgroundBuild } = await loadPopup('200');
        backgroundAnswers({ build: '100' });
        await setStorageItem('dockerBackgroundCheck', { build: '200', count: 1 });
        const { options, reload } = deps();

        await checkBackgroundBuild(options);

        expect(reload).toHaveBeenCalledTimes(1);
        expect(await reloadRecord()).toEqual({ build: '200', count: 2 });
        expect((await reloadLines())[0].text).toContain('(attempt 2 of 2)');
    });

    it('does not reload a third time for the same build', async () => {
        const { checkBackgroundBuild } = await loadPopup('200');
        backgroundAnswers({ build: '100' });
        await setStorageItem('dockerBackgroundCheck', { build: '200', count: 2 });
        const { options, reload } = deps();

        await checkBackgroundBuild(options);

        expect(reload).not.toHaveBeenCalled();
        expect(await reloadRecord()).toEqual({ build: '200', count: 3 });
        // Said once, for a problem report; the container's BUILD MISMATCH is what
        // tells the owner (docker/notifier.py).
        const log = (await readActivityLog()).map((entry) => entry.text);
        expect(log).toEqual([
            'docker: the background runs code build 100, the popup is build 200: no reload left for this build (docker/README.md)',
        ]);

        // A popup opened again says nothing new.
        await checkBackgroundBuild(options);
        expect((await readActivityLog()).map((entry) => entry.text)).toEqual(log);
    });

    it('writes the spent count once, not at every popup that opens', async () => {
        const { checkBackgroundBuild, MAX_RELOADS } = await loadPopup('200');
        backgroundAnswers({ build: '100' });
        // Both reloads of this build are gone.
        await setStorageItem('dockerBackgroundCheck', { build: '200', count: MAX_RELOADS });
        const { options, reload } = deps();

        await checkBackgroundBuild(options);
        const spent = await reloadRecord();
        expect(reload).not.toHaveBeenCalled();
        expect(spent).toEqual({ build: '200', count: MAX_RELOADS + 1 });

        // The popup opened again (the tab that holds the window, the browser's
        // next start): nothing is left to try, so nothing is written. The record
        // stays the one the last reload left, and the log keeps its one line.
        await checkBackgroundBuild(options);
        await checkBackgroundBuild(options);
        expect(await reloadRecord()).toEqual(spent);
        expect((await readActivityLog()).filter((entry) => entry.text.includes('no reload left')).length).toBe(1);
    });

    it('counts a reload per build, so a new image starts its own count', async () => {
        const { checkBackgroundBuild } = await loadPopup('200');
        backgroundAnswers({ build: '100' });
        // Two reloads spent on the previous build spell nothing for this one.
        await setStorageItem('dockerBackgroundCheck', { build: '150', count: 2 });
        const { options, reload } = deps();

        await checkBackgroundBuild(options);

        expect(reload).toHaveBeenCalledTimes(1);
        expect(await reloadRecord()).toEqual({ build: '200', count: 1 });
    });

    it('reloads when the background does not know the message at all', async () => {
        const { checkBackgroundBuild } = await loadPopup('200');
        // An older background: the listener answers nothing, and the message
        // resolves to undefined.
        backgroundAnswers(undefined);
        const { options, reload, sleeps } = deps();

        await checkBackgroundBuild(options);

        expect(sleeps).toEqual([]);
        expect(reload).toHaveBeenCalledTimes(1);
        expect((await reloadLines())[0].text).toBe(
            'docker: the background did not say which build it is, the popup is build 200: reloading the extension (attempt 1 of 2)',
        );
    });

    it('asks again while the service worker is not up yet', async () => {
        const { checkBackgroundBuild } = await loadPopup('200');
        const send = vi.spyOn(fakeBrowser.runtime, 'sendMessage')
            .mockRejectedValueOnce(new Error('Could not establish connection. Receiving end does not exist.'))
            .mockResolvedValueOnce({ build: '200' } as never);
        const { options, sleeps, reload } = deps();

        await checkBackgroundBuild(options);

        // The second answer is this build's: nothing to do.
        expect(send).toHaveBeenCalledTimes(2);
        expect(sleeps).toEqual([1_000]);
        expect(reload).not.toHaveBeenCalled();
    });

    it('gives up asking after three tries, and reloads', async () => {
        const { checkBackgroundBuild } = await loadPopup('200');
        const send = vi.spyOn(fakeBrowser.runtime, 'sendMessage').mockRejectedValue(new Error('no receiver'));
        const { options, sleeps, reload } = deps();

        await checkBackgroundBuild(options);

        expect(send).toHaveBeenCalledTimes(3);
        expect(sleeps).toEqual([1_000, 1_000]);
        expect(reload).toHaveBeenCalledTimes(1);
    });

    it('waits for a claim run before reloading, so it is not cut in half', async () => {
        const { checkBackgroundBuild, CLAIM_POLL_MS } = await loadPopup('200');
        backgroundAnswers({ build: '100' });
        await setStorageItem('isClaiming', true);
        const { options, sleeps, reload } = deps();
        // Two polls with a run still going, then it ends.
        options.sleep = async (ms: number) => {
            sleeps.push(ms);
            if (sleeps.length === 3) await setStorageItem('isClaiming', false);
        };

        await checkBackgroundBuild(options);

        expect(sleeps).toEqual([CLAIM_POLL_MS, CLAIM_POLL_MS, CLAIM_POLL_MS]);
        expect(reload).toHaveBeenCalledTimes(1);
        expect(await reloadRecord()).toEqual({ build: '200', count: 1 });
    });

    it('reloads anyway once a claim run outlasts the wait', async () => {
        const { checkBackgroundBuild, CLAIM_POLL_MS, CLAIM_WAIT_MS } = await loadPopup('200');
        backgroundAnswers({ build: '100' });
        await setStorageItem('isClaiming', true);
        const { options, sleeps, reload } = deps();

        await checkBackgroundBuild(options);

        expect(sleeps).toEqual(Array.from({ length: CLAIM_WAIT_MS / CLAIM_POLL_MS }, () => CLAIM_POLL_MS));
        expect(reload).toHaveBeenCalledTimes(1);
        const log = (await readActivityLog()).map((entry) => entry.text);
        expect(log[0]).toBe('docker: a claim run is still going after 10 min: reloading the extension anyway, which ends it');
    });

    it('does nothing in the store build', async () => {
        vi.resetModules();
        vi.stubEnv('WXT_DOCKER', '');
        vi.stubEnv('WXT_DOCKER_BUILD', '');
        const { checkBackgroundBuild } = await import('./dockerBackgroundCheck');
        const send = backgroundAnswers({ build: '100' });
        const { options, reload } = deps();

        await checkBackgroundBuild(options);

        expect(send).not.toHaveBeenCalled();
        expect(reload).not.toHaveBeenCalled();
        expect(await reloadRecord()).toBeNull();
        expect(await readActivityLog()).toEqual([]);
    });
});
