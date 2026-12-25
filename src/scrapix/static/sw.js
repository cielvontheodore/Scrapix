// Network first, cache as fallback. API calls are never cached.
const CACHE = "scrapix-shell-v46";
const SHELL = [
  "/", "/manifest.webmanifest", "/icon-192.png", "/icon-512.png", "/icon-maskable-512.png",
  "/fonts/inter-latin-var.woff2", "/vendor/hls.min.js",
  "/pdfjs/build/pdf.min.mjs", "/pdfjs/build/pdf.worker.min.mjs",
  "/vendor/codemirror/codemirror.min.js", "/vendor/codemirror/codemirror.min.css",
  "/vendor/codemirror/mode/javascript/javascript.min.js", "/vendor/codemirror/mode/xml/xml.min.js",
  "/vendor/codemirror/mode/css/css.min.js", "/vendor/codemirror/mode/htmlmixed/htmlmixed.min.js",
  "/vendor/codemirror/mode/markdown/markdown.min.js", "/vendor/codemirror/mode/python/python.min.js",
  "/vendor/codemirror/mode/clike/clike.min.js", "/vendor/codemirror/mode/shell/shell.min.js",
  "/vendor/codemirror/mode/yaml/yaml.min.js", "/vendor/codemirror/mode/sql/sql.min.js",
  "/vendor/codemirror/mode/php/php.min.js",
  "/vendor/codemirror/addon/closebrackets.min.js", "/vendor/codemirror/addon/matchbrackets.min.js",
  "/vendor/codemirror/addon/comment.min.js", "/vendor/codemirror/addon/searchcursor.min.js",
  "/vendor/codemirror/addon/active-line.min.js"
];

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)));
  self.skipWaiting();
});

self.addEventListener("activate", (e) => {
  e.waitUntil(
    caches
      .keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || url.pathname.startsWith("/api/")) return;
  e.respondWith(
    fetch(e.request)
      .then((res) => {
        if (res.ok && SHELL.includes(url.pathname)) {
          const copy = res.clone();
          caches.open(CACHE).then((c) => c.put(e.request, copy));
        }
        return res;
      })
      .catch(() => caches.match(e.request))
  );
});
