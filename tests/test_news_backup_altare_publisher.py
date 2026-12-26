"""Verify Altare U3+KV atomic backup publisher against an in-process mock edge server."""
import base64
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
import threading
import zipfile

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))
import news_backup_altare_publisher as altare_pub

TOKEN = "t" * 64
SLOT_1 = "2026-12-10T06:45Z"
SLOT_2 = "2026-12-10T07:45Z"


def _make_zip(path: Path, files: dict[str, bytes]) -> tuple[str, int]:
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    raw = path.read_bytes()
    return hashlib.sha256(raw).hexdigest(), len(raw)


def _valid_files(tag: str = "v1") -> dict[str, bytes]:
    return {
        "index.html": f'<html lang="zh-Hant">SKYTICAL {tag}</html>'.encode(),
        "news/index.html": f'<html lang="zh-Hant">News {tag}</html>'.encode(),
        "en/index.html": f'<html lang="en">SKYTICAL {tag}</html>'.encode(),
        "en/news/index.html": f'<html lang="en">News {tag}</html>'.encode(),
        "robots.txt": b"User-agent: *\nDisallow: /\n",
    }


def _start_mock_altare():
    state = {"current": None, "objects": {}}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def _auth_ok(self) -> bool:
            if self.headers.get("Authorization") != f"Bearer {TOKEN}":
                self.send_response(401)
                self.end_headers()
                return False
            return True

        def do_GET(self):
            if not self._auth_ok():
                return
            if self.path == "/current":
                body = json.dumps({"current": state["current"]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()

        def do_PUT(self):
            if not self._auth_ok():
                return
            if self.path.startswith("/object/"):
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length)
                key = "releases/" + self.path[len("/object/"):]
                state["objects"][key] = raw
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"ok":true}')
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self):
            if not self._auth_ok():
                return
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode())
            if self.path.startswith("/batch/"):
                release = self.path[len("/batch/"):]
                for item in body["files"]:
                    key = f"releases/{release}/{item['path']}"
                    state["objects"][key] = base64.b64decode(item["base64"])
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps({"ok": True, "uploaded": len(body["files"])}).encode())
                return
            if self.path == "/activate":
                state["current"] = body
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps({"status": "published", "release": body["release"]}).encode())
                return
            self.send_response(404)
            self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{server.server_port}", state


def test_publish_to_altare_uploads_activates_and_enforces_slot_invariants(tmp_path):
    server, url, state = _start_mock_altare()
    try:
        z1 = tmp_path / "20261210T0645Z.zip"
        d1, _ = _make_zip(z1, _valid_files("v1"))
        res1 = altare_pub.publish_to_altare(
            SLOT_1, z1, d1, publish_url=url, publish_token=TOKEN, workers=2
        )
        assert res1["status"] == "published"
        assert state["current"]["slot"] == SLOT_1
        assert f"releases/{res1['release']}/index.html" in state["objects"]
        assert f"releases/{res1['release']}/news-backup-version.json" in state["objects"]

        # Re-publishing the exact same slot + digest is idempotent
        res_same = altare_pub.publish_to_altare(
            SLOT_1, z1, d1, publish_url=url, publish_token=TOKEN, workers=2
        )
        assert res_same["status"] == "already_published"

        # Same slot with different bytes is rejected
        z1_mut = tmp_path / "mutated.zip"
        d1_mut, _ = _make_zip(z1_mut, _valid_files("mutated"))
        with pytest.raises(altare_pub.AltarePublishError, match="different bytes"):
            altare_pub.publish_to_altare(
                SLOT_1, z1_mut, d1_mut, publish_url=url, publish_token=TOKEN
            )

        # Newer slot succeeds
        z2 = tmp_path / "20261210T0745Z.zip"
        d2, _ = _make_zip(z2, _valid_files("v2"))
        res2 = altare_pub.publish_to_altare(
            SLOT_2, z2, d2, publish_url=url, publish_token=TOKEN, workers=2
        )
        assert res2["status"] == "published"
        assert state["current"]["slot"] == SLOT_2

        # Stale slot is rejected
        with pytest.raises(altare_pub.AltarePublishError, match="stale slot"):
            altare_pub.publish_to_altare(
                SLOT_1, z1, d1, publish_url=url, publish_token=TOKEN
            )
    finally:
        server.shutdown()
        server.server_close()


def test_paused_edge_stops_upload_before_reading_more_batches(tmp_path, monkeypatch):
    archive = tmp_path / "site.zip"
    digest, _ = _make_zip(archive, _valid_files())
    monkeypatch.setattr(altare_pub, "BATCH_MAX_FILES", 1)
    reads = []
    read = zipfile.ZipFile.read

    def track(zf, info):
        reads.append(info.filename)
        return read(zf, info)

    def request(method, url, **kwargs):
        response = altare_pub.requests.Response()
        response.status_code = 200 if method == "GET" else 402
        response._content = b'{"current": null}' if method == "GET" else b"paused"
        return response

    monkeypatch.setattr(zipfile.ZipFile, "read", track)
    session = altare_pub.requests.Session()
    monkeypatch.setattr(session, "request", request)
    with pytest.raises(altare_pub.AltarePublishError, match="HTTP 402"):
        altare_pub.publish_to_altare(SLOT_1, archive, digest, publish_url="https://example.org",
                                     publish_token=TOKEN, workers=1, session=session)
    assert reads == ["index.html"]


def test_publish_to_altare_rejects_private_zip_content_before_network(tmp_path):
    bad_zip = tmp_path / "private.zip"
    files = _valid_files("v1")
    files["admin/index.html"] = b"<html>secret</html>"
    digest, _ = _make_zip(bad_zip, files)
    with pytest.raises(altare_pub.AltarePublishError, match="private"):
        altare_pub.publish_to_altare(
            SLOT_1,
            bad_zip,
            digest,
            publish_url="http://127.0.0.1:1",
            publish_token=TOKEN,
        )


def test_publish_site_dir_to_altare_packages_and_publishes(tmp_path):
    site = tmp_path / "site"
    for rel, content in _valid_files("mirror").items():
        target = site / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    (site / "admin").mkdir(parents=True, exist_ok=True)
    (site / "admin" / "index.html").write_text("private", encoding="utf-8")

    server, url, state = _start_mock_altare()
    try:
        res = altare_pub.publish_site_dir_to_altare(
            site, "", publish_url=url, publish_token=TOKEN, workers=2
        )
        assert res["status"] == "published"
        assert state["current"]["slot"].endswith(":45Z")
        assert f"releases/{res['release']}/index.html" in state["objects"]
        assert f"releases/{res['release']}/admin/index.html" not in state["objects"]
    finally:
        server.shutdown()
        server.server_close()


def test_publish_to_altare_rejects_non_local_http_url(tmp_path):
    zip_path = tmp_path / "site.zip"
    digest, _ = _make_zip(zip_path, _valid_files("v1"))
    with pytest.raises(altare_pub.AltarePublishError, match="HTTPS"):
        altare_pub.publish_to_altare(
            SLOT_1,
            zip_path,
            digest,
            publish_url="http://example.com",
            publish_token=TOKEN,
        )


def test_publish_to_altare_runs_readback_on_already_published(tmp_path, monkeypatch):
    zip_path = tmp_path / "site.zip"
    digest, _ = _make_zip(zip_path, _valid_files("v1"))
    server, url, _ = _start_mock_altare()
    calls = []

    def fake_verify(readback_url, slot, sha256, **kwargs):
        calls.append((readback_url, slot, sha256))
        return None

    monkeypatch.setattr(altare_pub.readback, "verify_readback", fake_verify)
    try:
        altare_pub.publish_to_altare(SLOT_1, zip_path, digest, publish_url=url, publish_token=TOKEN, workers=2)
        res = altare_pub.publish_to_altare(
            SLOT_1,
            zip_path,
            digest,
            publish_url=url,
            publish_token=TOKEN,
            readback_url="https://skytical.tech",
            workers=2,
        )
        assert res["status"] == "already_published"
        assert calls == [("https://skytical.tech", SLOT_1, digest)]
    finally:
        server.shutdown()
        server.server_close()


def test_paused_mirror_avoids_packaging_site(tmp_path, monkeypatch):
    session = altare_pub.requests.Session()
    def paused(method, url, **kwargs):
        assert method == "GET" and url == "https://example.org/current"
        assert kwargs["allow_redirects"] is False
        response = altare_pub.requests.Response()
        response.status_code = 402
        return response

    monkeypatch.setattr(session, "request", paused)
    monkeypatch.setattr(altare_pub.backup_producer, "package_audited_site",
                        lambda *a, **kw: pytest.fail("paused mirror should not package site"))
    with pytest.raises(altare_pub.AltarePublishError, match="HTTP 402"):
        altare_pub.publish_site_dir_to_altare(tmp_path, publish_url="https://example.org",
                                             publish_token=TOKEN, session=session)
