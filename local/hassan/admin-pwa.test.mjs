import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import http from 'node:http';
import {spawn} from 'node:child_process';
import {fileURLToPath} from 'node:url';
import adminConfig from './admin.vite.config.mjs';
import adminProdConfig from './admin.production.vite.config.mjs';
import miniConfig from './mini.vite.config.mjs';
import {
  omarAdminPwa,
  ADMIN_PWA_TITLE,
  ADMIN_PWA_SHORT_NAME,
  ADMIN_PWA_THEME_COLOR,
  ADMIN_PWA_BACKGROUND_COLOR,
} from './admin-pwa.mjs';

const directory = path.dirname(fileURLToPath(import.meta.url));
const workspace = path.resolve(directory, '../..');
const distRoot = path.join(workspace, '.local/hassan/frontend-dist');

function readPngDimensions(buffer) {
  assert.equal(buffer.subarray(0, 8).toString('hex'), '89504e470d0a1a0a', 'Invalid PNG signature');
  assert.equal(buffer.subarray(12, 16).toString('ascii'), 'IHDR', 'Missing IHDR chunk');
  return {
    width: buffer.readUInt32BE(16),
    height: buffer.readUInt32BE(20),
    bitDepth: buffer[24],
    colorType: buffer[25],
  };
}

function httpGet(port, urlPath) {
  return new Promise((resolve, reject) => {
    const req = http.get({host: '127.0.0.1', port, path: urlPath}, res => {
      const chunks = [];
      res.on('data', chunk => chunks.push(chunk));
      res.on('end', () => {
        resolve({
          statusCode: res.statusCode,
          headers: res.headers,
          body: Buffer.concat(chunks),
        });
      });
    });
    req.on('error', reject);
  });
}

test('Admin PWA plugin is scoped strictly to Admin and excluded from Mini', async () => {
  assert.equal(omarAdminPwa({workspace, app: 'mini', mode: 'hassan'}), null);
  assert.equal(omarAdminPwa({workspace, app: 'mini', mode: 'omar'}), null);
  assert.equal(omarAdminPwa({workspace, app: 'admin', mode: 'production'}), null);

  const admin = await adminConfig({mode: 'hassan'});
  const adminProd = await adminProdConfig({mode: 'hassan'});
  const mini = await miniConfig({mode: 'hassan'});

  assert.ok(admin.plugins.flat().filter(Boolean).some(p => p.name === 'hassan-admin-pwa'));
  assert.ok(adminProd.plugins.flat().filter(Boolean).some(p => p.name === 'hassan-admin-pwa'));
  assert.ok(!mini.plugins.flat().filter(Boolean).some(p => p.name === 'hassan-admin-pwa'));
});

test('Production Admin bundle contains iPhone standalone metadata, manifest, icons, safe-area CSS, and zero Mini leakage', () => {
  const adminDist = path.join(distRoot, 'admin');
  const miniDist = path.join(distRoot, 'mini');

  const adminHtml = fs.readFileSync(path.join(adminDist, 'index.html'), 'utf8');
  assert.ok(adminHtml.includes(`<title>${ADMIN_PWA_TITLE}</title>`));
  assert.ok(adminHtml.includes('viewport-fit=cover'));
  assert.ok(adminHtml.includes('<link rel="manifest" href="/admin/manifest.webmanifest">'));
  assert.ok(adminHtml.includes(`<meta name="theme-color" content="${ADMIN_PWA_THEME_COLOR}">`));
  assert.ok(adminHtml.includes(`<meta name="application-name" content="${ADMIN_PWA_TITLE}">`));
  assert.ok(adminHtml.includes(`<meta name="apple-mobile-web-app-title" content="${ADMIN_PWA_SHORT_NAME}">`));
  assert.ok(adminHtml.includes('<meta name="apple-mobile-web-app-capable" content="yes">'));
  assert.ok(adminHtml.includes('<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">'));
  assert.ok(adminHtml.includes('<link rel="apple-touch-icon" sizes="180x180" href="/admin/icons/apple-touch-icon.png">'));
  assert.ok(adminHtml.includes('<link rel="icon" type="image/svg+xml" href="/admin/icons/icon.svg">'));
  assert.ok(adminHtml.includes('<link rel="icon" type="image/png" sizes="32x32" href="/admin/icons/favicon-32x32.png">'));
  assert.ok(adminHtml.includes('<link rel="icon" type="image/png" sizes="16x16" href="/admin/icons/favicon-16x16.png">'));
  assert.ok(adminHtml.includes('<link rel="icon" type="image/x-icon" href="/admin/favicon.ico">'));
  assert.ok(!adminHtml.includes('/mini/manifest.webmanifest'));
  assert.ok(!adminHtml.includes('Hassan Ragab Cashier'));

  // Mini remains separate and unaffected
  const miniHtml = fs.readFileSync(path.join(miniDist, 'index.html'), 'utf8');
  assert.ok(miniHtml.includes('<title>Hassan Ragab Cashier</title>'));
  assert.ok(miniHtml.includes('<link rel="manifest" href="/mini/manifest.webmanifest">'));
  assert.ok(!miniHtml.includes('/admin/manifest.webmanifest'));
  assert.ok(!miniHtml.includes(ADMIN_PWA_TITLE));

  // Verify Admin manifest content
  const manifest = JSON.parse(fs.readFileSync(path.join(adminDist, 'manifest.webmanifest'), 'utf8'));
  assert.equal(manifest.name, ADMIN_PWA_TITLE);
  assert.equal(manifest.short_name, ADMIN_PWA_SHORT_NAME);
  assert.equal(manifest.id, '/admin/');
  assert.equal(manifest.start_url, '/admin/');
  assert.equal(manifest.scope, '/admin/');
  assert.equal(manifest.display, 'standalone');
  assert.equal(manifest.lang, 'ar');
  assert.equal(manifest.dir, 'rtl');
  assert.equal(manifest.theme_color, ADMIN_PWA_THEME_COLOR);
  assert.equal(manifest.background_color, ADMIN_PWA_BACKGROUND_COLOR);

  const expectedPngIcons = [
    {src: '/admin/icons/apple-touch-icon.png', width: 180, height: 180, purpose: 'any'},
    {src: '/admin/icons/icon-192x192.png', width: 192, height: 192, purpose: 'any'},
    {src: '/admin/icons/icon-512x512.png', width: 512, height: 512, purpose: 'any'},
    {src: '/admin/icons/icon-maskable-192x192.png', width: 192, height: 192, purpose: 'maskable'},
    {src: '/admin/icons/icon-maskable-512x512.png', width: 512, height: 512, purpose: 'maskable'},
  ];

  for (const expected of expectedPngIcons) {
    const entry = manifest.icons.find(i => i.src === expected.src && i.purpose === expected.purpose);
    assert.ok(entry, `Missing Admin manifest icon entry for ${expected.src} (${expected.purpose})`);
    assert.equal(entry.sizes, `${expected.width}x${expected.height}`);
    assert.equal(entry.type, 'image/png');

    const diskPath = path.join(adminDist, expected.src.replace(/^\/admin\//, ''));
    const dims = readPngDimensions(fs.readFileSync(diskPath));
    assert.equal(dims.width, expected.width);
    assert.equal(dims.height, expected.height);
  }

  for (const [relPath, w, h] of [
    ['apple-touch-icon.png', 180, 180],
    ['icons/favicon-32x32.png', 32, 32],
    ['icons/favicon-16x16.png', 16, 16],
  ]) {
    const dims = readPngDimensions(fs.readFileSync(path.join(adminDist, relPath)));
    assert.equal(dims.width, w);
    assert.equal(dims.height, h);
  }

  const assetsDir = path.join(adminDist, 'assets');
  const cssBundle = fs.readdirSync(assetsDir)
    .filter(f => f.endsWith('.css'))
    .map(f => fs.readFileSync(path.join(assetsDir, f), 'utf8'))
    .join('\n');
  assert.ok(cssBundle.includes('.padding-safe-bottom'), 'BottomNav safe-area rule compiled into Admin CSS');
  assert.ok(cssBundle.includes('env(safe-area-inset-bottom'), 'iPhone safe-area-inset-bottom support present');

  const jsBundle = fs.readdirSync(assetsDir)
    .filter(f => f.endsWith('.js'))
    .map(f => fs.readFileSync(path.join(assetsDir, f), 'utf8'))
    .join('\n');
  assert.ok(!jsBundle.includes('serviceWorker.register'), 'No service worker registration allowed');
  assert.ok(!jsBundle.includes('caches.open'), 'No Cache Storage offline caching allowed');
  assert.ok(jsBundle.includes('hr:admin_token'), 'Namespaced Admin auth token preserved');
});

test('Node frontend server serves Admin PWA manifest, Apple Touch Icons, favicons, and keeps /admin/ and /mini/ separate', async () => {
  const testPort = 18428;
  const child = spawn(process.execPath, [path.join(workspace, 'frontend/server.mjs')], {
    env: {...process.env, PORT: String(testPort), BACKEND_URL: 'http://127.0.0.1:5204'},
    stdio: ['ignore', 'pipe', 'pipe'],
  });

  await new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error('Timed out waiting for frontend server')), 5000);
    child.stdout.on('data', data => {
      if (String(data).includes(`listening on 0.0.0.0:${testPort}`)) {
        clearTimeout(timer);
        resolve();
      }
    });
    child.on('exit', code => {
      clearTimeout(timer);
      reject(new Error(`Server exited early with code ${code}`));
    });
  });

  try {
    const rootRedirect = await httpGet(testPort, '/');
    assert.equal(rootRedirect.statusCode, 302);
    assert.equal(rootRedirect.headers.location, '/admin/');

    const adminRedirect = await httpGet(testPort, '/admin');
    assert.equal(adminRedirect.statusCode, 302);
    assert.equal(adminRedirect.headers.location, '/admin/');

    const adminIndex = await httpGet(testPort, '/admin/');
    assert.equal(adminIndex.statusCode, 200);
    assert.equal(adminIndex.headers['content-type'], 'text/html; charset=utf-8');
    const adminHtml = adminIndex.body.toString('utf8');
    assert.ok(adminHtml.includes('<title>Hassan Ragab Admin</title>'));
    assert.ok(adminHtml.includes('<link rel="manifest" href="/admin/manifest.webmanifest">'));
    assert.ok(adminHtml.includes('viewport-fit=cover'));

    const manifestRes = await httpGet(testPort, '/admin/manifest.webmanifest');
    assert.equal(manifestRes.statusCode, 200);
    assert.equal(manifestRes.headers['content-type'], 'application/manifest+json; charset=utf-8');
    const manifestJson = JSON.parse(manifestRes.body.toString('utf8'));
    assert.equal(manifestJson.name, 'Hassan Ragab Admin');
    assert.equal(manifestJson.short_name, 'HR Admin');
    assert.equal(manifestJson.id, '/admin/');
    assert.equal(manifestJson.start_url, '/admin/');
    assert.equal(manifestJson.scope, '/admin/');
    assert.equal(manifestJson.display, 'standalone');
    assert.equal(manifestJson.lang, 'ar');
    assert.equal(manifestJson.dir, 'rtl');

    for (const [urlPath, w, h] of [
      ['/admin/icons/apple-touch-icon.png', 180, 180],
      ['/admin/apple-touch-icon.png', 180, 180],
      ['/apple-touch-icon.png', 180, 180],
      ['/admin/icons/icon-192x192.png', 192, 192],
      ['/admin/icons/icon-512x512.png', 512, 512],
      ['/admin/icons/icon-maskable-192x192.png', 192, 192],
      ['/admin/icons/icon-maskable-512x512.png', 512, 512],
      ['/admin/icons/favicon-32x32.png', 32, 32],
      ['/admin/icons/favicon-16x16.png', 16, 16],
    ]) {
      const iconRes = await httpGet(testPort, urlPath);
      assert.equal(iconRes.statusCode, 200, `Failed to fetch ${urlPath}`);
      assert.equal(iconRes.headers['content-type'], 'image/png');
      const dims = readPngDimensions(iconRes.body);
      assert.equal(dims.width, w);
      assert.equal(dims.height, h);
    }

    const svgRes = await httpGet(testPort, '/admin/icons/icon.svg');
    assert.equal(svgRes.statusCode, 200);
    assert.equal(svgRes.headers['content-type'], 'image/svg+xml');

    const icoRes = await httpGet(testPort, '/admin/favicon.ico');
    assert.equal(icoRes.statusCode, 200);
    assert.equal(icoRes.headers['content-type'], 'image/x-icon');

    // Verify Mini PWA still works independently
    const miniManifestRes = await httpGet(testPort, '/mini/manifest.webmanifest');
    assert.equal(miniManifestRes.statusCode, 200);
    const miniManifest = JSON.parse(miniManifestRes.body.toString('utf8'));
    assert.equal(miniManifest.name, 'Hassan Ragab Cashier');
    assert.equal(miniManifest.start_url, '/mini/');
    assert.equal(miniManifest.scope, '/mini/');
  } finally {
    child.kill('SIGTERM');
  }
});
