# The part that runs code agents wrote. It holds none of loop's own code. See server.py.
FROM python:3.13-slim-bookworm AS build
ARG TARGETARCH
# gVisor, https://gvisor.dev. For a new release, change all three.
ENV RELEASE=20261226.0 \
    SHA512_amd64=931dbcbdd7ec8f9d1da8560add77c9ad96aed98e089d8931d7d058e084aaf77cf2e492bdd156b5e809c9eae29fea231fca26947f013f38540f2023f619997e7b \
    SHA512_arm64=e865fe30caf5ac5cf4d3a132c0202146f571e8f0419551053fc92ab18f40b8d57495de6098c013e1909c54939863ab8fe1a9b2b1f6ca456529f99dceb91781e8
COPY fetch_gvisor.py /
RUN python /fetch_gvisor.py "$TARGETARCH" /gvisor
COPY requirements.txt /
RUN pip install --no-cache-dir --require-hashes --only-binary :all: --prefix /packages \
    -r /requirements.txt

FROM node:22-bookworm-slim AS node

# All that the code can see.
FROM python:3.13-slim-bookworm AS inside
RUN apt-get update && apt-get install -y --no-install-recommends file jq unzip zip \
    && rm -rf /var/lib/apt/lists/*
RUN mkdir /work /skills /run/packages
COPY --from=build /packages /usr/local
# For scripts in JavaScript.
COPY --from=node /usr/local/bin/node /opt/node
COPY --from=node /usr/local/lib/node_modules/npm /usr/local/lib/node_modules/npm
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx
COPY --chmod=755 node.sh /usr/local/bin/node
COPY inside.py /opt/inside.py

FROM python:3.13-slim-bookworm
COPY --from=build /gvisor /usr/local/bin
COPY --from=inside / /rootfs
COPY server.py /
# Not the user of the other parts.
RUN mkdir /run/sandbox /run/packages && chown 1001:1001 /run/sandbox \
    && chown 1002:1002 /run/packages
USER 1001:1001
CMD ["python", "-I", "/server.py"]
