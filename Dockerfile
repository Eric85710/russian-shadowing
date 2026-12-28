FROM python:3.12-slim
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg curl ca-certificates \
 && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir edge-tts==7.4.3
# 要裝哪個 AI 指令列工具（官方安裝腳本）：claude、codex、antigravity，用 API 的話填 none
ARG AI_CLI=claude
RUN set -e; export HOME=/opt/cli; mkdir -p $HOME; \
    case "$AI_CLI" in \
      claude)      curl -fsSL https://claude.ai/install.sh | bash ;; \
      codex)       curl -fsSL https://chatgpt.com/codex/install.sh | sh ;; \
      antigravity) curl -fsSL https://antigravity.google/cli/install.sh | bash ;; \
      none)        ;; \
      *)           echo "AI_CLI 不認得：$AI_CLI"; exit 1 ;; \
    esac; \
    chmod -R a+rX /opt/cli
ENV PATH=/opt/cli/.local/bin:$PATH
WORKDIR /app
COPY pipeline.py providers.py common.py server.py worker.py userdb.py backup.py ./
COPY web ./web
RUN mkdir -p library data inbox userdata backups
ENV IN_DOCKER=1 HOME=/tmp DISABLE_AUTOUPDATER=1 PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 TZ=Asia/Taipei
USER 1000:1000
CMD ["python", "server.py"]
