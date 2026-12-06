FROM node:22-alpine AS build

WORKDIR /app

COPY package.json package-lock.json ./
RUN npm ci

COPY . .
# Baked into the console. The quick start serves the site at this origin.
ARG CONSOLE_API_BASE_URL=http://127.0.0.1:8000
ENV VITE_API_BASE_URL=$CONSOLE_API_BASE_URL
ENV VITE_CONSOLE_API_URL=$CONSOLE_API_BASE_URL
RUN npm run build

FROM caddy:2.10-alpine

COPY --from=build /app/dist /srv
