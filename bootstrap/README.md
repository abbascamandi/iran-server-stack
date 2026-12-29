# Bootstrap prerequisites

`install-prerequisites.sh` prepares a **fresh Ubuntu 22.04 or 24.04** host for the server stack.

## Read-only check

```bash
sudo bash bootstrap/install-prerequisites.sh --check
```

This reports whether the expected base tools and Docker components are available. It does not
install packages, start services, or change host configuration.

## Install on a fresh host

```bash
sudo bash bootstrap/install-prerequisites.sh --install
```

The installer first tries Docker's official stable APT repository. If downloading its GPG key fails,
it falls back to Ubuntu-signed packages: docker.io, docker-compose-v2, and docker-buildx.
It verifies that Compose is at least 2.24 and that Buildx is available. It also installs Git,
Python 3, Python venv, curl, jq, unzip, and CA certificates. It does not run application
containers or deploy the stack.

When the Ubuntu-package fallback is selected, bootstrap also configures
`https://docker.1ms.run` as the first Docker Hub registry mirror. This endpoint was verified
with a successful Docker Hub image pull during clean-host testing. It is a third-party service,
so its availability and trust are external dependencies. The setting is merged into
`/etc/docker/daemon.json` without discarding other daemon settings or existing mirror entries.

The mirror applies to Docker Hub (`docker.io`) only; it does not proxy GHCR. Project images are
pulled from GHCR and remain digest-pinned. The mirror is not configured when Docker's official
APT repository path succeeds.

## Safety boundaries

- `--install` requires root and refuses to run if Docker is already installed.
- It does not uninstall conflicting packages. If it detects any, it stops and reports them.
- It does not configure UFW, SSH, swap, DNS, users, or Docker group membership.
- It does not pull or run `hello-world` or any application image.
- It records installed tool versions in `/var/lib/iran-server-stack/bootstrap-report.txt`.
- Do not use `--install` on the existing production server. Use it only on a fresh host.

Docker's networking rules can interact with UFW. Review the firewall design before deploying
containers with published ports.

Official installation reference: <https://docs.docker.com/engine/install/ubuntu/>

## First-deploy installer

After cloning the repository, use `scripts/installer.py` to select and deploy modules:

```bash
sudo python3 scripts/installer.py --check
sudo python3 scripts/installer.py --modules h2 panel
```

For a fresh Ubuntu 24.04 amd64 host without Docker, `--with-prerequisites` can run this bootstrap script first:

```bash
sudo python3 scripts/installer.py --with-prerequisites --all
```

The full first-deploy flow currently supports Ubuntu 24.04 amd64 and Python 3.11+. This lower-level prerequisites script still supports Ubuntu 22.04 and 24.04, but on Ubuntu 22.04 a compatible Python 3.11+ must be provided separately. The installer refuses to replace an existing Docker installation or take over containers belonging to another Compose project/checkout.
