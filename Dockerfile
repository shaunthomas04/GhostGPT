# GhostGPT server — BACKEND ONLY. The image ships the FastAPI app + the agent;
# frontends are deliberately separate (host any UI anywhere and point it here —
# set CORS_ORIGIN for cross-origin frontends, or volume-mount a built SPA at
# /app/web/dist to serve one from this container). Run instructions, including
# the canonical `docker run` line: backend/README.md.

FROM python:3.12-slim
WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt "fastapi>=0.115" "uvicorn[standard]>=0.32"

COPY ghostgpt/ ghostgpt/
COPY backend/ backend/

# Manifest cache, Bungie tokens, and the audit log live here — volume-mount it
# or the ~150 MB manifest re-downloads on every container start.
ENV GHOSTGPT_HOME=/data
VOLUME /data

EXPOSE 8000
# ONE worker: conversation memory (MemorySaver) is in-process. Scale up only
# after swapping in a durable checkpointer.
CMD ["uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8000"]
