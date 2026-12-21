const assert = require("node:assert/strict");
const { createHash } = require("node:crypto");
const { readFile } = require("node:fs/promises");
const { stripTypeScriptTypes } = require("node:module");
const { resolve } = require("node:path");

async function loadUploader() {
  const path = resolve(__dirname, "../pipeline/altare_edge_worker/uploader.ts");
  const source = await readFile(path, "utf8");
  const javascript = stripTypeScriptTypes(source);
  const moduleUrl = `data:text/javascript;base64,${Buffer.from(javascript).toString("base64")}`;
  return (await import(moduleUrl)).default;
}

async function main() {
  const uploader = await loadUploader();
  const token = "t".repeat(64);
  const values = new Map();
  const env = {
    PUBLISH_TOKEN: token,
    SITE_STATE: {
      async get(key, type) {
        const value = values.get(key);
        if (type === "arrayBuffer" && value instanceof ArrayBuffer) {
          return value.slice(0);
        }
        return type === "json" && value ? JSON.parse(value) : value ?? null;
      },
      async put(key, value) {
        values.set(key, value instanceof ArrayBuffer ? value.slice(0) : String(value));
      },
    },
    SITE_FILES: {},
  };
  const auth = { Authorization: `Bearer ${token}` };

  const unauthorized = await uploader.fetch(
    new Request("https://publisher.example/flag/news-backup-enabled"),
    env,
  );
  assert.equal(unauthorized.status, 401);

  let response = await uploader.fetch(
    new Request("https://publisher.example/flag/news-backup-enabled", { headers: auth }),
    env,
  );
  assert.equal(response.status, 404);
  values.set("news-backup-enabled", "true");
  response = await uploader.fetch(
    new Request("https://publisher.example/flag/news-backup-enabled", { headers: auth }),
    env,
  );
  assert.equal(response.status, 200);
  assert.equal(await response.text(), "true");

  response = await uploader.fetch(
    new Request("https://publisher.example/outage/bundle", { method: "GET" }),
    env,
  );
  assert.equal(response.status, 401);

  response = await uploader.fetch(
    new Request("https://publisher.example/outage/bundle-meta", { headers: auth }),
    env,
  );
  assert.equal(response.status, 404);

  response = await uploader.fetch(
    new Request("https://publisher.example/outage/bundle-ack", { headers: auth }),
    env,
  );
  assert.equal(response.status, 404);

  const bundleBytes = Buffer.from([0, 1, 2, 255, 10]);
  const head = "a".repeat(40);
  const base = "b".repeat(40);
  response = await uploader.fetch(
    new Request("https://publisher.example/outage/bundle", {
      method: "PUT",
      headers: {
        ...auth,
        "Content-Type": "application/octet-stream",
        "X-Outage-Head": head,
        "X-Outage-Base": base,
      },
      body: bundleBytes,
    }),
    env,
  );
  assert.equal(response.status, 200);
  const metadata = await response.json();
  assert.equal(metadata.head, head);
  assert.equal(metadata.base, base);
  assert.equal(metadata.bytes, bundleBytes.length);
  assert.equal(
    metadata.sha256,
    createHash("sha256").update(bundleBytes).digest("hex"),
  );
  assert.match(metadata.uploadedUtc, /^\d{4}-\d\d-\d\dT/);

  response = await uploader.fetch(
    new Request("https://publisher.example/outage/bundle", { headers: auth }),
    env,
  );
  assert.equal(response.status, 200);
  assert.equal(
    Buffer.from(await response.arrayBuffer()).toString("hex"),
    bundleBytes.toString("hex"),
  );

  response = await uploader.fetch(
    new Request("https://publisher.example/outage/bundle", {
      method: "PUT",
      headers: { ...auth, "X-Outage-Head": "bad", "X-Outage-Base": base },
      body: bundleBytes,
    }),
    env,
  );
  assert.equal(response.status, 400);

  response = await uploader.fetch(
    new Request("https://publisher.example/outage/bundle", {
      method: "PUT",
      headers: {
        ...auth,
        "X-Outage-Head": head,
        "X-Outage-Base": base,
      },
      body: Buffer.alloc(20 * 1024 * 1024 + 1),
    }),
    env,
  );
  assert.equal(response.status, 413);

  response = await uploader.fetch(
    new Request("https://publisher.example/outage/bundle-ack", {
      method: "PUT",
      headers: { ...auth, "Content-Type": "application/json" },
      body: JSON.stringify({ head, merged: "not-a-commit" }),
    }),
    env,
  );
  assert.equal(response.status, 400);

  const acknowledgement = { head, merged: "c".repeat(40) };
  response = await uploader.fetch(
    new Request("https://publisher.example/outage/bundle-ack", {
      method: "PUT",
      headers: { ...auth, "Content-Type": "application/json" },
      body: JSON.stringify(acknowledgement),
    }),
    env,
  );
  assert.equal(response.status, 200);
  assert.deepEqual(await response.json(), acknowledgement);

  response = await uploader.fetch(
    new Request("https://publisher.example/outage/bundle-ack", { headers: auth }),
    env,
  );
  assert.deepEqual(await response.json(), acknowledgement);

  response = await uploader.fetch(
    new Request("https://publisher.example/sealed/backup-env", { headers: auth }),
    env,
  );
  assert.equal(response.status, 404);

  const envelope = { version: 1, ciphertext: "encrypted-only" };
  response = await uploader.fetch(
    new Request("https://publisher.example/sealed/backup-env", {
      method: "PUT",
      headers: { ...auth, "Content-Type": "application/json" },
      body: JSON.stringify(envelope),
    }),
    env,
  );
  assert.equal(response.status, 200);
  assert.equal(JSON.parse(values.get("sealed/backup-env")).ciphertext, "encrypted-only");

  response = await uploader.fetch(
    new Request("https://publisher.example/sealed/backup-env", { headers: auth }),
    env,
  );
  assert.equal(response.status, 200);
  assert.deepEqual(await response.json(), envelope);

  response = await uploader.fetch(
    new Request("https://publisher.example/sealed/backup-env", {
      method: "PUT",
      headers: auth,
      body: "x".repeat(64 * 1024 + 1),
    }),
    env,
  );
  assert.equal(response.status, 413);

  response = await uploader.fetch(
    new Request("https://publisher.example/current", { headers: auth }),
    env,
  );
  assert.deepEqual(await response.json(), { current: null });

  const priorReleases = [
    `20261216T1245Z-${"1".repeat(64)}`,
    `20261216T1145Z-${"2".repeat(64)}`,
    `20261216T1045Z-${"3".repeat(64)}`,
    `20261216T0945Z-${"4".repeat(64)}`,
  ];
  const failedRelease = priorReleases[2];
  const deletedRelease = priorReleases[3];
  const publishValues = new Map([
    ["current", JSON.stringify({ release: priorReleases[0], sha256: "1".repeat(64) })],
    ["history", JSON.stringify(priorReleases)],
  ]);
  const publishFiles = new Set([
    `releases/${failedRelease}/about/index.html`,
    `releases/${deletedRelease}/assets/main.js`,
    `releases/${priorReleases[1]}/index.html`,
  ]);
  const markers = new Map();
  let failDeletes = true;
  const publishEnv = {
    PUBLISH_TOKEN: token,
    SITE_STATE: {
      async get(key, type) {
        const value = publishValues.get(key);
        return type === "json" && value ? JSON.parse(value) : value ?? null;
      },
      async put(key, value) {
        publishValues.set(key, String(value));
      },
    },
    SITE_FILES: {
      async get(key) {
        const release = key.split("/")[1];
        const marker = markers.get(release);
        return marker ? { async json() { return marker; } } : null;
      },
      async list({ prefix }) {
        return {
          objects: [...publishFiles]
            .filter((key) => key.startsWith(prefix))
            .map((key) => ({ key })),
          truncated: false,
        };
      },
      async delete(keys) {
        if (failDeletes && keys.some((key) => key.startsWith(`releases/${failedRelease}/`))) {
          throw new Error("simulated deletion failure");
        }
        for (const key of keys) publishFiles.delete(key);
      },
    },
  };
  async function activate(slot, digest) {
    const release = `${slot.replace(/[-:]/g, "")}-${digest}`;
    const zipBytes = 123;
    markers.set(release, { schema: 1, slot, sha256: digest, zipBytes });
    return uploader.fetch(
      new Request("https://publisher.example/activate", {
        method: "POST",
        headers: { ...auth, "Content-Type": "application/json" },
        body: JSON.stringify({ schema: 1, release, slot, sha256: digest, zipBytes }),
      }),
      publishEnv,
    );
  }

  const firstDigest = "a".repeat(64);
  response = await activate("2026-12-16T13:45Z", firstDigest);
  assert.equal(response.status, 200);
  assert.deepEqual(JSON.parse(publishValues.get("history")), [
    `20261216T1345Z-${firstDigest}`,
    priorReleases[0],
    priorReleases[1],
    failedRelease,
  ]);
  assert.equal(publishFiles.has(`releases/${failedRelease}/about/index.html`), true);
  assert.equal(publishFiles.has(`releases/${deletedRelease}/assets/main.js`), false);

  failDeletes = false;
  const secondDigest = "b".repeat(64);
  response = await activate("2026-12-16T14:45Z", secondDigest);
  assert.equal(response.status, 200);
  assert.deepEqual(JSON.parse(publishValues.get("history")), [
    `20261216T1445Z-${secondDigest}`,
    `20261216T1345Z-${firstDigest}`,
    priorReleases[0],
  ]);
  assert.equal(publishFiles.has(`releases/${failedRelease}/about/index.html`), false);
  assert.equal(publishFiles.has(`releases/${priorReleases[1]}/index.html`), false);
}

main().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
