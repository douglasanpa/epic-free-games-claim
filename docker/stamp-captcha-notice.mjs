#!/usr/bin/env node
// Puts the Docker image's own words in the captcha banner, and only there: a
// store build never runs this (see docker/Dockerfile, and the SHA-256 of the
// store bundles in docker/README.md).
//
// The banner is the extension's text (public/_locales/<locale>/messages.json,
// key captchaNotice), and the image adds one sentence to it: a tap takes the
// banner away (entrypoints/utils/captchaNotice.ts does the hiding, in the
// Docker build only). Writing that sentence into public/_locales would change
// every store bundle's _locales/*/messages.json, which is why it goes into the
// built copy instead, after `wxt build`.
//
// Only the English catalog: the browser this image runs is started with
// --lang=en-US (docker/entrypoint.sh), so English is the catalog it serves.
//
//   node docker/stamp-captcha-notice.mjs dist/chrome-mv3/_locales/en/messages.json
//   -> "captchaNotice": "Free Game Claimer: solve the captcha and the claim
//      will finish by itself. Tap this notice and it goes away."
//
// Node only, no dependencies: the build stage runs it straight after the
// manifest stamp.

import { readFile, writeFile } from "node:fs/promises";

const KEY = "captchaNotice";
// Says what a tap does, and no more: the banner comes back with the next
// captcha, and the tab keeps its mark either way.
const TAP_SENTENCE = "Tap this notice and it goes away."

function fail(message) {
  console.error(`stamp-captcha-notice: ${message}`);
  process.exit(1);
}

const [catalogPath] = process.argv.slice(2);
if (!catalogPath) {
  fail(`usage: ${process.argv[1]} <_locales/en/messages.json>`);
}

const catalog = JSON.parse(await readFile(catalogPath, "utf8"));
const entry = catalog[KEY];
if (!entry || typeof entry.message !== "string" || entry.message === "") {
  fail(`${catalogPath} has no ${KEY} text to add the tap sentence to`);
}

if (!entry.message.includes(TAP_SENTENCE)) {
  entry.message = `${entry.message} ${TAP_SENTENCE}`;
}
// The image's browsers are English, so the sentence is added as written; other
// catalogs are left as the store build has them.
await writeFile(catalogPath, `${JSON.stringify(catalog, null, 2)}\n`, "utf8");
console.log(`stamp-captcha-notice: ${KEY} says a tap hides it`);
