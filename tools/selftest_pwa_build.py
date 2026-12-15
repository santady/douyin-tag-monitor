#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Offline regression tests for PWA staging, caching, icons, and leak checks."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

from PIL import Image

import build_pwa


ROOT = Path(__file__).resolve().parents[1]
PUBLIC = ROOT / "frontend" / "public"


NODE_WORKER_HARNESS = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

(async () => {
  const [workerPath, configPath] = process.argv.slice(1);
  const config = JSON.parse(fs.readFileSync(configPath, 'utf8'));
  const listeners = {};
  const store = new Map();
  const deleted = [];
  const fetchCalls = [];
  let added = [];
  let offline = false;
  let skipped = 0;
  let claimed = 0;
  const scope = 'https://example.test/repo/';
  const keyFor = (request, ignoreSearch) => {
    const url = new URL(request.url || request);
    if (ignoreSearch) url.search = '';
    return url.href;
  };
  const cache = {
    async addAll(paths) {
      added = Array.from(paths);
      for (const path of paths) {
        const url = new URL(path, scope).href;
        store.set(url, new Response('precache:' + path));
      }
    },
    async match(request, options) {
      const response = store.get(keyFor(request, options && options.ignoreSearch));
      return response ? response.clone() : undefined;
    },
    async put(request, response) {
      store.set(keyFor(request), response.clone());
    },
  };
  const context = {
    caches: {
      async open() { return cache; },
      async match(request, options) { return cache.match(request, options); },
      async keys() { return [config.cache, config.cache + '-old', 'pulse-atlas-data-v2', 'unrelated-cache']; },
      async delete(key) { deleted.push(key); return true; },
    },
    async fetch(request, options) {
      fetchCalls.push({ url: request.url, options });
      if (offline) throw new Error('offline');
      return new Response(request.mode === 'navigate' ? 'network-index' : 'network-asset', { status: 200 });
    },
    Response,
    URL,
    self: {
      location: { origin: 'https://example.test' },
      registration: { scope },
      addEventListener(name, listener) { listeners[name] = listener; },
      async skipWaiting() { skipped += 1; },
      clients: { async claim() { claimed += 1; } },
    },
  };
  vm.runInNewContext(fs.readFileSync(workerPath, 'utf8'), context, { filename: 'sw.js' });

  let pending;
  listeners.install({ waitUntil(value) { pending = value; } });
  await pending;
  assert.deepEqual(added, config.precache);
  assert.equal(skipped, 1);
  fetchCalls.length = 0;

  const dispatch = request => {
    let response;
    listeners.fetch({ request, respondWith(value) { response = value; } });
    return response || null;
  };
  for (const request of [
    { url: scope + 'api/state', method: 'POST', mode: 'cors' },
    { url: scope + 'api/state', method: 'GET', mode: 'cors' },
    { url: scope + 'noteapi/api/state', method: 'GET', mode: 'navigate' },
    { url: scope + 'file/chart.png', method: 'GET', mode: 'navigate' },
    { url: scope + 'index.html', method: 'GET', mode: 'navigate' },
    { url: 'https://other.test/repo/index.html', method: 'GET', mode: 'navigate' },
  ]) {
    // The ordinary index navigation is tested separately below.
    if (request.url === scope + 'index.html') continue;
    assert.equal(await dispatch(request), null);
  }
  assert.equal(fetchCalls.length, 0);

  const navigation = await dispatch({ url: scope, method: 'GET', mode: 'navigate' });
  assert.equal(await navigation.text(), 'network-index');
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(await store.get(config.indexUrl).text(), 'network-index');

  store.set(config.indexUrl, new Response('offline-index'));
  offline = true;
  const fallback = await dispatch({ url: scope + '#/overview', method: 'GET', mode: 'navigate' });
  assert.equal(await fallback.text(), 'offline-index');
  offline = false;

  const asset = config.assets[0];
  const assetUrl = new URL(asset, scope).href;
  fetchCalls.length = 0;
  const cached = await dispatch({ url: assetUrl + '?cache=1', method: 'GET', mode: 'cors' });
  assert.equal(await cached.text(), 'precache:' + asset);
  assert.equal(fetchCalls.length, 0);

  store.delete(assetUrl);
  const fetched = await dispatch({ url: assetUrl, method: 'GET', mode: 'cors' });
  assert.equal(await fetched.text(), 'network-asset');
  assert.equal(fetchCalls.length, 1);

  pending = undefined;
  listeners.activate({ waitUntil(value) { pending = value; } });
  await pending;
  assert.deepEqual(deleted, [config.cache + '-old']);
  assert.equal(claimed, 1);
  console.log('service worker behavior passed');
})().catch(error => {
  console.error(error.message);
  process.exitCode = 1;
});
"""


class PwaBuildTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix="pwa-selftest-")
        self.root = Path(self.temporary.name)
        self.public = self.root / "frontend" / "public"
        self.source = self.root / "frontend" / "dist"
        self.output = self.root / "pwa"
        shutil.copytree(PUBLIC, self.public)
        shutil.copytree(self.public, self.source)
        assets = self.source / "assets"
        (assets / "nested").mkdir(parents=True)
        (assets / "index-12345678.js").write_text(
            "const token = '';\nconst giteeToken = '';\n"
            "if (navigator.serviceWorker) navigator.serviceWorker.register('./sw.js');\n",
            encoding="utf-8",
        )
        (assets / "index-87654321.css").write_text("body{color:#102a2a}", encoding="utf-8")
        (assets / "nested" / "data-abcdef012345.json").write_text('{"public":true}', encoding="utf-8")
        (assets / "font-abcdef012345.woff2").write_bytes(b"\x00asm\x00\x00\x00\x01binary")
        (self.source / "index.html").write_text(
            '<!doctype html><html><head>'
            '<link rel="manifest" href="./manifest.webmanifest">'
            '<link rel="icon" type="image/svg+xml" href="./icon.svg">'
            '<link rel="apple-touch-icon" href="./apple-touch-icon.png">'
            '<link rel="stylesheet" href="./assets/index-87654321.css">'
            '<script type="module" src="./assets/index-12345678.js"></script>'
            '</head><body><div id="app"></div></body></html>',
            encoding="utf-8",
        )
        self.output.mkdir()
        (self.output / "stale.txt").write_text("old shell", encoding="utf-8")

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def build(self, output: Path | None = None):
        return build_pwa.build_pwa(self.source, output or self.output, self.public)

    @staticmethod
    def worker_config(output: Path):
        worker = (output / "sw.js").read_text(encoding="utf-8")
        cache = json.loads(re.search(r"const CACHE = (.+);", worker).group(1))
        precache = json.loads(re.search(r"const PRECACHE = (\[[\s\S]*?\]);", worker).group(1))
        assets = json.loads(re.search(r"const ASSET_PATHS = new Set\((\[[\s\S]*?\])", worker).group(1))
        return worker, cache, precache, assets

    def test_stages_every_vite_asset_and_precaches_shell(self) -> None:
        result = self.build()
        self.assertFalse((self.output / "stale.txt").exists())
        self.assertFalse((self.output / "sw.template.js").exists())
        self.assertTrue((self.output / "sw.js").is_file())
        self.assertEqual(result.file_count, sum(path.is_file() for path in self.output.rglob("*")))
        self.assertEqual(result.asset_count, 4)
        self.assertTrue(result.cache_name.startswith(build_pwa.CACHE_PREFIX))
        for relative in ("index.html", "icon.svg", "assets/index-12345678.js",
                         "assets/index-87654321.css", "assets/nested/data-abcdef012345.json",
                         "assets/font-abcdef012345.woff2"):
            self.assertEqual((self.source / relative).read_bytes(), (self.output / relative).read_bytes())
        worker, cache, precache, assets = self.worker_config(self.output)
        expected_assets = {
            "./assets/index-12345678.js",
            "./assets/index-87654321.css",
            "./assets/nested/data-abcdef012345.json",
            "./assets/font-abcdef012345.woff2",
        }
        self.assertEqual(set(assets), expected_assets)
        self.assertEqual(cache, result.cache_name)
        for required in ["./index.html", "./manifest.webmanifest",
                         *("./" + name for name in build_pwa.ICON_FILES),
                         "./icon.svg", *expected_assets]:
            self.assertIn(required, precache)
        self.assertEqual(len(precache), len(set(precache)))
        self.assertIn("req.mode === 'navigate'", worker)
        self.assertIn("fetch(req, { cache: 'no-store' })", worker)
        self.assertIn("caches.match(INDEX_URL)", worker)
        self.assertIn("ASSET_PATHS.has(url.pathname)", worker)
        self.assertIn("req.method !== 'GET'", worker)
        self.assertIn("key.startsWith('pulse-atlas-shell-') && key !== CACHE", worker)
        # 数据缓存归应用自己管，shell 升级不能把它一起删掉。
        self.assertIn("pulse-atlas-data-", worker)
        self.assertNotIn("pulse-atlas-data-v2'", worker)
        self.assertIn(r"^\/(?:api|noteapi|file)(?:\/|$)", worker)
        self.assertNotIn("keys.filter(k => k !== CACHE)", worker)

    @unittest.skipUnless(shutil.which("node"), "Node.js is required for worker behavior checks")
    def test_service_worker_behavior_in_isolated_vm(self) -> None:
        self.build()
        _, cache, precache, assets = self.worker_config(self.output)
        config = self.root / "worker-config.json"
        config.write_text(json.dumps({
            "cache": cache,
            "precache": precache,
            "assets": assets,
            "indexUrl": "https://example.test/repo/index.html",
        }), encoding="utf-8")
        environment = os.environ.copy()
        environment["NODE_OPTIONS"] = ""
        result = subprocess.run(
            [shutil.which("node"), "--eval", NODE_WORKER_HARNESS,
             str(self.output / "sw.js"), str(config)],
            cwd=self.root, env=environment, text=True, encoding="utf-8",
            capture_output=True, timeout=20,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("service worker behavior passed", result.stdout)

    def test_icons_are_deterministic_opaque_and_maskable_padded(self) -> None:
        first, second = self.root / "pwa-first", self.root / "pwa-second"
        first_result = self.build(first)
        second_result = self.build(second)
        self.assertEqual(first_result.cache_name, second_result.cache_name)
        first_files = {path.relative_to(first): path.read_bytes() for path in first.rglob("*") if path.is_file()}
        second_files = {path.relative_to(second): path.read_bytes() for path in second.rglob("*") if path.is_file()}
        self.assertEqual(first_files, second_files)
        for name in build_pwa.ICON_FILES:
            # PNG compression can differ between Pillow/zlib releases.  The
            # checked-in icons must match generated pixels, not container bytes.
            with Image.open(self.public / name) as expected, Image.open(first / name) as generated:
                self.assertEqual(expected.size, generated.size, name)
                self.assertEqual(expected.mode, generated.mode, name)
                self.assertEqual(expected.tobytes(), generated.tobytes(), name)
        for name, size in (("icon-192.png", 192), ("icon-512.png", 512),
                           ("icon-maskable-192.png", 192), ("icon-maskable-512.png", 512),
                           ("apple-touch-icon.png", 180)):
            with Image.open(first / name) as image:
                self.assertEqual(image.size, (size, size))
                self.assertEqual(image.mode, "RGBA")
                self.assertEqual(image.getchannel("A").getextrema(), (255, 255))
        for name in ("icon-maskable-192.png", "icon-maskable-512.png"):
            build_pwa._validate_maskable_icon(first / name, first)

    def test_leak_scan_fails_closed_without_disclosing_values(self) -> None:
        payloads = [
            "ghp_" + "A" * 36,
            "github_pat_" + "B" * 40,
            'dbcl2="' + "C" * 32 + '"',
            'token="' + "D" * 32 + '"',
            'giteeToken="' + "F" * 32 + '"',
            'DOUYIN_COOKIE="' + "G" * 32 + '"',
            "Bearer " + "E" * 32,
            "-----BEGIN PRIVATE KEY-----",
        ]
        leak_file = self.source / "assets" / "leak-abcdef012345.js"
        for payload in payloads:
            with self.subTest(rule=payload.split("=", 1)[0].split()[0]):
                leak_file.write_text(payload + ";\n", encoding="utf-8")
                with self.assertRaises(build_pwa.PwaBuildError) as caught:
                    self.build()
                message = str(caught.exception)
                self.assertIn("credential-like content", message)
                self.assertNotIn(payload, message)
                self.assertEqual((self.output / "stale.txt").read_text(encoding="utf-8"), "old shell")
                self.assertFalse((self.output / "sw.js").exists())

    def test_safe_source_identifiers_and_empty_defaults_are_not_leaks(self) -> None:
        safe = self.root / "safe-text"
        safe.mkdir()
        (safe / "app.js").write_text(
            "const token = ''; const giteeToken = '';\n"
            "if (auth.token) headers.set('Authorization', `Bearer ${auth.token}`);\n"
            "const password = ''; const cookie = document.cookie;\n",
            encoding="utf-8",
        )
        (safe / "hash.json").write_text('{"sha":"' + "f" * 64 + '"}', encoding="utf-8")
        build_pwa.scan_text_assets(safe)

    def test_missing_manifest_icon_and_index_asset_fail_before_replacement(self) -> None:
        manifest_path = self.public / "manifest.webmanifest"
        original_manifest = manifest_path.read_bytes()
        manifest = json.loads(original_manifest)
        manifest["icons"][0]["src"] = "./missing-icon.png"
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        with self.assertRaisesRegex(build_pwa.PwaBuildError, "missing referenced public file"):
            self.build()
        self.assertEqual((self.output / "stale.txt").read_text(encoding="utf-8"), "old shell")
        manifest_path.write_bytes(original_manifest)

        index_path = self.source / "index.html"
        index_path.write_text(index_path.read_text(encoding="utf-8").replace(
            "./assets/index-12345678.js", "./assets/missing-12345678.js"), encoding="utf-8")
        with self.assertRaisesRegex(build_pwa.PwaBuildError, "missing referenced public file"):
            self.build()
        self.assertEqual((self.output / "stale.txt").read_text(encoding="utf-8"), "old shell")

    def test_requires_vite_dist_and_nonoverlapping_trees(self) -> None:
        shutil.rmtree(self.source)
        with self.assertRaisesRegex(build_pwa.PwaBuildError, "frontend/dist is missing"):
            self.build()
        self.source.mkdir()
        (self.source / "index.html").write_text("<html>legacy monolith</html>", encoding="utf-8")
        with self.assertRaises(build_pwa.PwaBuildError):
            self.build()
        with self.assertRaisesRegex(build_pwa.PwaBuildError, "must not overlap"):
            build_pwa.build_pwa(self.source, self.source / "nested-output", self.public)

    def test_workflow_publishes_only_main_with_existing_secret(self) -> None:
        workflow = (ROOT / ".github/workflows/pwa.yml").read_text(encoding="utf-8")
        package = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))
        self.assertEqual(package["scripts"]["build:pwa"], "python tools/build_pwa.py")
        self.assertIn("branches:\n      - main", workflow)
        self.assertIn("workflow_dispatch:", workflow)
        self.assertIn("github.ref == 'refs/heads/main'", workflow)
        self.assertIn("secrets.PWA_PUSH_TOKEN", workflow)
        self.assertIn("git clone --depth 1 --branch main", workflow)
        self.assertIn("rsync -a --checksum --delete", workflow)
        self.assertIn("git -c \"http.extraheader=Authorization: Basic $AUTH\" push origin HEAD:main", workflow)
        self.assertNotIn("push --force", workflow)
        self.assertNotIn("checkout --orphan", workflow)
        self.assertNotIn("refs/heads/mirror", workflow)
        self.assertNotIn("server.py", workflow)


if __name__ == "__main__":
    unittest.main(verbosity=2)
