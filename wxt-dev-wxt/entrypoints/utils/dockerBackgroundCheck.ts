import { browser } from "wxt/browser";
import { getStorageItem, setStorageItem } from "@/entrypoints/hooks/useStorage.ts";
import { logActivity } from "@/entrypoints/utils/activityLog.ts";
import { dockerBuild, isDockerBuild } from "@/entrypoints/utils/dockerNotify.ts";
import { DOCKER_BUILD_ACTION, DockerBuildAnswer, MessageRequest } from "@/entrypoints/types/messageRequest.ts";

// The popup is a page of the extension, so its scripts always come from the
// disk — the image that just started. The background does not: Chromium keeps
// the script of an unpacked extension's service worker in the profile, takes
// the extension as already installed on every start and goes on running the
// first installation's code, whatever the manifest's version says (measured,
// see docker/README.md). This is what gets the two to agree again: the popup
// asks the background which build it is and, when it is an older one, reloads
// the extension — the same path as the Reload button of the browser's own
// developer mode, where Chromium unloads the extension, unregisters the
// service worker and registers it again from the disk. `chrome.storage.local`
// is kept, so the stores switched on, the schedule and the counter stay.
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
}

const defaultDeps: BackgroundCheckDeps = {
    sleep: (ms) => new Promise((resolve) => setTimeout(resolve, ms)),
    reload: () => browser.runtime.reload(),
};

// Called as the popup opens (see popup/main.tsx); does nothing in the store
// build. Never throws: a failed reload or a storage error must not keep the
// popup from showing.
export async function checkBackgroundBuild(deps: Partial<BackgroundCheckDeps> = {}): Promise<void> {
    if (!isDockerBuild) return;
    const sleep = deps.sleep ?? defaultDeps.sleep;
    const reload = deps.reload ?? defaultDeps.reload;
    try {
        const running = await askBackgroundBuild(sleep);
        // Same code: the browser is running this image's background.
        if (running === dockerBuild) return;

        const attempt = (await reloadsFor(dockerBuild)) + 1;
        if (attempt > MAX_RELOADS) {
            // Counted as well, so the log says this once rather than at every
            // popup: from here the notifier's "BUILD MISMATCH" is the warning
            // (docker/notifier.py).
            await setStorageItem(BACKGROUND_CHECK_KEY, {build: dockerBuild, count: attempt});
            if (attempt === MAX_RELOADS + 1) {
                await logActivity(`docker: the background ${describeRunning(running)}, the popup is build ${dockerBuild}: no reload left for this build (docker/README.md)`);
            }
            return;
        }

        await waitForClaimRun(sleep);
        await setStorageItem(BACKGROUND_CHECK_KEY, {build: dockerBuild, count: attempt});
        await logActivity(`docker: the background ${describeRunning(running)}, the popup is build ${dockerBuild}: reloading the extension (attempt ${attempt} of ${MAX_RELOADS})`);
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
