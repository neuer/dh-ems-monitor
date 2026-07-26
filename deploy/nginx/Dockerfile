FROM node:20-alpine AS frontend-build

WORKDIR /build/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --fund=false
COPY frontend/ ./
RUN npm run build

RUN mkdir -p /font-licenses \
    && cp node_modules/@fontsource/barlow/LICENSE /font-licenses/Barlow-OFL.txt \
    && cp node_modules/@fontsource/barlow-semi-condensed/LICENSE /font-licenses/Barlow-Semi-Condensed-OFL.txt \
    && cp node_modules/@fontsource/jetbrains-mono/LICENSE /font-licenses/JetBrains-Mono-OFL.txt \
    && cp node_modules/@fontsource/noto-sans-sc/LICENSE /font-licenses/Noto-Sans-SC-OFL.txt

FROM nginx:1.27-alpine

COPY deploy/nginx/nginx.conf /etc/nginx/nginx.conf
COPY --from=frontend-build /build/frontend/dist /usr/share/nginx/html
COPY --from=frontend-build /font-licenses /usr/share/licenses/dcm-fonts
