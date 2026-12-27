# The interface, built in Next.js's standalone form. The base image is pinned by the digest of its
# multi-arch index.
FROM node:24-alpine@sha256:116b800c3754b440ee0aa3ed2f20f5bf3d99a554bfd9adeea09ea8017f6e85f5 AS base
ENV NEXT_TELEMETRY_DISABLED=1

FROM base AS build
ENV COREPACK_ENABLE_DOWNLOAD_PROMPT=0
WORKDIR /app
RUN corepack enable
COPY package.json pnpm-lock.yaml pnpm-workspace.yaml ./
RUN pnpm install --frozen-lockfile
COPY next.config.ts tsconfig.json ./
COPY src src
# Source maps carry paths of the build and nothing here reads them. No page resizes an image, so
# sharp and its LGPL library stay out.
RUN pnpm build && find .next/standalone .next/static -name '*.map' -delete \
    && rm -rf .next/standalone/node_modules/.pnpm/@img+* .next/standalone/node_modules/.pnpm/sharp@*

FROM base
ENV NODE_ENV=production PORT=3200 HOSTNAME=127.0.0.1
WORKDIR /app
COPY --from=build /app/.next/standalone ./
COPY --from=build /app/.next/static ./.next/static
USER node
EXPOSE 3200
CMD ["node", "server.js"]
