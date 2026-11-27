FROM node:24-alpine AS build
WORKDIR /app

COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM nginx:alpine
# Runs as the non-root nginx user: move the pid file to /tmp, drop the root-only "user"
# directive, and give nginx its cache folder (it creates client_temp etc. there at startup).
RUN sed -i -e 's|/var/run/nginx.pid|/tmp/nginx.pid|' -e '/^user /d' /etc/nginx/nginx.conf \
    && chown -R nginx:nginx /var/cache/nginx
COPY docker/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist/ /usr/share/nginx/html/
USER nginx
EXPOSE 8080
CMD ["nginx", "-g", "daemon off;"]
