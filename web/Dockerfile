FROM nginx:1.27-alpine

COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY index.html /usr/share/nginx/html/index.html
COPY styles.css /usr/share/nginx/html/styles.css
COPY app.js /usr/share/nginx/html/app.js
COPY sweetalert2.all.min.js sweetalert2-LICENSE.txt /usr/share/nginx/html/
COPY manifest.webmanifest /usr/share/nginx/html/manifest.webmanifest
COPY sw.js /usr/share/nginx/html/sw.js
COPY sage-logo.png sage-watermark.png sage-favicon.png /usr/share/nginx/html/
COPY guides /usr/share/nginx/html/guides
COPY certs /etc/nginx/certs

RUN chmod -R a+rX /usr/share/nginx/html
