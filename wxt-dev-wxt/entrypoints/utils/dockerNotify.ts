import { getStorageItem } from "@/entrypoints/hooks/useStorage.ts";
import { Platforms } from "@/entrypoints/enums/platforms.ts";
import { FreeGame } from "@/entrypoints/types/freeGame.ts";
import { epicProductKey } from "@/entrypoints/utils/epicGames.ts";

// Telling the owner about a claim, and about a store that needs them, when
// nobody is watching the browser: the Docker image loads this build in a
// container (see docker/README.md) and sends events to the notifier beside it
// (docker/notifier.py), which prints them, relays them to Telegram and/or a
// webhook, and throttles repeats.
//
// A store build is untouched: the Docker build sets WXT_DOCKER=1, and nothing
// here does anything without it. Nothing in here decides anything about a
// claim — a failed or missing notifier is swallowed.
export type DockerEventType = "started" | "claimed" | "needs_user" | "run_finished" | "reloading";

export interface DockerEvent {
    type: DockerEventType;
    // The store, as the popup names it ("Epic", "Prime Gaming", …).
    store?: string;
    // A claimed game's title, when the store's list has it.
    title?: string;
    // The reason for "needs_user", or a run's summary.
    message?: string;
    url?: string;
    // Which build of the image this code came from (see dockerBuild), so the
    // notifier can tell whether the browser runs the background it shipped.
    build?: string;
}

// The notifier beside the browser (see docker/notifier.py). Only the Docker
// build declares it as a host permission (see wxt.config.ts).
export const DOCKER_NOTIFIER_URL = "http://127.0.0.1:8765/event";

// The image's build stage sets it; WXT exposes WXT_* variables to the code.
export const isDockerBuild: boolean = import.meta.env.WXT_DOCKER === "1";

// Which build of the image this code came from: the number the build stage puts
// in the manifest's version (see docker/Dockerfile and docker/stamp-manifest.mjs),
// empty outside it. It travels in the "started" event, and docker/notifier.py
// compares it with the build id the image carries: a browser still running an
// older background says so in the container's log.
export const dockerBuild: string = import.meta.env.WXT_DOCKER_BUILD ?? "";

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

// How long the "reloading" event waits for the notifier's answer: it has to
// come back before the popup closes itself (dockerBackgroundCheck.ts).
export const NOTIFIER_ANSWER_TIMEOUT_MS = 3_000;

// The one event whose answer matters. `reloading` tells the notifier that the
// popup is about to reload the extension, and the notifier asks the container's
// entrypoint to restart the browser, which is what gets the image's background
// into place (docker/notifier.py, docker/README.md). Only a 2xx means it heard:
// a reload without it leaves the extension switched off until the next browser
// start, so the caller waits, at most NOTIFIER_ANSWER_TIMEOUT_MS, and does not
// reload otherwise. Never throws: false is every other outcome.
export async function dockerNotifyAndWait(event: DockerEvent, timeoutMs = NOTIFIER_ANSWER_TIMEOUT_MS): Promise<boolean> {
    if (!isDockerBuild) return false;
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    try {
        const response = await fetch(DOCKER_NOTIFIER_URL, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(event),
            signal: controller.signal,
        });
        return response.ok;
    } catch {
        // A notifier that is down, refused the event or was too slow.
        return false;
    } finally {
        clearTimeout(timer);
    }
}

// Each store's list, as the background stores it (see background.ts's
// GAME_LIST_KEYS): the only place a claimed game's title is known once its
// claim tab has closed. A function, not a constant: the popup imports this
// module for isDockerBuild, and the store build's minifier leaves the computed
// keys of an unused object behind in it.
function gameListKeys(): Record<Platforms, string> {
    return {
        [Platforms.Epic]: "epicGames",
        [Platforms.Steam]: "steamGames",
        [Platforms.GOG]: "gogGames",
        [Platforms.IndieGala]: "indieGalaGames",
        [Platforms.PrimeGaming]: "primeGamingGames",
    };
}

// A claim tab reports its own address; the title comes from the store's list,
// or from that address when the list no longer has the game. A notice never
// goes out without something naming the game.
export async function notifyClaimed(platform: Platforms, url: string | undefined): Promise<void> {
    if (!isDockerBuild) return;
    let listed: string | undefined;
    try {
        listed = await listedTitle(platform, url);
    } catch {
        // An unreadable list only costs the list's title.
    }
    dockerNotify({ type: "claimed", store: platform, title: listed ?? titleFromAddress(platform, url), url: addressWithoutQuery(url) });
}

async function listedTitle(platform: Platforms, url: string | undefined): Promise<string | undefined> {
    const key = pageKey(platform, url);
    if (!key) return undefined;
    const listed = await getStorageItem<FreeGame[]>(gameListKeys()[platform]);
    if (!Array.isArray(listed)) return undefined;
    return listed.find((game) => typeof game?.title === "string" && pageKey(platform, game.link) === key)?.title;
}

// What identifies a game's page, so a claim tab can be matched against the
// store's list: Epic's product key, Steam's app/sub/bundle id, and otherwise
// the path without its locale and trailing slash. The list and the claim tab
// spell the same game differently — the background builds Epic's link with the
// locale ("/en-US/p/<slug>"), and the tab lands on "/p/<slug>?lang=en-US" (see
// epicProductKey) — so comparing the two addresses as they are matches nothing.
function pageKey(platform: Platforms, url: string | undefined): string | null {
    if (platform === Platforms.Epic) return epicProductKey(url ?? "");
    if (platform === Platforms.Steam) {
        // "/app/204450/Call_of_Juarez_Gunslinger/", and Steam's own redirects
        // ("/agecheck/app/204450/", a renamed slug) that keep only the id.
        const match = /(?:^|\/)(app|sub|bundle)\/(\d+)(?:\/|$)/.exec(pagePath(url) ?? "");
        return match ? `${match[1]}/${match[2]}` : null;
    }
    const segments = gamePath(url);
    // A store's own page (its hub, its claims page) names no game, and every
    // listed game of a store that claims on one page carries that page's link.
    return namedSegment(segments) ? segments.join("/") : null;
}

// A readable name from the address itself, for a game the store's list doesn't
// have: Epic's product slug, otherwise the last part of the path that names the
// game rather than the store's hub.
function titleFromAddress(platform: Platforms, url: string | undefined): string | undefined {
    if (platform === Platforms.Epic) {
        const slug = epicProductKey(url ?? "")?.split("/")[1];
        // The free-games hub a game without a slug falls back to names no game.
        return slug ? readableName(slug) : undefined;
    }
    const slug = namedSegment(gamePath(url));
    return slug ? readableName(slug) : undefined;
}

// The parts of a store's path that name its own hub rather than a game (Prime
// Gaming's claims page, GOG's homepage): a notice "claimed: Prime Gaming: home"
// would say less than one without a title.
const HUB_SEGMENTS = new Set(["home", "claims", "login", "signin", "account", "store", "free-games", "freebies", "giveaway"]);

// The path's last part, when it names a game: Epic's "/p/<slug>" and Steam's
// ids are read by their own rules above.
function namedSegment(segments: readonly string[]): string | undefined {
    const last = segments[segments.length - 1];
    return last && !HUB_SEGMENTS.has(last.toLowerCase()) ? last : undefined;
}

// "skull-and-bones--deluxe-edition" -> "skull and bones deluxe edition": the
// store's own words, apart from the capitals a URL can't carry.
function readableName(slug: string): string | undefined {
    return slug.replace(/[-_]+/g, " ").replace(/\s+/g, " ").trim() || undefined;
}

// The stores' paths start with a language code ("/en-US", "/en", "/pt-BR"),
// never a game's slug: what follows it is the page.
const LOCALE_SEGMENT = /^[a-z]{2}(?:[-_][a-z]{2,4})?$/i;

// The path's own segments, locale and empty ones left out, so the same page
// written both ways matches. A path that is only a locale names no game.
function gamePath(url: string | undefined): string[] {
    const path = pagePath(url);
    if (!path) return [];
    const segments = path.split("/").filter((segment) => segment.length > 0);
    return segments.length > 0 && LOCALE_SEGMENT.test(segments[0]) ? segments.slice(1) : segments;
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
