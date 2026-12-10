/**
 * Altare Edge Function serving immutable SKYTICAL backup releases from U3
 * selected atomically by a read-only KV "current" release pointer.
 *
 * Bindings:
 *   env.SITE_STATE (KV, read-only): key "current" -> {"schema":1,"release":"...","slot":"...","sha256":"...","zipBytes":123}
 *   env.SITE_FILES (U3, read-only): objects stored under releases/<release>/<path>
 */

const PRIVATE_COMPONENTS = new Set([
  "admin", "m", "u", "private", "internal", "raw", "pending", "drafts",
  "data", "debug", ".git", ".github", ".aws", ".codex", ".agents",
  ".venv", "backup",
]);

const RELEASE_RE = /^\d{8}T\d{4}Z-[0-9a-f]{64}$/;

const CONTENT_TYPES: Record<string, string> = {
  ".html": "text/html; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".js": "application/javascript; charset=utf-8",
  ".mjs": "application/javascript; charset=utf-8",
  ".json": "application/json; charset=utf-8",
  ".xml": "application/xml; charset=utf-8",
  ".txt": "text/plain; charset=utf-8",
  ".svg": "image/svg+xml",
  ".png": "image/png",
  ".jpg": "image/jpeg",
  ".jpeg": "image/jpeg",
  ".webp": "image/webp",
  ".gif": "image/gif",
  ".ico": "image/x-icon",
  ".woff": "font/woff",
  ".woff2": "font/woff2",
  ".webmanifest": "application/manifest+json; charset=utf-8",
};

function contentTypeFor(path: string, fallback?: string): string {
  const lower = path.toLowerCase();
  const dot = lower.lastIndexOf(".");
  if (dot >= 0) {
    const ext = lower.slice(dot);
    if (CONTENT_TYPES[ext]) {
      return CONTENT_TYPES[ext];
    }
  }
  return fallback || "application/octet-stream";
}

function normalizePath(rawPathname: string): { path: string; isDir: boolean } | null {
  let decoded: string;
  try {
    decoded = decodeURIComponent(rawPathname);
  } catch {
    return null;
  }
  if (!decoded.startsWith("/") || decoded.includes("\\") || decoded.includes("\0")) {
    return null;
  }
  const isDir = decoded.endsWith("/");
  const parts = decoded.split("/").filter((part) => part.length > 0);
  for (const part of parts) {
    if (part === "." || part === "..") {
      return null;
    }
    if (PRIVATE_COMPONENTS.has(part.toLowerCase())) {
      return null;
    }
  }
  return { path: parts.join("/"), isDir };
}

interface ReleasePointer {
  schema: number;
  release: string;
  slot: string;
  sha256: string;
  zipBytes: number;
}

export default {
  async fetch(request: Request, env: any): Promise<Response> {
    if (request.method !== "GET" && request.method !== "HEAD") {
      return new Response("Method Not Allowed", {
        status: 405,
        headers: { Allow: "GET, HEAD" },
      });
    }

    const url = new URL(request.url);
    if (url.hostname.toLowerCase() === "www.skytical.tech") {
      url.hostname = "skytical.tech";
      url.protocol = "https:";
      return Response.redirect(url.toString(), 301);
    }

    const pointer = (await env.SITE_STATE.get("current", "json")) as ReleasePointer | null;
    if (
      !pointer ||
      pointer.schema !== 1 ||
      typeof pointer.release !== "string" ||
      !RELEASE_RE.test(pointer.release)
    ) {
      return new Response("Backup release not initialized", {
        status: 503,
        headers: { "Content-Type": "text/plain; charset=utf-8", "Cache-Control": "no-store" },
      });
    }

    const normalized = normalizePath(url.pathname);
    if (!normalized) {
      return new Response("Not Found", { status: 404 });
    }

    const prefix = `releases/${pointer.release}/`;
    const candidate = normalized.path === ""
      ? "index.html"
      : normalized.isDir
        ? `${normalized.path}/index.html`
        : normalized.path;

    let servedPath = candidate;
    let obj = await env.SITE_FILES.get(prefix + candidate);

    if (!obj && !normalized.isDir && normalized.path !== "") {
      const indexCandidate = `${normalized.path}/index.html`;
      const indexObj = await env.SITE_FILES.get(prefix + indexCandidate);
      if (indexObj) {
        servedPath = indexCandidate;
        obj = indexObj;
      }
    }

    if (!obj) {
      const notFound = await env.SITE_FILES.get(prefix + "404.html");
      if (notFound) {
        const body = request.method === "HEAD" ? null : await notFound.arrayBuffer();
        return new Response(body, {
          status: 404,
          headers: {
            "Content-Type": "text/html; charset=utf-8",
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
          },
        });
      }
      return new Response("Not Found", { status: 404 });
    }

    const isVersionMarker = servedPath === "news-backup-version.json";
    const cacheControl = isVersionMarker
      ? "no-store"
      : servedPath.startsWith("assets/")
        ? "public, max-age=300"
        : "public, max-age=60";

    const headers = new Headers({
      "Content-Type": contentTypeFor(servedPath, obj.contentType),
      "X-Content-Type-Options": "nosniff",
      "Cache-Control": cacheControl,
      "X-SKYTICAL-Release": pointer.release,
    });
    if (obj.etag) {
      headers.set("ETag", obj.etag);
    }

    const body = request.method === "HEAD" ? null : await obj.arrayBuffer();
    return new Response(body, { status: 200, headers });
  },
};
