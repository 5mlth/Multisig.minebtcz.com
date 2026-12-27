FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update && apt-get install -y --no-install-recommends \
    openssh-server \
    ca-certificates \
    bash \
    coreutils \
    jq \
    python3 \
    util-linux \
    procps \
    iproute2 \
    netcat-openbsd \
    tmux \
    screen \
    curl \
    libc6 \
    libstdc++6 \
  && rm -rf /var/lib/apt/lists/*

# bitcoinzd and bitcoinz-cli are provided by bind-mount from ./btcz-bin
# Expected at runtime, usually through docker -v ./btcz-bin:/btcz-bin:ro:
#   /btcz-bin/bitcoinzd
#   /btcz-bin/bitcoinz-cli

RUN mkdir -p /run/sshd /rescue /template /root/.bitcoinz /root/.bitcoinz-template /root/.zcash-params /tmp/btcz-rpc /btcz-bin \
  && touch /root/.bitcoinz/bitcoinz.conf /root/.bitcoinz-template/bitcoinz.conf /tmp/btcz-rpc/bitcoinz.conf
COPY bin/ /rescue/bin/
RUN test -s /rescue/bin/shamir-recovery.py \
  && test -s /rescue/bin/shamir-flow.sh \
  && test -s /rescue/bin/keyholder-review.sh \
  && python3 -m py_compile /rescue/bin/shamir-recovery.py \
  && chmod 750 /rescue/bin && chmod 750 /rescue/bin/*.sh /rescue/bin/*.py

EXPOSE 22
CMD ["/rescue/bin/entrypoint.sh"]
