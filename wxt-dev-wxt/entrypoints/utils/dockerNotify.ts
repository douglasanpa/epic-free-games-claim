import { getStorageItem } from "@/entrypoints/hooks/useStorage.ts";
import { Platforms } from "@/entrypoints/enums/platforms.ts";
import { FreeGame } from "@/entrypoints/types/freeGame.ts";

// Telling the owner about a claim, and about a store that needs them, when
// nobody is watching the browser: the Docker image loads this build in a
// container (see docker/README.md) and sends events to the notifier beside it
// (docker/notifier.py), which prints them, relays them to Telegram and/or a
// webhook, and throttles repeats.
//
// A store build is untouched: the Docker build sets WXT_DOCKER=1, and nothing
// here does anything without it. Nothing in here decides anything about a
// claim — a failed or missing notifier is swallowed.
export type DockerEventType = "started" | "claimed" | "needs_user" | "run_finished";

export interface DockerEvent {
    type: DockerEventType;
    // The store, as the popup names it ("Epic", "Prime Gaming", …).
    store?: string;
    // A claimed game's title, when the store's list has it.
    title?: string;
    // The reason for "needs_user", or a run's summary.
    message?: string;
    url?: string;
}

// The notifier beside the browser (see docker/notifier.py). Only the Docker
// build declares it as a host permission (see wxt.config.ts).
export const DOCKER_NOTIFIER_URL = "http://127.0.0.1:8765/event";

// The image's build stage sets it; WXT exposes WXT_* variables to the code.
export const isDockerBuild: boolean = import.meta.env.WXT_DOCKER === "1";

// Never rejects and never throws: the notifier is optional, and a page being
// claimed from must not wait for it.
export function dockerNotify(event: DockerEvent): void {
    if (!isDockerBuild) return;
    try {
        void fetch(DOCKER_NOTIFIER_URL, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(event),
        }).catch(() => undefined);
    } catch {
        // No notifier, no problem.
    }
}

// Each store's list, as the background stores it (see background.ts's
// GAME_LIST_KEYS): the only place a claimed game's title is known once its
// claim tab has closed.
const GAME_LIST_KEYS: Record<Platforms, string> = {
    [Platforms.Epic]: "epicGames",
    [Platforms.Steam]: "steamGames",
    [Platforms.GOG]: "gogGames",
    [Platforms.IndieGala]: "indieGalaGames",
    [Platforms.PrimeGaming]: "primeGamingGames",
};

// A claim tab reports its own address; the title comes from the store's list.
export async function notifyClaimed(platform: Platforms, url: string | undefined): Promise<void> {
    if (!isDockerBuild) return;
    let title: string | undefined;
    try {
        title = await listedTitle(platform, url);
    } catch {
        // An unreadable list only costs the title.
    }
    dockerNotify({ type: "claimed", store: platform, title, url: addressWithoutQuery(url) });
}

async function listedTitle(platform: Platforms, url: string | undefined): Promise<string | undefined> {
    const path = pagePath(url);
    if (!path) return undefined;
    const listed = await getStorageItem<FreeGame[]>(GAME_LIST_KEYS[platform]);
    if (!Array.isArray(listed)) return undefined;
    return listed.find((game) => typeof game?.title === "string" && pagePath(game.link) === path)?.title;
}

// The page's own address, without its query (a checkout's can carry a token).
function pagePath(url: string | undefined): string | undefined {
    try {
        return new URL(url ?? "").pathname.replace(/\/+$/, "") || undefined;
    } catch {
        return undefined;
    }
}

// What leaves the extension (to a webhook the owner chose) is the page, not
// whatever its query or fragment carried.
function addressWithoutQuery(url: string | undefined): string | undefined {
    try {
        const address = new URL(url ?? "");
        return address.origin + address.pathname;
    } catch {
        return undefined;
    }
}
