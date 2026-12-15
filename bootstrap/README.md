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

The installer uses Docker's official stable APT repository and installs the Docker Engine,
CLI, Buildx, and Compose plugin. It also installs Git, Python 3, Python venv, curl, jq, unzip,
and CA certificates. It does not run application containers or deploy the stack.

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
