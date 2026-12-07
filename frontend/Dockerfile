# Build context is the repository root (the dashboard imports the SDK from ../sdk).
FROM node:20.18.1-alpine AS build
WORKDIR /src
COPY sdk ./sdk
COPY frontend/package.json frontend/package-lock.json ./frontend/
RUN cd frontend && npm ci
COPY frontend ./frontend
RUN cd frontend && npm run build

FROM nginx:1.27.3-alpine
COPY frontend/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /src/frontend/dist /usr/share/nginx/html
EXPOSE 80
