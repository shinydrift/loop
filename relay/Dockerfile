# Claude Code as Anthropic publishes it, and the script that asks it. It holds no sign-in.
FROM node:22-bookworm-slim AS claude
# To update it, change the version and run "docker compose --profile claude up --build".
ARG CLAUDE_CODE=2.1.358
RUN npm install --global "@anthropic-ai/claude-code@$CLAUDE_CODE" \
    && cp -L "$(command -v claude)" /claude && /claude --version

FROM python:3.13-slim-bookworm
COPY --from=claude /claude /usr/local/bin/claude
COPY claude_relay.py /claude_relay.py
# The volume with the sign-in takes its owner from this folder.
RUN install --directory --owner 1000 --group 1000 --mode 700 /sign-in
ENV PYTHONUNBUFFERED=1 HOME=/tmp CLAUDE_CONFIG_DIR=/sign-in
USER 1000
CMD ["python", "/claude_relay.py", "--host", "0.0.0.0"]
