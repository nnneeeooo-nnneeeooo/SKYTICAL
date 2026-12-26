/**
 * Authenticated Altare Edge Function for publishing immutable SKYTICAL backup
 * releases into U3 and atomically switching the KV "current" release pointer.
 *
 * Keeps the public serving worker (index.ts) strictly read-only.
 *
 * Bindings:
 *   env.SITE_STATE (KV, read-write)
 *   env.SITE_FILES (U3, read-write)
 * Secret:
 *   env.PUBLISH_TOKEN (Bearer token; never committed to the repository)
 */

const PRIVATE_COMPONENTS = new Set([
  "admin", "m", "u", "private", "internal", "raw", "pending", "drafts",
  "data", "debug", ".git", ".github", ".aws", ".codex", ".agents",
  ".venv", "backup",
]);

const RELEASE_RE = /^(?<compact>\d{8}T\d{4}Z)-(?<sha256>[0-9a-f]{64})$/;
const SHA256_RE = /^[0-9a-f]{64}$/;
const SLOT_RE = /^\d{4}-\d{2}-\d{2}T\d{2}:45Z$/;
const MAX_SEALED_ENV_BYTES = 64 * 1024;
const MAX_OUTAGE_BUNDLE_BYTES = 20 * 1024 * 1024;
const SHA1_RE = /^[0-9a-f]{40}$/;

function timingSafeEqual(a: string, b: string): boolean {
  const enc = new TextEncoder();
  const ab = enc.encode(a);
  const bb = enc.encode(b);
  if (ab.length !== bb.length) {
    return false;
  }
  let diff = 0;
  for (let i = 0; i < ab.length; i++) {
    diff |= ab[i] ^ bb[i];
  }
  return diff === 0;
}

function checkAuth(request: Request, env: any): Response | null {
  const expected = env.PUBLISH_TOKEN;
  if (typeof expected !== "string" || expected.length < 32) {
    return new Response("Publisher token not configured", { status: 503 });
  }
  const auth = request.headers.get("Authorization") || "";
  if (!auth.startsWith("Bearer ")) {
    return new Response("Unauthorized", { status: 401 });
  }
  const supplied = auth.slice("Bearer ".length);
  if (!timingSafeEqual(supplied, expected)) {
    return new Response("Unauthorized", { status: 401 });
  }
  return null;
}

function validateRelPath(rawPath: string): string | null {
  if (!rawPath || rawPath.startsWith("/") || rawPath.includes("\\") || rawPath.includes("\0")) {
    return null;
  }
  const parts = rawPath.split("/");
  for (const part of parts) {
    if (!part || part === "." || part === "..") {
      return null;
    }
    if (PRIVATE_COMPONENTS.has(part.toLowerCase())) {
      return null;
    }
  }
  return parts.join("/");
}

function parseObjectPath(pathname: string): { release: string; relPath: string } | null {
  if (!pathname.startsWith("/object/")) {
    return null;
  }
  const rest = pathname.slice("/object/".length);
  const slash = rest.indexOf("/");
  if (slash <= 0 || slash === rest.length - 1) {
    return null;
  }
  const release = rest.slice(0, slash);
  if (!RELEASE_RE.test(release)) {
    return null;
  }
  let relPath: string;
  try {
    relPath = decodeURIComponent(rest.slice(slash + 1));
  } catch {
    return null;
  }
  const clean = validateRelPath(relPath);
  if (!clean) {
    return null;
  }
  return { release, relPath: clean };
}

function decodeBase64(encoded: string): Uint8Array {
  const binary = atob(encoded);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) {
    bytes[i] = binary.charCodeAt(i);
  }
  return bytes;
}

function compactSlotFromRelease(release: string): string | null {
  const m = RELEASE_RE.exec(release);
  return m?.groups?.compact ?? null;
}

export default {
  async fetch(request: Request, env: any, ctx?: any): Promise<Response> {
    const authError = checkAuth(request, env);
    if (authError) {
      return authError;
    }

    const url = new URL(request.url);

    if (request.method === "GET" && url.pathname === "/flag/news-backup-enabled") {
      const value = await env.SITE_STATE.get("news-backup-enabled");
      return value === null || value === undefined
        ? new Response("Not Found", { status: 404 })
        : new Response(String(value), {
            status: 200,
            headers: { "Content-Type": "text/plain; charset=utf-8" },
          });
    }

    if (request.method === "PUT" && url.pathname === "/sealed/backup-env") {
      const contentLength = Number(request.headers.get("Content-Length") || 0);
      if (Number.isFinite(contentLength) && contentLength > MAX_SEALED_ENV_BYTES) {
        return new Response("Sealed environment envelope is too large", { status: 413 });
      }
      const body = await request.arrayBuffer();
      if (body.byteLength > MAX_SEALED_ENV_BYTES) {
        return new Response("Sealed environment envelope is too large", { status: 413 });
      }
      let envelope: unknown;
      try {
        envelope = JSON.parse(new TextDecoder().decode(body));
      } catch {
        return new Response("Invalid sealed environment envelope", { status: 400 });
      }
      if (!envelope || typeof envelope !== "object" || Array.isArray(envelope)) {
        return new Response("Invalid sealed environment envelope", { status: 400 });
      }
      await env.SITE_STATE.put("sealed/backup-env", JSON.stringify(envelope));
      return Response.json({ ok: true, bytes: body.byteLength });
    }

    if (request.method === "GET" && url.pathname === "/sealed/backup-env") {
      const envelope = await env.SITE_STATE.get("sealed/backup-env");
      return envelope === null || envelope === undefined
        ? new Response("Not Found", { status: 404 })
        : new Response(String(envelope), {
            status: 200,
            headers: { "Content-Type": "application/json; charset=utf-8" },
          });
    }

    if (request.method === "PUT" && url.pathname === "/outage/bundle") {
      const head = request.headers.get("X-Outage-Head") || "";
      const base = request.headers.get("X-Outage-Base") || "";
      if (!SHA1_RE.test(head) || !SHA1_RE.test(base)) {
        return new Response("Invalid outage bundle revisions", { status: 400 });
      }
      const contentLength = Number(request.headers.get("Content-Length") || 0);
      if (Number.isFinite(contentLength) && contentLength > MAX_OUTAGE_BUNDLE_BYTES) {
        return new Response("Outage bundle is too large", { status: 413 });
      }
      const body = await request.arrayBuffer();
      if (body.byteLength > MAX_OUTAGE_BUNDLE_BYTES) {
        return new Response("Outage bundle is too large", { status: 413 });
      }
      if (body.byteLength === 0) {
        return new Response("Outage bundle is empty", { status: 400 });
      }
      const digest = await crypto.subtle.digest("SHA-256", body);
      const sha256 = Array.from(new Uint8Array(digest))
        .map((byte) => byte.toString(16).padStart(2, "0"))
        .join("");
      const metadata = {
        head,
        base,
        bytes: body.byteLength,
        sha256,
        uploadedUtc: new Date().toISOString(),
      };
      await env.SITE_STATE.put("outage/bundle", body);
      await env.SITE_STATE.put("outage/bundle-meta", JSON.stringify(metadata));
      return Response.json(metadata);
    }

    if (request.method === "GET" && url.pathname === "/outage/bundle") {
      const bundle = await env.SITE_STATE.get("outage/bundle", "arrayBuffer");
      return bundle === null || bundle === undefined
        ? new Response("Not Found", { status: 404 })
        : new Response(bundle, {
            status: 200,
            headers: {
              "Content-Type": "application/octet-stream",
              "Content-Length": String(bundle.byteLength),
            },
          });
    }

    if (request.method === "GET" && url.pathname === "/outage/bundle-meta") {
      const metadata = await env.SITE_STATE.get("outage/bundle-meta", "json");
      return metadata === null || metadata === undefined
        ? new Response("Not Found", { status: 404 })
        : Response.json(metadata);
    }

    if (request.method === "PUT" && url.pathname === "/outage/bundle-ack") {
      let payload: any;
      try {
        payload = await request.json();
      } catch {
        return new Response("Invalid outage bundle acknowledgement", { status: 400 });
      }
      if (!payload || typeof payload !== "object" || Array.isArray(payload)
          || typeof payload.head !== "string" || !SHA1_RE.test(payload.head)
          || typeof payload.merged !== "string" || !SHA1_RE.test(payload.merged)) {
        return new Response("Invalid outage bundle acknowledgement", { status: 400 });
      }
      const acknowledgement = { head: payload.head, merged: payload.merged };
      await env.SITE_STATE.put("outage/bundle-ack", JSON.stringify(acknowledgement));
      return Response.json(acknowledgement);
    }

    if (request.method === "GET" && url.pathname === "/outage/bundle-ack") {
      const acknowledgement = await env.SITE_STATE.get("outage/bundle-ack", "json");
      return acknowledgement === null || acknowledgement === undefined
        ? new Response("Not Found", { status: 404 })
        : Response.json(acknowledgement);
    }

    if (request.method === "GET" && url.pathname === "/current") {
      const current = await env.SITE_STATE.get("current", "json");
      return Response.json({ current: current ?? null });
    }

    if ((request.method === "PUT" || request.method === "HEAD") && url.pathname.startsWith("/object/")) {
      const parsed = parseObjectPath(url.pathname);
      if (!parsed) {
        return new Response("Invalid object path", { status: 400 });
      }
      const key = `releases/${parsed.release}/${parsed.relPath}`;
      if (request.method === "HEAD") {
        const meta = await env.SITE_FILES.head(key);
        return new Response(null, { status: meta ? 200 : 404 });
      }
      const body = await request.arrayBuffer();
      const contentType = request.headers.get("Content-Type") || "application/octet-stream";
      await env.SITE_FILES.put(key, body, { contentType });
      return Response.json({ ok: true, key, bytes: body.byteLength });
    }

    if (request.method === "POST" && url.pathname.startsWith("/batch/")) {
      const release = url.pathname.slice("/batch/".length);
      if (!RELEASE_RE.test(release)) {
        return new Response("Invalid release name", { status: 400 });
      }
      let payload: any;
      try {
        payload = await request.json();
      } catch {
        return new Response("Invalid JSON body", { status: 400 });
      }
      const files = payload?.files;
      if (!Array.isArray(files) || files.length === 0 || files.length > 50) {
        return new Response("Batch must contain 1..50 files", { status: 400 });
      }
      const validated: Array<{ key: string; bytes: Uint8Array; contentType: string }> = [];
      for (const item of files) {
        if (
          !item ||
          typeof item.path !== "string" ||
          typeof item.base64 !== "string"
        ) {
          return new Response("Invalid batch item", { status: 400 });
        }
        const clean = validateRelPath(item.path);
        if (!clean) {
          return new Response(`Invalid path in batch: ${item.path}`, { status: 400 });
        }
        const contentType =
          typeof item.contentType === "string" && item.contentType
            ? item.contentType
            : "application/octet-stream";
        validated.push({
          key: `releases/${release}/${clean}`,
          bytes: decodeBase64(item.base64),
          contentType,
        });
      }
      await Promise.all(
        validated.map((entry) =>
          env.SITE_FILES.put(entry.key, entry.bytes, { contentType: entry.contentType })
        )
      );
      return Response.json({ ok: true, uploaded: validated.length });
    }

    if (request.method === "POST" && url.pathname === "/activate") {
      let payload: any;
      try {
        payload = await request.json();
      } catch {
        return new Response("Invalid JSON body", { status: 400 });
      }
      const { schema, release, slot, sha256, zipBytes } = payload || {};
      if (
        schema !== 1 ||
        typeof release !== "string" ||
        !RELEASE_RE.test(release) ||
        typeof slot !== "string" ||
        !SLOT_RE.test(slot) ||
        typeof sha256 !== "string" ||
        !SHA256_RE.test(sha256) ||
        typeof zipBytes !== "number" ||
        !Number.isInteger(zipBytes) ||
        zipBytes <= 0
      ) {
        return new Response("Invalid release activation payload", { status: 400 });
      }
      const compactSlot = slot.replace(/[-:]/g, "");
      if (release !== `${compactSlot}-${sha256}`) {
        return new Response("Release name does not match slot and sha256", { status: 400 });
      }

      const existing = await env.SITE_STATE.get("current", "json");
      if (existing && typeof existing.release === "string") {
        const currentCompact = compactSlotFromRelease(existing.release);
        if (currentCompact) {
          if (compactSlot < currentCompact) {
            return new Response("Stale slot cannot replace a newer active release", { status: 409 });
          }
          if (compactSlot === currentCompact && existing.sha256 !== sha256) {
            return new Response("Published slot cannot be replaced with different bytes", { status: 409 });
          }
          if (compactSlot === currentCompact && existing.sha256 === sha256) {
            return Response.json({ status: "already_published", release, slot, sha256 });
          }
        }
      }

      const markerKey = `releases/${release}/news-backup-version.json`;
      const markerObj = await env.SITE_FILES.get(markerKey);
      if (!markerObj) {
        return new Response("Missing news-backup-version.json in U3 release", { status: 409 });
      }
      let marker: any;
      try {
        marker = await markerObj.json();
      } catch {
        return new Response("Corrupt news-backup-version.json in U3 release", { status: 409 });
      }
      if (
        marker?.schema !== 1 ||
        marker?.slot !== slot ||
        marker?.sha256 !== sha256 ||
        marker?.zipBytes !== zipBytes
      ) {
        return new Response("U3 version marker does not match activation request", { status: 409 });
      }

      const pointer = { schema: 1, release, slot, sha256, zipBytes };
      await env.SITE_STATE.put("current", JSON.stringify(pointer));

      const MAX_RETAINED_RELEASES = 3;
      const pruneOldReleases = async () => {
        try {
          const prev = ((await env.SITE_STATE.get("history", "json")) as string[] | null) || [];
          const next = [release, ...prev.filter((r) => r !== release)];
          const keep = next.slice(0, MAX_RETAINED_RELEASES);
          const evict = next.slice(MAX_RETAINED_RELEASES);
          const evictFailures: string[] = [];
          for (const oldRelease of evict) {
            if (!RELEASE_RE.test(oldRelease) || oldRelease === release) continue;
            try {
              let cursor: string | undefined;
              do {
                const listed = await env.SITE_FILES.list({
                  prefix: `releases/${oldRelease}/`,
                  cursor,
                  limit: 500,
                });
                const keys = (listed?.objects || []).map((o: any) => o.key).filter(Boolean);
                if (keys.length > 0) {
                  await env.SITE_FILES.delete(keys);
                }
                cursor = listed?.truncated ? listed.cursor : undefined;
              } while (cursor);
            } catch {
              evictFailures.push(oldRelease);
            }
          }
          await env.SITE_STATE.put("history", JSON.stringify([...keep, ...evictFailures]));
        } catch {
          // Retention pruning is best-effort and must not fail activation.
        }
      };
      if (ctx && typeof ctx.waitUntil === "function") {
        ctx.waitUntil(pruneOldReleases());
      } else {
        await pruneOldReleases();
      }
      return Response.json({ status: "published", release, slot, sha256 });
    }

    return new Response("Not Found", { status: 404 });
  },
};
