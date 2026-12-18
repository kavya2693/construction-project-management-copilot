FROM node:22-alpine AS build
ENV COREPACK_ENABLE_DOWNLOAD_PROMPT=0
WORKDIR /web
RUN corepack enable && corepack prepare pnpm@12.10.1 --activate
COPY frontend/package.json frontend/pnpm-lock.yaml ./
RUN pnpm install --frozen-lockfile
COPY frontend .
ARG VITE_ALLOW_DEMO_TOKENS=false
ARG VITE_DIRECTOR_TOKEN=""
ARG VITE_PLANNER_TOKEN=""
ARG VITE_VIEWER_TOKEN=""
RUN pnpm build

FROM nginx:1.27-alpine
COPY docker/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /web/dist /usr/share/nginx/html
EXPOSE 80
