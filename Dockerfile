# Arabic motion Telegram bot — independent host (Railway / any Docker).
# Full bot: Telegram chat, map extraction, Flow (gflow-cli), Google Vids
# generation in the bot's own Chromium, assembly, /closeall, MCP server.
# No secrets baked in. Set in the host's Variables:
#   TELEGRAM_BOT_TOKEN, GEMINI_API_KEY
#   LOGIN_WORKER_URL, LOGIN_PROXY_KEY   (Vids sign-in relay, optional)
# Persist sessions/queue with a volume mounted at /data (see entrypoint).
FROM python:3.12-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    CHROME_BINARY=/usr/bin/chromium \
    GFLOW_CLI_TELEMETRY=0 \
    DO_NOT_TRACK=1 \
    GFLOW_CLI_UPDATE_CHECK=0

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      ffmpeg curl chromium libcairo2 libglib2.0-0 libgl1 \
      fonts-noto-extra fonts-dejavu-core ca-certificates \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt ./
RUN pip install -r requirements.txt \
 && pip install "gflow-cli==0.124.0"

COPY *.py ./
COPY assets-svg ./assets-svg
COPY mcp-config.example.json proxy.json.example ./
COPY entrypoint.sh ./
RUN chmod +x entrypoint.sh \
 && mkdir -p fonts models assets output scenarios/inbox scenarios/elements \
      scenarios/vids-queue vids-home/profile gflow-home \
 && KUFI=$(find /usr/share/fonts -iname 'NotoKufiArabic*ExtraBold*' | head -1); \
    [ -n "$KUFI" ] && cp "$KUFI" fonts/NotoKufiArabic-ExtraBold.ttf || true; \
    cp /usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf fonts/ || true; \
    curl -fsSL -o models/arabic_PP-OCRv4_rec_infer.onnx \
      https://huggingface.co/cycloneboy/arabic_PP-OCRv4_rec_infer/resolve/main/model.onnx \
      || echo "OCR model fetch failed; Gemini path still works"; \
    python -c "import cairosvg,glob,os; [cairosvg.svg2png(url=f, write_to='assets/'+os.path.splitext(os.path.basename(f))[0]+'.png', output_width=800) for f in glob.glob('assets-svg/*.svg')]"

CMD ["./entrypoint.sh"]
