const assert = require("node:assert/strict");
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
        return type === "json" && value ? JSON.parse(value) : value ?? null;
      },
      async put(key, value) {
        values.set(key, String(value));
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
}

main().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
