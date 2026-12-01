# Hosted judge demonstration: deployment runbook

Specification 10. One Lightsail server, one public domain, one visitor at a time. Steps marked **[YOU]** need your AWS
account, your domain's DNS, or your approval; everything else is a command on the server. Nothing here was run against
real infrastructure yet (checkpoint 4 needs your explicit authorization).

Placeholders used below: `DOMAIN` (for example `warden-demo.example.com`), `STATIC_IP`, `YOUR_IP` (your laptop's
public IPv4, see https://checkip.amazonaws.com), `KEY` (the SSH private key file).

## 1. Decisions you make first [YOU]
| Decision | Recommendation |
|---|---|
| Domain or subdomain | a subdomain you control, e.g. `warden-demo.<your-domain>` |
| ACME contact email | optional; Let's Encrypt uses it only for expiry notices |
| Hosting period and teardown date | through the judging period; put the date in your calendar (section 12) |
| Where the access code goes | the submission's private testing instructions only |
| Repository access from the server | public repository (plain `git clone`), or a read-only deploy key |

## 2. Create the instance [YOU, AWS]
Lightsail console → **Create instance**:
- Region **Oregon (us-west-2)**, any availability zone.
- Platform **Linux/Unix** → **OS Only** → **Ubuntu 24.04 LTS**.
- SSH key: create one (download `KEY`) or upload your own public key.
- Networking type **Dual-stack** (default). The demo serves IPv4 only, so add no AAAA record.
- Plan **General purpose, $24 USD/month: 4 GB memory, 2 vCPUs, 80 GB SSD, 4 TB transfer**.
- Name `warden-hosted`. Leave automatic snapshots off (backups run on the server, section 9).

## 3. Static IP and firewall [YOU, AWS]
- **Networking → Create static IP**, attach it to `warden-hosted`. That address is `STATIC_IP`. It is free while
  attached and charged if left unattached, so release it at teardown.
- Instance → **Networking → IPv4 firewall**, exactly three rules:

  | Application | Protocol | Port | Source |
  |---|---|---|---|
  | SSH | TCP | 22 | **Restrict to IP address: `YOUR_IP`** |
  | HTTP | TCP | 80 | Any IPv4 address |
  | HTTPS | TCP | 443 | Any IPv4 address |

- **IPv6 firewall**: delete every rule.
- Lightsail browser SSH needs its own source range. Use your terminal instead (section 5).

## 4. DNS [YOU, DNS]
At your DNS provider: an **A record** `DOMAIN → STATIC_IP`, TTL 300. No AAAA record. Optional CAA record
`0 issue "letsencrypt.org"`. Check before section 7:
```sh
dig +short DOMAIN A          # must print STATIC_IP
```

## 5. Connect and bootstrap the server
```sh
chmod 600 KEY
ssh -i KEY ubuntu@STATIC_IP
# on the server:
git clone https://github.com/<you>/<repo>.git warden && cd warden    # [YOU] your repository URL (or a deploy key)
git checkout --detach RELEASE_TAG                                       # [YOU] the tag you pushed, e.g. v1.0.0
git status --porcelain                                                  # must print nothing
sudo sh deploy/hosted/bootstrap.sh YOUR_IP                              # updates, Docker, swap, ufw, SSH keys only
exit                                                                    # log in again for the docker group
ssh -i KEY ubuntu@STATIC_IP
cd warden
```

## 6. Environment and first start
```sh
deploy/hosted/hosted.sh secrets DOMAIN you@example.com   # fresh secrets in deploy/hosted/hosted.env (mode 600); email optional
deploy/hosted/hosted.sh up                               # first build about 8 to 12 minutes on 2 vCPUs; then migrate, seed, start
deploy/hosted/hosted.sh set-code                         # [YOU] choose the access code (12+ characters); typed without echo
```
`up` starts nginx with a temporary self-signed certificate, so the HTTPS site is not trusted until section 7.

## 7. Certificate (Let's Encrypt)
```sh
deploy/hosted/hosted.sh cert-init --dry-run    # proves DNS, port 80 and the challenge path against staging; saves nothing
deploy/hosted/hosted.sh cert-init              # issues the real certificate and reloads nginx
sudo deploy/hosted/hosted.sh install-timers    # renewal twice daily, database backup daily (systemd timers)
```
If `cert-init` fails, the placeholder certificate is restored and nothing else changes. Check `dig`, the firewall
(port 80), and retry. Let's Encrypt allows 5 failed validations per hour per domain.

## 8. Post-deployment verification [YOU: run when no judge is using it]
**Containment rule:** if any check marked **critical** fails, run `deploy/hosted/hosted.sh close-public` on the server
at once. That stops nginx, so nothing answers on 80, 443 or the owner port. Fix the problem, then run `open-public` and
repeat the checks. Don't hand out the access code until every check passes.

On your laptop, in your local checkout of the same tag:
```sh
dig +short DOMAIN A                                                    # critical: prints STATIC_IP only
python3 deploy/hosted/verify_ingress.py --domain DOMAIN \
  --expect-closed STATIC_IP:8443 --expect-closed STATIC_IP:5432 --expect-closed STATIC_IP:8000 \
  --expect-closed STATIC_IP:9000 --expect-closed STATIC_IP:8081       # critical: trusted TLS (system trust store),
                                                                       # host/SNI, allowlist, smuggling, headers, ports
umask 077; printf '%s\n' 'THE-ACCESS-CODE' > /tmp/code
python3 deploy/hosted/verify_ingress.py --domain DOMAIN --access-code-file /tmp/code
#   critical: concurrent acquisition, cookie flags, CSRF and Origin, all 12 steps with the real consent, a real client
#   disconnect mid-step (executed once), cleanup and customer suspension, refusal of the previous session's IDs, a fresh
#   second session, the access-code rate limit. About 1 to 2 minutes; creates about four sessions (hourly limit 12).
(cd demo/browser && npm ci && HOSTED_DOMAIN=DOMAIN ACCESS_CODE_FILE=/tmp/code node playground.mjs)   # real Chrome, trusted TLS
rm /tmp/code
nc -vz -w 5 STATIC_IP 22      # open only from YOUR_IP; from any other network it must time out (try a phone hotspot)
```
On the server (`ssh -i KEY ubuntu@STATIC_IP`, `cd warden`):
```sh
deploy/hosted/hosted.sh secret-scan                    # critical: prints "secret scan: clean"
sudo ss -ltnp | grep -E ':(80|443|8443|22)\b'          # 0.0.0.0:80, 0.0.0.0:443, 127.0.0.1:8443 and sshd only
docker stats --no-stream                               # resource use on the VM (about 250 MiB in total when idle)
free -m && df -h /                                     # memory and disk headroom
deploy/hosted/hosted.sh restart backend                # restart recovery: ready again within about 20 s
deploy/hosted/hosted.sh status                         # the restarted session shows "interrupted"; the slot is free
deploy/hosted/hosted.sh cert-renew --dry-run          # renewal works end to end (against staging, nothing saved)
systemctl list-timers 'warden-hosted-*'                # renewal twice daily and backup daily are scheduled
deploy/hosted/hosted.sh backup && ls -l deploy/hosted/backups/warden-hosted/   # a backup now, two dumps, mode 600
```
Owner access (section 9): through the tunnel, sign in at `https://127.0.0.1:8443/` and open a request in the
inspector. Then try `https://DOMAIN/api/v1/auth/login` in a browser: it must be a 404.

Optional: https://www.ssllabs.com/ssltest/ for `DOMAIN` (expect A or better).

**Public playground URL:** `https://DOMAIN/playground` (and `https://DOMAIN/` redirects there).

## 9. Owner access (private)
The dashboard and every management API are served only on the server's loopback port 8443. Reach it through SSH:
```sh
ssh -i KEY -N -L 8443:127.0.0.1:8443 ubuntu@STATIC_IP     # keep it open
# browser: https://127.0.0.1:8443/   (self-signed certificate for 127.0.0.1: accept it once)
# sign-in details (on the server): grep -E '^(ADMIN_USERNAME|ADMIN_PASSWORD)=' deploy/hosted/hosted.env
```
Port 8443 is bound to 127.0.0.1 on the server and is not open in the Lightsail firewall. No Host header, SNI or
forwarding header on ports 80 and 443 can reach it.

## 10. Operations (on the server, in `~/warden`)
| Task | Command |
|---|---|
| Health and recent sessions | `deploy/hosted/hosted.sh status` |
| End the live session (cleanup included) | `deploy/hosted/hosted.sh force-end` |
| Rotate the access code | `deploy/hosted/hosted.sh set-code` |
| Logs | `deploy/hosted/hosted.sh logs` or `... logs web` (rotated 10 MB × 5 per container) |
| Restart | `deploy/hosted/hosted.sh restart` or `... restart backend` (ends a live session) |
| Take the site offline at once | `deploy/hosted/hosted.sh close-public` (and `open-public` to restore) |
| Backup now | `deploy/hosted/hosted.sh backup` (both databases; newest 7 kept in `deploy/hosted/backups/warden-hosted/`) |
| Restore | `deploy/hosted/hosted.sh restore deploy/hosted/backups/warden-hosted/<time>` (asks for the project name) |
| Update to a release | `deploy/hosted/hosted.sh update v1.0.1` (backup, checkout, build, migrate, restart; refuses local changes) |
| Roll back the last update | `deploy/hosted/hosted.sh rollback` (asks; optionally restores the pre-update backup) |
| Renew the certificate now | `deploy/hosted/hosted.sh cert-renew` (the timer does this) |
| Copy a backup off the server | `scp -i KEY -r ubuntu@STATIC_IP:warden/deploy/hosted/backups/warden-hosted/<time> .` |

A backend restart ends the live session (its credentials are in memory only). The visitor sees "session ended" and
can start again.

## 11. Costs (us-west-2, Linux, checked December 2026 on https://aws.amazon.com/lightsail/pricing/)
| Item | Cost |
|---|---|
| Instance, 4 GB / 2 vCPU / 80 GB / 4 TB transfer, public IPv4 included | $24 per month (billed hourly, about $0.033 per hour) |
| Static IP | free while attached |
| Data transfer | included up to 4 TB per month (the demo uses far less) |
| Let's Encrypt, Docker, Ubuntu | free |
| Optional Lightsail snapshot (about 10 GB) | about $0.50 per month (snapshot storage is per GB-month) |
| Domain | your existing registrar cost |

Two weeks of judging cost about $11 to $12, a full month $24.

## 12. Teardown [YOU, AWS and DNS]
```sh
# optional, on the server: keep a final copy of the records
deploy/hosted/hosted.sh backup && scp -i KEY -r ubuntu@STATIC_IP:warden/deploy/hosted/backups .
deploy/hosted/hosted.sh teardown            # asks for the project name; removes containers and volumes
```
Then in the Lightsail console: delete the instance `warden-hosted`, **release the static IP** (or it is charged), and
delete any snapshots. Remove the SSH key pair if you created one for this. At your DNS provider, delete the A record.
Remove the access code from the testing instructions.

## 13. Local rehearsal (no AWS, no DNS)
The same compose files and script, as the isolated project `warden-hosted-rehearsal`, on loopback ports only, with
the test domain `warden.test` and a local CA instead of Let's Encrypt:
```sh
export WARDEN_HOSTED_REHEARSAL=1
deploy/hosted/hosted.sh secrets warden.test && deploy/hosted/hosted.sh up
docker compose -p warden-hosted-rehearsal --env-file deploy/hosted/rehearsal.env -f docker-compose.yml -f docker-compose.hosted.yml \
  run --rm --no-deps --entrypoint cat certbot /etc/letsencrypt/rehearsal-ca.pem > deploy/hosted/rehearsal-ca.pem
deploy/hosted/hosted.sh set-code
python3 deploy/hosted/verify_ingress.py --domain warden.test --connect 127.0.0.1:18443 --http-connect 127.0.0.1:18080 \
  --ca deploy/hosted/rehearsal-ca.pem --hsts 300 [--access-code-file F]
cd demo/browser && HOSTED_DOMAIN=warden.test RESOLVE=127.0.0.1:18443 ACCESS_CODE_FILE=F node playground.mjs
```
The owner listener is at `https://127.0.0.1:18444/`. Not covered by the rehearsal: Let's Encrypt issuance and renewal
for a real domain, public DNS, the Lightsail firewall, and HSTS on a real browser profile.
