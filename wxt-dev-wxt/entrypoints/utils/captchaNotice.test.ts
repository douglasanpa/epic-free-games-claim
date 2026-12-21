import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { CAPTCHA_NOTICE_ID, showCaptchaNotice } from './captchaNotice';

const MESSAGE = 'Free Game Claimer: solve the captcha and the claim will finish by itself.';
const PREFIX = '⚠ Captcha · ';

describe('showCaptchaNotice', () => {
  beforeEach(() => {
    document.title = 'Contractor: The Clean Up Part II | Epic Games Store';
  });

  afterEach(() => {
    document.getElementById(CAPTCHA_NOTICE_ID)?.remove();
  });

  const banner = () => document.getElementById(CAPTCHA_NOTICE_ID);

  it('shows a banner saying what to do, announced to screen readers', () => {
    showCaptchaNotice(document, MESSAGE, PREFIX);

    expect(banner()?.textContent).toBe(MESSAGE);
    expect(banner()?.getAttribute('role')).toBe('status');
  });

  // The captcha sits in the middle of the page: the banner keeps to the top
  // edge, above Epic's own layers, and takes clicks only on itself.
  it('keeps the banner to the top edge, above the page, without covering it', () => {
    showCaptchaNotice(document, MESSAGE, PREFIX);

    const style = banner()!.style;
    expect(style.position).toBe('fixed');
    expect(style.top).toBe('8px');
    expect(Number(style.zIndex)).toBe(2147483647);
    expect(style.pointerEvents).toBe('auto');
    expect(style.maxWidth).not.toBe('');
  });

  it('marks the tab title, so the tab stands out among the others', () => {
    showCaptchaNotice(document, MESSAGE, PREFIX);

    expect(document.title).toBe('⚠ Captcha · Contractor: The Clean Up Part II | Epic Games Store');
  });

  it('removes the banner and gives the title back', () => {
    const notice = showCaptchaNotice(document, MESSAGE, PREFIX);

    notice.remove();

    expect(banner()).toBeNull();
    expect(document.title).toBe('Contractor: The Clean Up Part II | Epic Games Store');
  });

  // Epic's app sets its own titles as the checkout moves on: those are left
  // alone rather than replaced by an older one.
  it("leaves a title the page set meanwhile, and strips the mark if the page kept it", () => {
    const notice = showCaptchaNotice(document, MESSAGE, PREFIX);
    document.title = 'Checkout | Epic Games Store';

    notice.remove();
    expect(document.title).toBe('Checkout | Epic Games Store');

    document.title = 'Store';
    const again = showCaptchaNotice(document, MESSAGE, PREFIX);
    document.title = `${PREFIX}Checkout`;
    again.remove();
    expect(document.title).toBe('Checkout');
  });

  it('shows one banner and one mark however often it is called', () => {
    showCaptchaNotice(document, MESSAGE, PREFIX);
    const notice = showCaptchaNotice(document, MESSAGE, PREFIX);

    expect(document.querySelectorAll(`#${CAPTCHA_NOTICE_ID}`)).toHaveLength(1);
    expect(document.title).toBe('⚠ Captcha · Contractor: The Clean Up Part II | Epic Games Store');

    notice.remove();
    expect(document.title).toBe('Contractor: The Clean Up Part II | Epic Games Store');
  });

  // Browsers strip and collapse whitespace when reading document.title, so
  // a page with no title reads back as "⚠ Captcha ·", without the space.
  it('gives an empty title back, as browsers read titles', () => {
    let stored = '';
    Object.defineProperty(document, 'title', {
      configurable: true,
      get: () => stored.replace(/\s+/g, ' ').trim(),
      set: (value: string) => { stored = value; },
    });
    try {
      const notice = showCaptchaNotice(document, MESSAGE, PREFIX);
      expect(document.title).toBe('⚠ Captcha ·');

      notice.remove();

      expect(document.title).toBe('');
    } finally {
      delete (document as unknown as { title?: string }).title;
    }
  });

  it('can be removed twice', () => {
    const notice = showCaptchaNotice(document, MESSAGE, PREFIX);

    notice.remove();
    notice.remove();

    expect(banner()).toBeNull();
    expect(document.title).toBe('Contractor: The Clean Up Part II | Epic Games Store');
  });
});

// The Docker image's own side of captchaNotice.ts: WXT_DOCKER=1 is read once,
// when the module loads, so each case sets it first and imports the module
// afresh, as dockerNotify.dockerBuild.test.ts does. There one tap takes the
// banner away, because the owner solves captchas from a phone with the page
// zoomed in (docker/README.md). A store build's banner stays, whatever is
// clicked on it.
const TITLE = 'Contractor: The Clean Up Part II | Epic Games Store';

async function loadAs(dockerBuild: boolean) {
  vi.resetModules();
  if (dockerBuild) vi.stubEnv('WXT_DOCKER', '1');
  return import('./captchaNotice');
}

describe('showCaptchaNotice in the Docker build', () => {
  beforeEach(() => {
    document.title = TITLE;
  });

  afterEach(() => {
    document.getElementById(CAPTCHA_NOTICE_ID)?.remove();
    vi.unstubAllEnvs();
    vi.resetModules();
  });

  const banner = () => document.getElementById(CAPTCHA_NOTICE_ID);

  it('hides the banner on one tap, and leaves the tab marked', async () => {
    const { showCaptchaNotice: show } = await loadAs(true);
    const notice = show(document, MESSAGE, PREFIX);

    banner()!.click();

    expect(banner()).toBeNull();
    expect(document.title).toBe(`${PREFIX}${TITLE}`);

    notice.remove();
  });

  it('leaves the banner where it is in the store build', async () => {
    const { showCaptchaNotice: show } = await loadAs(false);
    show(document, MESSAGE, PREFIX);

    banner()!.click();

    expect(banner()?.textContent).toBe(MESSAGE);
  });

  it('removes after the tap without breaking, and gives the title back', async () => {
    const { showCaptchaNotice: show } = await loadAs(true);
    const notice = show(document, MESSAGE, PREFIX);

    banner()!.click();
    expect(() => notice.remove()).not.toThrow();

    expect(banner()).toBeNull();
    expect(document.title).toBe(TITLE);
  });
});
