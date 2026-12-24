import { readFile, stat } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import { dirname, isAbsolute, relative, resolve, sep } from "node:path";

const TARGETS = {
  chrome: {
    manifestPath: "manifest.json",
    assetRoot: ".",
  },
  firefox: {
    manifestPath: "dist-firefox/manifest.json",
    assetRoot: "dist-firefox",
  },
  safari: {
    manifestPath: "dist-safari/manifest.json",
    assetRoot: "dist-safari",
  },
};

function addAsset(assets, value, source) {
  if (typeof value !== "string" || value.trim() === "") {
    throw new Error(`${source} contains an invalid asset path`);
  }
  assets.add(value);
}

/**
 * Return every executable or web-accessible asset referenced by a manifest.
 */
export function collectManifestBuildAssets(manifest) {
  const assets = new Set();

  if (manifest.background?.service_worker !== undefined) {
    addAsset(assets, manifest.background.service_worker, "background.service_worker");
  }
  for (const [index, script] of (manifest.background?.scripts ?? []).entries()) {
    addAsset(assets, script, `background.scripts[${index}]`);
  }
  for (const [entryIndex, contentScript] of (manifest.content_scripts ?? []).entries()) {
    for (const [scriptIndex, script] of (contentScript.js ?? []).entries()) {
      addAsset(
        assets,
        script,
        `content_scripts[${entryIndex}].js[${scriptIndex}]`,
      );
    }
  }

  for (const [entryIndex, resourceEntry] of (
    manifest.web_accessible_resources ?? []
  ).entries()) {
    for (const [resourceIndex, resource] of (resourceEntry.resources ?? []).entries()) {
      addAsset(
        assets,
        resource,
        `web_accessible_resources[${entryIndex}].resources[${resourceIndex}]`,
      );
    }
  }

  if (assets.size === 0) {
    throw new Error("manifest does not reference any generated scripts or WAR assets");
  }
  return [...assets].sort();
}

/** Extract local relative script/stylesheet/icon asset paths from a popup HTML file. */
export function collectPopupHtmlAssets(htmlContent, htmlRelativePath = "popup/popup.html") {
  const htmlDir = dirname(htmlRelativePath);
  const assets = new Set();
  const tagPattern = /<(?:script\b[^>]*\bsrc|link\b[^>]*\bhref)=["']([^"']+)["'][^>]*>/gi;
  let match;
  while ((match = tagPattern.exec(htmlContent)) !== null) {
    const rawRef = match[1].trim();
    if (
      !rawRef ||
      rawRef.startsWith("http://") ||
      rawRef.startsWith("https://") ||
      rawRef.startsWith("data:") ||
      rawRef.startsWith("#")
    ) {
      continue;
    }
    const cleanRef = rawRef.split(/[?#]/, 1)[0];
    if (!cleanRef) continue;
    const normalized = relative(".", resolve(".", htmlDir, cleanRef)).replaceAll("\\", "/");
    assets.add(normalized);
  }
  return [...assets].sort();
}

function normalizeScriptPath(scriptPath) {
  return String(scriptPath).replace(/^dist\//, "");
}

function collectPlatformSurface(manifest) {
  const isolatedScripts = new Set();
  const mainWorldScripts = new Set();
  const mainWorldMatches = new Set();
  for (const entry of manifest.content_scripts ?? []) {
    const isMain = entry.world === "MAIN";
    for (const script of entry.js ?? []) {
      const normalized = normalizeScriptPath(script);
      if (normalized === "content/safari-page-injector.js") continue;
      if (isMain || normalized.startsWith("main/")) {
        mainWorldScripts.add(normalized);
        for (const pattern of entry.matches ?? []) mainWorldMatches.add(pattern);
      } else {
        isolatedScripts.add(normalized);
      }
    }
  }
  return {
    hostPermissions: new Set(manifest.host_permissions ?? []),
    isolatedScripts,
    mainWorldScripts,
    mainWorldMatches,
  };
}

/** Verify Chrome, Firefox, and Safari manifests + Safari page injector stay platform-aligned. */
export async function verifyManifestPlatformAlignment({
  root = resolve(import.meta.dirname, ".."),
} = {}) {
  const [chromeRaw, firefoxRaw, safariRaw] = await Promise.all([
    readFile(resolve(root, "manifest.json"), "utf8"),
    readFile(resolve(root, "manifest.firefox.json"), "utf8"),
    readFile(resolve(root, "manifest.safari.json"), "utf8"),
  ]);
  const chromeManifest = JSON.parse(chromeRaw);
  const firefoxManifest = JSON.parse(firefoxRaw);
  const safariManifest = JSON.parse(safariRaw);

  const chromeSurface = collectPlatformSurface(chromeManifest);
  const firefoxSurface = collectPlatformSurface(firefoxManifest);
  const safariSurface = collectPlatformSurface(safariManifest);

  const errors = [];
  const compareSets = (label, expected, actual) => {
    for (const item of expected) {
      if (!actual.has(item)) errors.push(`${label} missing: ${item}`);
    }
    for (const item of actual) {
      if (!expected.has(item)) errors.push(`${label} unexpected extra: ${item}`);
    }
  };

  compareSets("firefox host_permissions", chromeSurface.hostPermissions, firefoxSurface.hostPermissions);
  compareSets("safari host_permissions", chromeSurface.hostPermissions, safariSurface.hostPermissions);
  compareSets("firefox content scripts", chromeSurface.isolatedScripts, firefoxSurface.isolatedScripts);
  compareSets("safari content scripts", chromeSurface.isolatedScripts, safariSurface.isolatedScripts);
  compareSets("firefox MAIN-world scripts", chromeSurface.mainWorldScripts, firefoxSurface.mainWorldScripts);

  const safariWarScripts = new Set(
    (safariManifest.web_accessible_resources ?? [])
      .flatMap((entry) => entry.resources ?? [])
      .map(normalizeScriptPath),
  );
  compareSets("safari WAR main scripts", chromeSurface.mainWorldScripts, safariWarScripts);

  const safariInjectorEntry = (safariManifest.content_scripts ?? []).find((entry) =>
    (entry.js ?? []).some((s) => normalizeScriptPath(s) === "content/safari-page-injector.js"),
  );
  if (!safariInjectorEntry) {
    errors.push("safari manifest missing content/safari-page-injector.js entry");
  } else {
    compareSets(
      "safari-page-injector matches",
      chromeSurface.mainWorldMatches,
      new Set(safariInjectorEntry.matches ?? []),
    );
  }

  // Verify safari-page-injector.ts PAGE_SCRIPTS_BY_HOST references every MAIN-world script.
  try {
    const injectorSource = await readFile(
      resolve(root, "src/content/safari-page-injector.ts"),
      "utf8",
    );
    for (const script of chromeSurface.mainWorldScripts) {
      if (!injectorSource.includes(`"${script}"`)) {
        errors.push(`safari-page-injector.ts missing mapping for ${script}`);
      }
    }
  } catch (err) {
    if (err?.code !== "ENOENT") throw err;
  }

  if (errors.length > 0) {
    throw new Error(`manifest platform alignment check failed:\n${errors.map((e) => `- ${e}`).join("\n")}`);
  }
}

function resolveContainedAsset(assetRoot, assetPath) {
  if (isAbsolute(assetPath) || assetPath.includes("*")) {
    throw new Error(`unsupported manifest asset path: ${assetPath}`);
  }
  const resolved = resolve(assetRoot, assetPath);
  const relativePath = relative(assetRoot, resolved);
  if (relativePath === ".." || relativePath.startsWith(`..${sep}`)) {
    throw new Error(`manifest asset escapes the extension root: ${assetPath}`);
  }
  return resolved;
}

async function fileExists(path) {
  try {
    const info = await stat(path);
    return info.isFile();
  } catch (error) {
    if (error?.code === "ENOENT") return false;
    throw error;
  }
}

/** Verify generated manifest assets, popup HTML references, and cross-browser alignment. */
export async function verifyBuildAssets({
  root = resolve(import.meta.dirname, ".."),
  target = "chrome",
  log = true,
} = {}) {
  const targetConfig = TARGETS[target];
  if (!targetConfig) {
    throw new Error(`unknown build target: ${target}`);
  }

  const manifestPath = resolve(root, targetConfig.manifestPath);
  const assetRoot = resolve(root, targetConfig.assetRoot);
  const manifest = JSON.parse(await readFile(manifestPath, "utf8"));
  const assets = collectManifestBuildAssets(manifest);
  const missing = [];

  for (const assetPath of assets) {
    const resolvedAsset = resolveContainedAsset(assetRoot, assetPath);
    if (!(await fileExists(resolvedAsset))) {
      missing.push(assetPath);
    }
  }

  // Verify static popup/side-panel HTML and all local script/link references.
  const htmlEntryPath =
    manifest.side_panel?.default_path ??
    manifest.sidebar_action?.default_panel ??
    manifest.action?.default_popup;
  let popupAssetsCount = 0;
  if (typeof htmlEntryPath === "string" && htmlEntryPath.trim() !== "") {
    const resolvedHtml = resolveContainedAsset(assetRoot, htmlEntryPath);
    if (!(await fileExists(resolvedHtml))) {
      missing.push(htmlEntryPath);
    } else {
      const htmlContent = await readFile(resolvedHtml, "utf8");
      const htmlAssets = collectPopupHtmlAssets(htmlContent, htmlEntryPath);
      popupAssetsCount = htmlAssets.length;
      for (const assetPath of htmlAssets) {
        const resolvedAsset = resolveContainedAsset(assetRoot, assetPath);
        if (!(await fileExists(resolvedAsset))) {
          missing.push(assetPath);
        }
      }
    }
  }

  if (missing.length > 0) {
    throw new Error(
      `${target} build is missing manifest assets:\n${missing
        .map((asset) => `- ${asset}`)
        .join("\n")}`,
    );
  }

  // Run cross-browser manifest alignment check when all three source manifests exist.
  const hasAllSourceManifests = (
    await Promise.all([
      fileExists(resolve(root, "manifest.json")),
      fileExists(resolve(root, "manifest.firefox.json")),
      fileExists(resolve(root, "manifest.safari.json")),
    ])
  ).every(Boolean);
  if (hasAllSourceManifests) {
    await verifyManifestPlatformAlignment({ root });
  }

  if (log) {
    console.log(
      `\n✅ ${target} asset preflight: ${assets.length} manifest scripts/WAR assets + ${popupAssetsCount} popup HTML assets present`,
    );
  }
  return assets;
}

const invokedPath = process.argv[1] ? resolve(process.argv[1]) : "";
if (invokedPath === fileURLToPath(import.meta.url)) {
  const targetFlag = process.argv.indexOf("--target");
  const target = targetFlag === -1 ? "chrome" : process.argv[targetFlag + 1];
  if (!target) throw new Error("--target requires chrome, firefox, or safari");
  await verifyBuildAssets({ target });
}
