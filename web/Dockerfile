FROM nginx:1.27-alpine

COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --chmod=0644 index.html styles.css app.js manifest.webmanifest sw.js /usr/share/nginx/html/
COPY --chmod=0644 sage-logo.png sage-watermark.png sage-favicon.png /usr/share/nginx/html/
COPY --chmod=u=rwX,go=rX guides /usr/share/nginx/html/guides
COPY certs /etc/nginx/certs
