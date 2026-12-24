/* Shared external URL protocol sanitizer for Desktop, Mobile, and Setup Web UIs. */
(function (global) {
  "use strict";

  function sanitizeExternalUrl(raw) {
    const text = String(raw == null ? "" : raw).trim();
    if (!text) return "";
    // Reject ASCII control characters (including tab/CR/LF obfuscation such as "java\tscript:").
    if (/[\u0000-\u001f\u007f]/.test(text)) return "";
    try {
      const parsed = new URL(text);
      if (parsed.protocol !== "http:" && parsed.protocol !== "https:") return "";
      return parsed.toString();
    } catch {
      return "";
    }
  }

  function openExternalUrl(raw) {
    const safe = sanitizeExternalUrl(raw);
    if (!safe || typeof global.open !== "function") return null;
    return global.open(safe, "_blank", "noopener,noreferrer");
  }

  const api = { sanitizeExternalUrl, openExternalUrl };
  global.OpenBiliClawUrlSanitizer = api;
  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  }
})(globalThis);
