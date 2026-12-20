import { execFileSync, execSync } from "node:child_process";
import { existsSync } from "node:fs";
import { mkdir, readFile, rm, stat } from "node:fs/promises";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { setTimeout as delay } from "node:timers/promises";

import { normalizeReleaseVersion } from "./release-utils.mjs";

/**
 * Package the Safari Web Extension into a notarized macOS app archive.
 *
 * Safari does not load a raw manifest.json package. The extension must be
 * wrapped in the converter-generated Xcode project, built into an .app,
 * optionally signed + notarized, and then shipped as a .dmg or .zip.
 *
 * Usage:
 *   node scripts/package-safari.mjs                          # build + convert + sign (ad-hoc) + dmg
 *   node scripts/package-safari.mjs --no-build               # reuse existing dist-safari/
 *   node scripts/package-safari.mjs --no-convert             # reuse existing safari-project/
 *   node scripts/package-safari.mjs --no-package             # stop after xcodebuild
 *   node scripts/package-safari.mjs --format zip             # .zip instead of .dmg
 *   node scripts/package-safari.mjs --configuration Debug   # build Debug config
 *   node scripts/package-safari.mjs --notarize               # Developer ID sign + notarize + staple
 *
 * Signing / notarization inputs come from the same environment variables the
 * release workflow uses:
 *   APPLE_SIGNING_IDENTITY  "Developer ID Application: ..." (defaults to ad-hoc "-")
 *   APPLE_TEAM_ID           Apple Developer team id
 *   APPLE_NOTARY_USER       Apple ID used for notarytool
 *   APPLE_NOTARY_PASSWORD   App-specific password for notarytool
 */

const root = resolve(import.meta.dirname, "..");
const distDir = resolve(root, "dist-safari");

function flagValue(name) {
  const index = process.argv.indexOf(`--${name}`);
  if (index === -1) return null;
  const value = process.argv[index + 1];
  if (!value) throw new Error(`--${name} requires a value`);
  return value;
}

const skipBuild = process.argv.includes("--no-build");
const skipConvert = process.argv.includes("--no-convert");
const skipPackage = process.argv.includes("--no-package");
const notarize = process.argv.includes("--notarize");
const archiveVersionInput = flagValue("archive-version");
const format = (flagValue("format") ?? "dmg").toLowerCase();
const configuration = flagValue("configuration") ?? "Release";
const projectLocation = resolve(
  root,
  flagValue("project-location") ?? "safari-project",
);
const signIdentity =
  process.env.APPLE_SIGNING_IDENTITY || flagValue("sign-identity") || "-";
const teamId = process.env.APPLE_TEAM_ID || flagValue("team-id") || "";
const notaryProfile = process.env.APPLE_NOTARY_KEYCHAIN_PROFILE;
const notaryKeychain = process.env.APPLE_NOTARY_KEYCHAIN;

/** Versioned artifact name, exported for unit tests. */
export function makeSafariArtifactName(version, artifactFormat) {
  return `openbiliclaw-extension-${normalizeReleaseVersion(version)}-safari.${artifactFormat}`;
}

/** Retry only temporary Apple ticket transport failures; validation must still succeed. */
export async function stapleNotarizationTicket(staplePath, {
  run = execFileSync,
  wait = delay,
  warn = console.warn,
} = {}) {
  const backoff = [5000, 15000, 30000];
  for (const operation of ["staple", "validate"]) {
    for (let attempt = 0; ; attempt += 1) {
      try {
        const output = run("xcrun", ["stapler", operation, staplePath], {
          encoding: "utf8", timeout: 60000,
        });
        if (output) console.log(String(output));
        break;
      } catch (error) {
        const detail = `${error.stdout ?? ""}\n${error.stderr ?? ""}`;
        const transient = error.code === "ETIMEDOUT" || (error.status === 68 &&
          /NSURLErrorDomain Code=-(?:1001|1005|1009)\b|network connection was lost|connection reset|timed out|HTTP[^\n]*(?:429|502|503|504)/i.test(detail));
        if (!transient || attempt >= backoff.length) throw error;
        warn(`Apple ticket ${operation} transport failed; retry ${attempt + 1}/${backoff.length}`);
        await wait(backoff[attempt]);
      }
    }
  }
}

async function notarizeAndStaple(archivePath, staplePath) {
  const auth = notaryProfile
    ? ["--keychain-profile", notaryProfile,
       ...(notaryKeychain ? ["--keychain", notaryKeychain] : [])]
    : ["--apple-id", process.env.APPLE_NOTARY_USER,
       "--password", process.env.APPLE_NOTARY_PASSWORD, "--team-id", teamId];
  const result = JSON.parse(execFileSync("xcrun", [
    "notarytool", "submit", archivePath, ...auth,
    "--wait", "--timeout", "90m", "--output-format", "json",
  ], { encoding: "utf8" }));
  console.log(`Notarization ${result.id}: ${result.status}`);
  if (result.status !== "Accepted") {
    execFileSync("xcrun", ["notarytool", "log", result.id, ...auth], {
      stdio: "inherit",
    });
    throw new Error(`Apple rejected Safari notarization: ${result.status}`);
  }
  console.log("\nStapling notarization ticket...");
  await stapleNotarizationTicket(staplePath);
}

/** Reject validly signed but unregistrable/debuggable Safari bundles. */
export function assertSafariSigningEntitlements(entitlements, bundleName) {
  if (entitlements["com.apple.security.app-sandbox"] !== true) {
    throw new Error(`${bundleName} is missing the required App Sandbox entitlement`);
  }
  if (entitlements["com.apple.security.get-task-allow"] === true) {
    throw new Error(`${bundleName} unexpectedly allows debugger attachment`);
  }
}

function verifySafariBundleEntitlements(bundlePath) {
  const plist = execFileSync("codesign", ["-d", "--entitlements", ":-", bundlePath], {
    stdio: ["ignore", "pipe", "ignore"],
  });
  const entitlements = plist.length ? JSON.parse(execFileSync(
    "plutil", ["-convert", "json", "-o", "-", "--", "-"],
    { input: plist, encoding: "utf8" },
  )) : {};
  assertSafariSigningEntitlements(entitlements, bundlePath);
}

async function packageSafari() {
  if (!["dmg", "zip"].includes(format)) {
    throw new Error("--format must be dmg or zip");
  }
  if (notarize && !teamId) {
    throw new Error("--notarize requires APPLE_TEAM_ID (or --team-id)");
  }
  if (
    notarize &&
    !notaryProfile &&
    (!process.env.APPLE_NOTARY_USER || !process.env.APPLE_NOTARY_PASSWORD)
  ) {
    throw new Error(
      "--notarize requires APPLE_NOTARY_USER and APPLE_NOTARY_PASSWORD",
    );
  }

  // --- 1. Build dist-safari/ --------------------------------------------
  if (!skipBuild) {
    console.log("Building Safari extension...");
    execSync("npm run build:safari", { cwd: root, stdio: "inherit" });
  }

  if (!existsSync(resolve(distDir, "manifest.json"))) {
    throw new Error(
      "dist-safari/manifest.json not found — run `npm run build:safari` first",
    );
  }

  // --- 2. Convert to Xcode project --------------------------------------
  if (!skipConvert) {
    console.log("\nConverting Safari extension to Xcode project...");
    execSync(
      [
        "npm",
        "run",
        "convert:safari",
        "--",
        "--no-build",
        "--project-location",
        projectLocation,
      ].join(" "),
      { cwd: root, stdio: "inherit" },
    );
  }

  const xcodeProject = resolve(
    projectLocation,
    "OpenBiliClaw",
    "OpenBiliClaw.xcodeproj",
  );
  if (!existsSync(xcodeProject)) {
    throw new Error(
      `Xcode project not found at ${xcodeProject} — run \`npm run convert:safari\` first`,
    );
  }

  // --- 3. xcodebuild ------------------------------------------------------
  // Keep DerivedData inside the ignored safari-project/ directory so a local
  // package run never pollutes ~/Library/Developer/Xcode/DerivedData.
  const derivedData = resolve(projectLocation, "derived-data");
  await rm(derivedData, { recursive: true, force: true });

  console.log(
    `\nBuilding macOS app (${configuration}, identity: ${signIdentity})...`,
  );
  const xcodeArgs = [
    "-project",
    xcodeProject,
    "-scheme",
    "OpenBiliClaw (macOS)",
    "-configuration",
    configuration,
    "-destination",
    "platform=macOS",
    "-derivedDataPath",
    derivedData,
    "CODE_SIGN_STYLE=Manual",
    `CODE_SIGN_IDENTITY=${signIdentity}`,
    "CODE_SIGNING_REQUIRED=YES",
    "CODE_SIGNING_ALLOWED=YES",
    // Disabling injected debugging access also removes the converter's App
    // Sandbox settings. Explicit per-target files restore only its intended rights.
    "CODE_SIGN_INJECT_BASE_ENTITLEMENTS=NO",
    `CODE_SIGN_ENTITLEMENTS=${resolve(root, "scripts", "safari-signing", "$(PRODUCT_NAME).entitlements")}`,
    "ENABLE_HARDENED_RUNTIME=YES",
  ];
  if (teamId) {
    xcodeArgs.push(`DEVELOPMENT_TEAM=${teamId}`);
  }
  if (notarize) {
    xcodeArgs.push("OTHER_CODE_SIGN_FLAGS=--timestamp");
  }
  execFileSync("xcodebuild", xcodeArgs, { stdio: "inherit" });

  const appPath = resolve(
    derivedData,
    "Build",
    "Products",
    configuration,
    "OpenBiliClaw.app",
  );
  if (!existsSync(appPath)) {
    throw new Error(
      `xcodebuild finished but the app was not found at ${appPath}`,
    );
  }

  execFileSync("codesign", ["--verify", "--deep", "--strict", appPath], {
    stdio: "inherit",
  });
  verifySafariBundleEntitlements(appPath);
  verifySafariBundleEntitlements(resolve(
    appPath, "Contents", "PlugIns", "OpenBiliClaw Extension.appex",
  ));

  // --- 4. Notarize + staple ----------------------------------------------
  if (notarize) {
    const notaryZip = resolve(projectLocation, "notarize.zip");
    await rm(notaryZip, { force: true });
    console.log("\nSubmitting app for notarization...");
    execFileSync(
      "ditto",
      ["-c", "-k", "--sequesterRsrc", "--keepParent", appPath, notaryZip],
      { stdio: "inherit" },
    );
    await notarizeAndStaple(notaryZip, appPath);
    await rm(notaryZip, { force: true });
  }

  // --- 5. Package ----------------------------------------------------------
  if (skipPackage) {
    console.log(`\nSkipping archive packaging (app at ${appPath})`);
    await rm(derivedData, { recursive: true, force: true });
    return;
  }

  const manifest = JSON.parse(
    await readFile(resolve(root, "manifest.json"), "utf-8"),
  );
  const version = normalizeReleaseVersion(
    archiveVersionInput ?? manifest.version,
  );
  const outName = makeSafariArtifactName(version, format);
  const outPath = resolve(root, outName);
  await mkdir(root, { recursive: true });
  await rm(outPath, { force: true });

  console.log(`\nPackaging ${outName}...`);
  if (format === "dmg") {
    execFileSync(
      "hdiutil",
      [
        "create",
        "-volname",
        "OpenBiliClaw Safari",
        "-srcfolder",
        appPath,
        "-ov",
        "-format",
        "UDZO",
        outPath,
      ],
      { stdio: "inherit" },
    );
  } else {
    execFileSync(
      "ditto",
      ["-c", "-k", "--sequesterRsrc", "--keepParent", appPath, outPath],
      { stdio: "inherit" },
    );
  }

  if (notarize && format === "dmg") {
    execFileSync("codesign", ["--sign", signIdentity, "--timestamp", outPath], {
      stdio: "inherit",
    });
    await notarizeAndStaple(outPath, outPath);
  }

  const stats = await stat(outPath);
  const sizeKB = (stats.size / 1024).toFixed(1);
  console.log(`\nDone: ${outName} (${sizeKB} KB)`);

  // --- 6. Clean up DerivedData ---------------------------------------------
  await rm(derivedData, { recursive: true, force: true });
}

const isMain =
  import.meta.url === pathToFileURL(process.argv[1] ?? "").href;
if (isMain) {
  await packageSafari();
}
