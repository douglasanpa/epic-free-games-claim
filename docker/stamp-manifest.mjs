#!/usr/bin/env node
// Puts the image's build number in the built extension's manifest, and only
// there: a store build never runs this (see docker/Dockerfile, and the SHA-256
// of the store manifests in docker/README.md).
//
// Chromium keeps the script of an unpacked extension's service worker in the
// profile -- /data, in this container, which outlives every image -- and treats
// the manifest's version as the code's identity. Every image shipped 4.2.0, so
// the browser never saw a change and kept running the background of the first
// installation: the store notices it sent never reached the notifier, and none
// of the fixes since arrived. A fourth number that follows every build is how
// the browser is told the code changed.
//
//   node docker/stamp-manifest.mjs dist/chrome-mv3/manifest.json 200
//   -> "version": "4.2.0.200"
//      "version_name": "4.2.0 (docker build 200)"
//
// Node only, no dependencies: the build stage runs it straight after `wxt build`.

import { readFile, writeFile } from "node:fs/promises";

// Chromium's own limit for one part of a version: "a 1-4 dot-separated
// integers each between 0 and 65535, and may not start with 0".
const MAX_PART = 65535;

function fail(message) {
  console.error(`stamp-manifest: ${message}`);
  process.exit(1);
}

/** True when `version` is 1 to 4 parts, each an integer from 0 to MAX_PART. */
function isVersion(version) {
  const parts = String(version).split(".");
  return parts.length >= 1
    && parts.length <= 4
    && parts.every((part) => /^(0|[1-9][0-9]*)$/.test(part) && Number(part) <= MAX_PART);
}

const [manifestPath, rawBuild] = process.argv.slice(2);
if (!manifestPath || rawBuild === undefined) {
  fail(`usage: ${process.argv[1]} <manifest.json> <build id>`);
}

const build = rawBuild.trim();
if (!/^(0|[1-9][0-9]*)$/.test(build) || Number(build) > MAX_PART) {
  fail(`the build id must be an integer from 0 to ${MAX_PART}, not "${rawBuild}"`);
}

const manifest = JSON.parse(await readFile(manifestPath, "utf8"));
const generated = String(manifest.version ?? "");
// The first three parts are the store build's own version; a fourth would be
// left over from an earlier run of this script.
const parts = generated.split(".");
if (parts.length < 3 || !isVersion(parts.slice(0, 3).join("."))) {
  fail(`the generated version "${generated}" is not three numbers, so there is nothing to add a build number to`);
}

const storeVersion = parts.slice(0, 3).join(".");
const version = `${storeVersion}.${build}`;
const versionName = `${storeVersion} (docker build ${build})`;

if (!isVersion(version)) {
  fail(`"${version}" is not a version Chromium accepts (1-4 parts, each 0 to ${MAX_PART})`);
}

manifest.version = version;
manifest.version_name = versionName;
await writeFile(manifestPath, `${JSON.stringify(manifest, null, 2)}\n`, "utf8");
console.log(`stamp-manifest: ${versionName} -> version ${version}`);
