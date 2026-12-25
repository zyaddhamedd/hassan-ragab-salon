// Admin-only iPhone-first PWA manifest, branded icons, and standalone metadata overlay.
// Never enabled by Mini or canonical default configs. Online-only: no service worker caching.
import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';

export const ADMIN_PWA_TITLE = 'Hassan Ragab Admin';
export const ADMIN_PWA_SHORT_NAME = 'HR Admin';
export const ADMIN_PWA_THEME_COLOR = '#0B0B0D';
export const ADMIN_PWA_BACKGROUND_COLOR = '#0B0B0D';
export const adminPwaStylesheet = fileURLToPath(new URL('./admin-pwa.css', import.meta.url));

function adminPwaDevMiddleware(workspace) {
  const publicRoot = path.join(workspace, 'admin/public');
  const types = {
    '.webmanifest': 'application/manifest+json; charset=utf-8',
    '.json': 'application/manifest+json; charset=utf-8',
    '.png': 'image/png',
    '.svg': 'image/svg+xml',
    '.ico': 'image/x-icon',
  };
  return (req, res, next) => {
    const rawUrl = (req.url || '/').split('?')[0];
    if (rawUrl === '/manifest.webmanifest' || rawUrl === '/admin/manifest.webmanifest') {
      const manifestPath = path.join(publicRoot, 'manifest.webmanifest');
      if (fs.existsSync(manifestPath)) {
        res.setHeader('Content-Type', 'application/manifest+json; charset=utf-8');
        res.setHeader('Cache-Control', 'no-cache');
        res.end(fs.readFileSync(manifestPath));
        return;
      }
    }
    if (
      rawUrl.startsWith('/admin/icons/') ||
      rawUrl === '/admin/favicon.ico' ||
      rawUrl === '/admin/apple-touch-icon.png' ||
      rawUrl === '/apple-touch-icon.png'
    ) {
      const rel = rawUrl === '/apple-touch-icon.png'
        ? 'icons/apple-touch-icon.png'
        : rawUrl.slice('/admin/'.length);
      const target = path.resolve(publicRoot, rel);
      if (target.startsWith(publicRoot + path.sep) && fs.existsSync(target) && fs.statSync(target).isFile()) {
        const ext = path.extname(target).toLowerCase();
        res.setHeader('Content-Type', types[ext] || 'application/octet-stream');
        res.setHeader('Cache-Control', 'no-cache');
        res.end(fs.readFileSync(target));
        return;
      }
    }
    next();
  };
}

export function omarAdminPwa({workspace, app, mode}) {
  if (app !== 'admin' || !['hassan', 'omar'].includes(mode)) return null;
  return {
    name: 'hassan-admin-pwa',
    enforce: 'post',
    configureServer(server) {
      server.middlewares.use(adminPwaDevMiddleware(workspace));
    },
    configurePreviewServer(server) {
      server.middlewares.use(adminPwaDevMiddleware(workspace));
    },
    transform(source, id) {
      const relative = path.relative(workspace, id.split('?')[0]).split(path.sep).join('/');
      if (relative === 'admin/index.tsx') {
        return {code: source + '\nimport ' + JSON.stringify(adminPwaStylesheet) + ';\n', map: null};
      }
      return null;
    },
    transformIndexHtml: {
      order: 'post',
      handler(html) {
        const nextHtml = html
          .replace(/<title>[^<]*<\/title>/, `<title>${ADMIN_PWA_TITLE}</title>`)
          .replace(
            /<meta\s+name="viewport"\s+content="width=device-width,\s*initial-scale=1\.0"\s*\/?>/,
            '<meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover" />'
          );
        return {
          html: nextHtml,
          tags: [
            {
              tag: 'meta',
              attrs: {name: 'application-name', content: ADMIN_PWA_TITLE},
              injectTo: 'head',
            },
            {
              tag: 'meta',
              attrs: {name: 'apple-mobile-web-app-title', content: ADMIN_PWA_SHORT_NAME},
              injectTo: 'head',
            },
            {
              tag: 'meta',
              attrs: {name: 'apple-mobile-web-app-capable', content: 'yes'},
              injectTo: 'head',
            },
            {
              tag: 'meta',
              attrs: {name: 'mobile-web-app-capable', content: 'yes'},
              injectTo: 'head',
            },
            {
              tag: 'meta',
              attrs: {name: 'apple-mobile-web-app-status-bar-style', content: 'black-translucent'},
              injectTo: 'head',
            },
            {
              tag: 'meta',
              attrs: {name: 'theme-color', content: ADMIN_PWA_THEME_COLOR},
              injectTo: 'head',
            },
            {
              tag: 'meta',
              attrs: {name: 'msapplication-TileColor', content: ADMIN_PWA_BACKGROUND_COLOR},
              injectTo: 'head',
            },
            {
              tag: 'meta',
              attrs: {name: 'msapplication-navbutton-color', content: ADMIN_PWA_THEME_COLOR},
              injectTo: 'head',
            },
            {
              tag: 'link',
              attrs: {rel: 'manifest', href: '/admin/manifest.webmanifest'},
              injectTo: 'head',
            },
            {
              tag: 'link',
              attrs: {rel: 'apple-touch-icon', sizes: '180x180', href: '/admin/icons/apple-touch-icon.png'},
              injectTo: 'head',
            },
            {
              tag: 'link',
              attrs: {rel: 'icon', type: 'image/svg+xml', href: '/admin/icons/icon.svg'},
              injectTo: 'head',
            },
            {
              tag: 'link',
              attrs: {rel: 'icon', type: 'image/x-icon', href: '/admin/favicon.ico'},
              injectTo: 'head',
            },
            {
              tag: 'link',
              attrs: {rel: 'icon', type: 'image/png', sizes: '32x32', href: '/admin/icons/favicon-32x32.png'},
              injectTo: 'head',
            },
            {
              tag: 'link',
              attrs: {rel: 'icon', type: 'image/png', sizes: '16x16', href: '/admin/icons/favicon-16x16.png'},
              injectTo: 'head',
            },
          ],
        };
      },
    },
  };
}
