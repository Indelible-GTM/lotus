# The relay (relay/relay.py) with the room page and a call bot's page beside it. Build context: the repo root (relay/fly.toml).
FROM python:3.12-slim
RUN pip install --no-cache-dir aiohttp==3.14.5
WORKDIR /app
COPY relay/relay.py /app/relay.py
COPY room /app/room
COPY call_page.html /app/call_page.html
COPY call_look.py /app/call_look.py
ENV PYTHONUNBUFFERED=1 PORT=8080
EXPOSE 8080
CMD ["python", "relay.py"]
