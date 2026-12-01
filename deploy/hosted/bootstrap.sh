#!/bin/sh
# One-time preparation of a fresh Ubuntu 24.04 LTS server for the hosted demonstration (Specification 10).
# Run as root (sudo) on the server:   sudo sh deploy/hosted/bootstrap.sh <owner-public-ip> [deploy-user]
# - security updates now and automatically (unattended-upgrades)
# - Docker Engine and the Compose plugin from Docker's official apt repository
# - a 2 GiB swap file (headroom for image builds; runtime use is about 250 MiB)
# - the host firewall (ufw): SSH from the owner's IP only, HTTP and HTTPS from anywhere
# - the deploy user (default: ubuntu) in the docker group
# Idempotent. Changes only this server. Docker-published ports bypass ufw, which is why the compose file binds the
# owner port to 127.0.0.1 and the Lightsail firewall (outside the server) allows only 22, 80 and 443.
set -eu
[ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
OWNER_IP="${1:-}"; DEPLOY_USER="${2:-ubuntu}"
echo "$OWNER_IP" | grep -Eq '^([0-9]{1,3}\.){3}[0-9]{1,3}$' || { echo "usage: $0 <owner-public-ipv4> [deploy-user]"; exit 2; }
. /etc/os-release
[ "$ID" = ubuntu ] && [ "$VERSION_ID" = "24.04" ] || { echo "refusing: expected Ubuntu 24.04, found $PRETTY_NAME"; exit 1; }
id "$DEPLOY_USER" >/dev/null 2>&1 || { echo "no such user: $DEPLOY_USER"; exit 1; }

export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get -y -q upgrade
apt-get -y -q install ca-certificates curl git ufw unattended-upgrades python3
dpkg-reconfigure -f noninteractive unattended-upgrades

# Docker Engine (official repository, signed)
install -m 0755 -d /etc/apt/keyrings
if [ ! -s /etc/apt/keyrings/docker.asc ]; then
  curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
  chmod a+r /etc/apt/keyrings/docker.asc
fi
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu $VERSION_CODENAME stable" \
  > /etc/apt/sources.list.d/docker.list
apt-get update -q
apt-get -y -q install docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
systemctl enable --now docker
usermod -aG docker "$DEPLOY_USER"

# Swap for builds
if ! swapon --show | grep -q /swapfile; then
  fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile >/dev/null && swapon /swapfile
  grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi

# Host firewall (defense in depth behind the Lightsail firewall)
ufw default deny incoming
ufw default allow outgoing
ufw allow from "$OWNER_IP" to any port 22 proto tcp comment 'owner SSH'
ufw allow 80/tcp comment 'HTTP: ACME and redirect'
ufw allow 443/tcp comment 'HTTPS: public demonstration'
ufw --force enable

# SSH: keys only (Lightsail images already disable passwords; enforce it)
mkdir -p /etc/ssh/sshd_config.d
printf 'PasswordAuthentication no\nKbdInteractiveAuthentication no\nPermitRootLogin no\n' > /etc/ssh/sshd_config.d/60-warden.conf
systemctl reload ssh

docker --version; docker compose version
ufw status verbose | head -12
echo "bootstrap complete. Log out and back in (docker group), then follow RUNBOOK.md section 4."
