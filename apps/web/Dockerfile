# Stage 1: Build Frontend (Next.js Static Export)
FROM node:20-alpine AS builder

RUN apk update && apk upgrade --no-cache

WORKDIR /app/web

# Cache NPM dependencies
COPY apps/web/package*.json ./
RUN npm ci

# Issue #608 P0 flags. Next.js inlines NEXT_PUBLIC_* during `npm run build`, so a
# runtime environment variable would have no effect: they must be build args.
ARG NEXT_PUBLIC_ENABLE_FORECAST=false
ARG NEXT_PUBLIC_ENABLE_FLOOD_DEPTH_HAZARD=false
ENV NEXT_PUBLIC_ENABLE_FORECAST=$NEXT_PUBLIC_ENABLE_FORECAST
ENV NEXT_PUBLIC_ENABLE_FLOOD_DEPTH_HAZARD=$NEXT_PUBLIC_ENABLE_FLOOD_DEPTH_HAZARD

# Copy web source and build static export assets
COPY apps/web ./
RUN npm run build

# Stage 2: Production Nginx Server
FROM nginx:1.27-alpine

RUN apk update && apk upgrade --no-cache

COPY apps/web/nginx.conf /etc/nginx/conf.d/default.conf
# Relative include in nginx.conf resolves against the nginx prefix (/etc/nginx)
COPY apps/web/nginx_security_headers.conf /etc/nginx/nginx_security_headers.conf
COPY --from=builder /app/web/out /usr/share/nginx/html

EXPOSE 80

HEALTHCHECK --interval=30s --timeout=5s --start-period=3s --retries=3 \
  CMD wget --no-verbose --tries=1 --spider http://localhost:80/healthz || exit 1

CMD ["nginx", "-g", "daemon off;"]
