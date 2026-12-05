# The channel service in a container, the way lectio-sync runs on this
# computer. Build from the repository root, because the image needs the
# package:
#
#   docker build -t foo-ai-channel -f services/channel/Dockerfile .
#
# The service listens on 0.0.0.0 inside the container: Docker forwards a
# published port to the container's other interface, so a process bound to
# container loopback never accepts the connection. FOO_AI_CONFIG_DIR=/data
# puts the queue and its transcript in the mounted configuration directory.
FROM python:3.12-alpine

WORKDIR /app
COPY foo_ai ./foo_ai

ENV FOO_AI_CONFIG_DIR=/data
ENV PYTHONUNBUFFERED=1

EXPOSE 8832

CMD ["python", "-m", "foo_ai.channel", "--host", "0.0.0.0", "--port", "8832"]
