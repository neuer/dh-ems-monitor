FROM node:20-alpine@sha256:fb4cd12c85ee03686f6af5362a0b0d56d50c58a04632e6c0fb8363f609372293 AS frontend-build

WORKDIR /build/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --fund=false
COPY frontend/ ./
RUN npm run build

# 安全：hidden sourcemap 仍会在 dist 落盘 .map，进最终镜像前一律删除
# （nginx.conf 对 *.map 请求再兜一层 404）。
RUN find dist -name '*.map' -delete

RUN mkdir -p /font-licenses \
    && cp node_modules/@fontsource/barlow/LICENSE /font-licenses/Barlow-OFL.txt \
    && cp node_modules/@fontsource/barlow-semi-condensed/LICENSE /font-licenses/Barlow-Semi-Condensed-OFL.txt \
    && cp node_modules/@fontsource/jetbrains-mono/LICENSE /font-licenses/JetBrains-Mono-OFL.txt \
    && cp node_modules/@fontsource/noto-sans-sc/LICENSE /font-licenses/Noto-Sans-SC-OFL.txt

FROM nginx:1.30.4-alpine@sha256:97d490c12ba55b4946b01546d1c3ed324e8d41ab1c9fcb2a616aa470620e5b46

COPY deploy/nginx/nginx.conf /etc/nginx/nginx.conf
COPY --from=frontend-build /build/frontend/dist /usr/share/nginx/html
COPY --from=frontend-build /font-licenses /usr/share/licenses/dcm-fonts
