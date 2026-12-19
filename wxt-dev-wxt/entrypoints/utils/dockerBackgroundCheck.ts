import { browser } from "wxt/browser";
import { getStorageItem, setStorageItem } from "@/entrypoints/hooks/useStorage.ts";
import { logActivity } from "@/entrypoints/utils/activityLog.ts";
import { DockerEvent, dockerBuild, dockerNotifyAndWait, isDockerBuild } from "@/entrypoints/utils/dockerNotify.ts";
import { DOCKER_BUILD_ACTION, DockerBuildAnswer, MessageRequest } from "@/entrypoints/types/messageRequest.ts";

// The popup is a page of the extension, so its scripts always come from the
// disk — the image that just started. The background does not: Chromium keeps
// the script of an unpacked extension's service worker in the profile, takes
// the extension as already installed on every start and goes on running the
// first installation's code, whatever the manifest's version says (measured,
// see docker/README.md). This is what gets the two to agree again, in two
// steps, the second of which the container takes:
//
// 1. the popup asks the background which build it is and, when it is an older
//    one, reloads the extension — the same path as the Reload button of the
//    browser's own developer mode;
// 2. that reload unregisters the older background and, in this Chromium, also
//    switches the unpacked extension off until the next start, so the reload on
//    its own would only cost the owner a dead extension. The reloading event
//    below is what tells the notifier, which asks the entrypoint to restart the
//    browser a few seconds later (docker/notifier.py, docker/entrypoint.sh):
//    the start that follows is what registers the background on the disk
//    (measured).
//
// Both steps keep `chrome.storage.local`, so the stores switched on, the
// schedule and the counter stay.
//
// A new extension identity (another directory, another id) would do it too, and
// is what not to do: the popup's settings are per id, so every image would put
// its owner back to a fresh install.
//
// Docker builds only: the store build ships a fixed version and travels through
// the store's own update, which is the identity change it needs.

// Where the reloads of this build are counted: {build, count}.
export const BACKGROUND_CHECK_KEY = "dockerBackgroundCheck";

// The service worker may not be up yet when the popup loads, so a question that
// got no answer is asked again. Three times, a second apart.
export const ASKS = 3;
export const ASK_INTERVAL_MS = 1_000;

// At most two reloads per build. A reload closes every page of the extension,
// the popup included, so the second one only happens when the popup is opened
// again (the tab that holds the window, the browser's next start) and the
// background is still an older build: it covers a reload Chromium interrupted.
// Past that the notifier's "BUILD MISMATCH" is what tells the owner
// (docker/notifier.py), and reloading in a loop would only close pages.
export const MAX_RELOADS = 2;

// A claim run must not be cut in half by the reload. One that outlasts this
// wait is left to end on its own, and the reload goes on anyway: the run ends
// with the browser either way.
export const CLAIM_WAIT_MS = 10 * 60_000;
export const CLAIM_POLL_MS = 10_000;

// Set to ask the background and reload the extension; the two are the only
// things this does outside a test.
export interface BackgroundCheckDeps {
    sleep: (ms: number) => Promise<void>;
    reload: () => void;
    // Tells the notifier that the extension is about to be reloaded, and says
    // whether it took the news: only a 2xx is true (dockerNotify.ts's
    // dockerNotifyAndWait, docker/notifier.py).
    notify: (event: DockerEvent) => Promise<boolean>;
}

const defaultDeps: BackgroundCheckDeps = {
    sleep: (ms) => new Promise((resolve) => setTimeout(resolve, ms)),
    reload: () => browser.runtime.reload(),
    notify: (event) => dockerNotifyAndWait(event),
};

// Called as the popup opens (see popup/main.tsx); does nothing in the store
// build. Never throws: a failed reload or a storage error must not keep the
// popup from showing.
export async function checkBackgroundBuild(deps: Partial<BackgroundCheckDeps> = {}): Promise<void> {
    if (!isDockerBuild) return;
    const sleep = deps.sleep ?? defaultDeps.sleep;
    const reload = deps.reload ?? defaultDeps.reload;
    const notify = deps.notify ?? defaultDeps.notify;
    try {
        const running = await askBackgroundBuild(sleep);
        // Same code: the browser is running this image's background.
        if (running === dockerBuild) return;

        const attempt = (await reloadsFor(dockerBuild)) + 1;
        if (attempt > MAX_RELOADS) {
            // Written once, not at every popup: from here the notifier's
            // "BUILD MISMATCH" is the warning (docker/notifier.py), and the
            // record of the spent reloads stays as the last one left it.
            if (attempt === MAX_RELOADS + 1) {
                await setStorageItem(BACKGROUND_CHECK_KEY, {build: dockerBuild, count: attempt});
                await logActivity(`docker: the background ${describeRunning(running)}, the popup is build ${dockerBuild}: no reload left for this build (docker/README.md)`);
            }
            return;
        }

        await waitForClaimRun(sleep);
        const line = `docker: the background ${describeRunning(running)}, the popup is build ${dockerBuild}: reloading the extension (attempt ${attempt} of ${MAX_RELOADS})`;
        // The notifier hears first, and is waited for: the reload alone leaves
        // this Chromium's extension switched off, so what puts the image's
        // background in place is the browser restart the notifier asks the
        // container for (docker/notifier.py). With no answer, the reload would
        // only cost the owner a dead extension: nothing is reloaded, the log
        // says why, and the notifier's "BUILD MISMATCH" is the warning.
        if (!(await notify({type: "reloading", build: dockerBuild, message: line}))) {
            await logActivity(`docker: the background ${describeRunning(running)}, the popup is build ${dockerBuild}: the notifier did not answer, so the extension was not reloaded; without the browser restart it asks for, a reload would leave it switched off (docker/README.md)`);
            return;
        }

        await setStorageItem(BACKGROUND_CHECK_KEY, {build: dockerBuild, count: attempt});
        await logActivity(line);
        reload();
    } catch (error) {
        console.warn("Checking the background's build failed:", error);
    }
}

// The build the background says it is, asked until it answers (it may still be
// starting), or "" when it never did: an older background does not know the
// message at all, and answers nothing.
async function askBackgroundBuild(sleep: (ms: number) => Promise<void>): Promise<string> {
    for (let attempt = 0; attempt < ASKS; attempt++) {
        if (attempt > 0) await sleep(ASK_INTERVAL_MS);
        try {
            const answer = await browser.runtime.sendMessage({
                target: "background",
                action: DOCKER_BUILD_ACTION,
            } satisfies MessageRequest) as Partial<DockerBuildAnswer> | undefined;
            return typeof answer?.build === "string" ? answer.build : "";
        } catch {
            // No receiver yet: the worker was not up. Ask again.
        }
    }
    return "";
}

// How many times this build has already reloaded the extension; a record of
// another build's is a new start (every image brings a new number).
async function reloadsFor(build: string): Promise<number> {
    const stored = await getStorageItem<unknown>(BACKGROUND_CHECK_KEY);
    const record = stored as { build?: unknown; count?: unknown } | null;
    if (record?.build !== build || typeof record.count !== "number" || record.count < 0) return 0;
    return record.count;
}

async function waitForClaimRun(sleep: (ms: number) => Promise<void>): Promise<void> {
    if (!(await isClaiming())) return;
    for (let waited = 0; waited < CLAIM_WAIT_MS; waited += CLAIM_POLL_MS) {
        await sleep(CLAIM_POLL_MS);
        if (!(await isClaiming())) return;
    }
    await logActivity(`docker: a claim run is still going after ${CLAIM_WAIT_MS / 60_000} min: reloading the extension anyway, which ends it`);
}

async function isClaiming(): Promise<boolean> {
    return await getStorageItem<unknown>("isClaiming") === true;
}

function describeRunning(build: string): string {
    return build ? `runs code build ${build}` : "did not say which build it is";
}
