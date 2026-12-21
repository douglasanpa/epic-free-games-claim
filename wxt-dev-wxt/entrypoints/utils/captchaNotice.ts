// What a store page shows while a captcha waits for the user (see
// epic.content.ts): a small banner saying what to do, and a mark on the tab's
// title so the tab stands out. Both go when the captcha does, or when the
// claim gives up waiting: the title is never left changed.

// The Docker image's switch, read here instead of from dockerNotify.ts: a
// second module sharing that module's exported binding makes the store build's
// minifier keep it as a runtime constant, and the store bundle comes out
// different from the one the stores ship (docker/README.md has its SHA-256).
// Read here, a store build folds it to false on its own, and the one function
// that depends on it goes with it.
const isDockerBuild: boolean = import.meta.env.WXT_DOCKER === "1";

export const CAPTCHA_NOTICE_ID = "free-game-claimer-captcha-notice";

// Above any layer a page uses; the captcha itself sits mid-page.
const TOP_LAYER = "2147483647";

export interface CaptchaNotice {
    remove(): void;
}

// Inline, so the page's own styles can't restyle or hide it: a small pill at
// the top edge that takes clicks only on itself.
function styleBanner(banner: HTMLElement): void {
    Object.assign(banner.style, {
        position: "fixed",
        top: "8px",
        left: "50%",
        transform: "translateX(-50%)",
        zIndex: TOP_LAYER,
        maxWidth: "min(90vw, 520px)",
        boxSizing: "border-box",
        padding: "8px 14px",
        borderRadius: "8px",
        background: "#1f2937",
        color: "#ffffff",
        font: "600 14px/1.4 system-ui, -apple-system, sans-serif",
        textAlign: "center",
        boxShadow: "0 4px 16px rgba(0, 0, 0, 0.35)",
        pointerEvents: "auto",
    } satisfies Partial<CSSStyleDeclaration>);
}

// As browsers read document.title back: whitespace stripped and collapsed,
// so a mark on an empty title reads "⚠ Captcha ·", without its last space.
function asRead(title: string): string {
    return title.replace(/\s+/g, " ").trim();
}

// In the Docker image (docker/README.md) one tap or click takes the banner
// away. Its owner solves captchas from a phone, where the page is zoomed in
// and a banner that stays put sat on top of the captcha's own instructions;
// the tab's mark stays either way, so the tab is still the one to open. The
// store build keeps a banner nobody can close, and its minifier drops this
// whole function with isDockerBuild's false constant (the same switch
// dockerNotify.ts is gated on). Never throws: a tap is not worth an error.
function dismissOnTap(banner: HTMLElement): void {
    if (!isDockerBuild) return;
    banner.addEventListener("click", () => banner.remove());
}

export function showCaptchaNotice(doc: Document, message: string, titlePrefix: string): CaptchaNotice {
    doc.getElementById(CAPTCHA_NOTICE_ID)?.remove();
    const banner = doc.createElement("div");
    banner.id = CAPTCHA_NOTICE_ID;
    banner.setAttribute("role", "status");
    banner.textContent = message;
    styleBanner(banner);
    (doc.body ?? doc.documentElement).append(banner);
    dismissOnTap(banner);

    const mark = asRead(titlePrefix);
    const withoutMark = (title: string) => asRead(title).startsWith(mark) ? asRead(asRead(title).slice(mark.length)) : null;
    const original = withoutMark(doc.title) ?? doc.title;
    const marked = `${titlePrefix}${original}`;
    doc.title = marked;

    return {
        remove() {
            banner.remove();
            // A title the page set meanwhile stays, minus the mark if it kept it.
            if (asRead(doc.title) === asRead(marked)) doc.title = original;
            else doc.title = withoutMark(doc.title) ?? doc.title;
        },
    };
}
