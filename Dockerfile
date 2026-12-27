FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    nodejs \
    npm \
    docker.io \
    openssh-client \
    rsync \
    bash \
    coreutils \
    jq \
    curl \
    libc6 \
    libstdc++6 \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY package.json ./
RUN npm install --omit=dev

COPY server.js ./
COPY rescue-controller.js ./
COPY bin ./bin
COPY public ./public

RUN mkdir -p /app/data /app/btcz-bin /root/.bitcoinz /tmp/btcz-rpc /app/.bitcoinz \
  && touch /root/.bitcoinz/bitcoinz.conf /tmp/btcz-rpc/bitcoinz.conf /app/.bitcoinz/bitcoinz.conf \
  && chmod +x /app/bin/*.sh \
  && printf '%s\n' '#!/bin/sh' 'exec "${BTCZ_CLI_PATH:-/app/btcz-bin/bitcoinz-cli}" "$@"' > /usr/local/bin/bitcoinz-cli \
  && printf '%s\n' '#!/bin/sh' 'exec "${BTCZD_PATH:-/app/btcz-bin/bitcoinzd}" "$@"' > /usr/local/bin/bitcoinzd \
  && chmod +x /usr/local/bin/bitcoinz-cli /usr/local/bin/bitcoinzd

EXPOSE 3000 3099

ENTRYPOINT ["/app/bin/main-entrypoint.sh"]
CMD ["npm", "start"]
