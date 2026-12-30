#!/usr/bin/env python3
"""Exercise the real first-deploy installer on an isolated GitHub Actions runner."""
from __future__ import annotations
import json, os, re, shutil, socket, sqlite3, subprocess, sys, tempfile, time
from pathlib import Path

SOURCE_ROOT = Path(__file__).resolve().parents[1]
STARTUP_TIMEOUT = 210

def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])

def run(command: list[str], *, cwd: Path | None = None, input_text: str | None = None,
        timeout: int = 90, check: bool = True) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(command, cwd=cwd, input=input_text, text=True,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout, check=False)
    if check and result.returncode != 0:
        raise RuntimeError(f"Command failed ({result.returncode}): {' '.join(command[:4])}\n{result.stdout[-8000:]}")
    return result

def safe_panel_diagnostics(container_name: str) -> str:
    state = run([
        "docker", "inspect", "--format",
        "{{.State.Status}} exit={{.State.ExitCode}} error={{.State.Error}}",
        container_name,
    ], check=False, timeout=20)
    logs = run(["docker", "logs", "--tail", "60", container_name], check=False, timeout=20)
    safe_lines = []
    for line in logs.stdout.splitlines():
        if re.search(r"(?i)(password|token|secret|credential|uuid|web.?base.?path|private.?key|sub.?id)", line):
            safe_lines.append("[redacted sensitive log line]")
        else:
            safe_lines.append(line[:400])
    return "Container state: " + (state.stdout or state.stderr) + "\nSanitized logs:\n" + "\n".join(safe_lines[-40:])

def read_sub_port(database: Path) -> str | None:
    if not database.is_file():
        return None
    try:
        with sqlite3.connect(f"file:{database}?mode=ro", uri=True, timeout=5) as db:
            row = db.execute("SELECT value FROM settings WHERE key='subPort' ORDER BY id").fetchone()
            return str(row[0]) if row else None
    except sqlite3.Error:
        return None

def wait_tcp(port: int, deadline: float) -> bool:
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=2):
                return True
        except OSError:
            time.sleep(2)
    return False

def prepare_isolated_checkout(destination: Path, panel_port: int, sub_port: int) -> None:
    def ignore(_directory: str, names: list[str]) -> set[str]:
        excluded = {".git", ".env", ".generated", "runtime", "__pycache__"}
        return {name for name in names if name in excluded or name.endswith(".pyc")}
    shutil.copytree(SOURCE_ROOT, destination, ignore=ignore)
    installer_path = destination / "scripts" / "installer.py"
    source = installer_path.read_text(encoding="utf-8")
    source, panel_count = re.subn(r"(?m)^PANEL_DEFAULT_PORT = \d+$", f"PANEL_DEFAULT_PORT = {panel_port}", source)
    source, sub_count = re.subn(r"(?m)^SUBSCRIPTION_DEFAULT_PORT = \d+$", f"SUBSCRIPTION_DEFAULT_PORT = {sub_port}", source)
    if panel_count != 1 or sub_count != 1:
        raise RuntimeError("Could not parameterize isolated panel ports in copied installer")
    installer_path.write_text(source, encoding="utf-8")
    example = destination / ".env.example"
    env_text = example.read_text(encoding="utf-8")
    env_text = re.sub(r"(?m)^XUI_PORT=.*$", f"XUI_PORT={panel_port}", env_text)
    env_text = re.sub(r"(?m)^XUI_SUB_PORT=.*$", f"XUI_SUB_PORT={sub_port}", env_text)
    example.write_text(env_text, encoding="utf-8")

def main() -> int:
    if os.geteuid() != 0:
        raise RuntimeError("Run this integration test with sudo on the ephemeral CI runner")
    panel_port, sub_port = free_port(), free_port()
    while sub_port == panel_port:
        sub_port = free_port()
    with tempfile.TemporaryDirectory(prefix="iran-stack-installer-e2e-") as temporary:
        checkout = Path(temporary) / "checkout"
        prepare_isolated_checkout(checkout, panel_port, sub_port)
        compose, private_env = checkout / ".generated" / "compose.yaml", checkout / ".env"
        try:
            install = run([sys.executable, str(checkout / "scripts" / "installer.py"), "--modules", "panel"],
                cwd=checkout, input_text="DEPLOY panel\n", timeout=600, check=False)
            if install.returncode != 0:
                details = safe_panel_diagnostics("x-ui-panel")
                raise RuntimeError(
                    f"installer.py exited with {install.returncode}:\n"
                    f"{install.stdout[-10000:]}\n{details}"
                )
            if not private_env.is_file():
                raise RuntimeError("Installer did not create the private .env file")
            if private_env.stat().st_mode & 0o777 != 0o600:
                raise RuntimeError("Installer did not restrict .env permissions to 0600")
            env_content = private_env.read_text(encoding="utf-8")
            match = re.search(r"(?m)^XUI_INIT_WEB_BASE_PATH=([A-Za-z0-9_-]+)$", env_content)
            if not match or len(match.group(1)) < 32:
                raise RuntimeError("Installer did not generate a valid private panel route")
            base_path = match.group(1)
            database = checkout / "runtime" / "3xui" / "x-ui.db"
            if read_sub_port(database) != str(sub_port):
                raise RuntimeError("Installer did not persist subPort before panel startup")
            inspected = json.loads(run(["docker", "inspect", "x-ui-panel"], timeout=30).stdout)[0]
            if not (inspected.get("State") or {}).get("Running"):
                raise RuntimeError(
                    "Installer returned successfully but x-ui-panel is not running\n"
                    + safe_panel_diagnostics("x-ui-panel")
                )
            sys.path.insert(0, str(checkout / "scripts"))
            import operations
            operations.RUNTIME_DIR = checkout / "runtime"
            operations.validate_container_scope("x-ui", inspected, require_host_network=True)
            labels = (inspected.get("Config") or {}).get("Labels") or {}
            working_dir = Path(labels.get("com.docker.compose.project.working_dir", "")).resolve()
            if working_dir != checkout.resolve():
                raise RuntimeError("Container Compose working directory does not match isolated checkout")
            deadline = time.monotonic() + STARTUP_TIMEOUT
            if not wait_tcp(panel_port, deadline):
                raise RuntimeError("Panel management listener did not become ready")
            if not wait_tcp(sub_port, deadline):
                raise RuntimeError("Subscription listener did not become ready")
            status, detail = operations.panel_application_health(panel_port, sub_port, database, base_path)
            if status != "HEALTHY":
                raise RuntimeError(f"Application health check returned {status}: {detail}")
            if read_sub_port(database) != str(sub_port):
                raise RuntimeError("3x-ui changed subPort after startup")
            print("PASS: actual installer CLI completed the confirmed panel deployment.")
            print("PASS: private .env was generated with mode 0600; its value was not logged.")
            print("PASS: fresh SQLite database contained subPort before panel startup.")
            print("PASS: Compose ownership, host networking, and required runtime mounts match.")
            print("PASS: management/subscription listeners and private HTTP route are healthy.")
            return 0
        finally:
            if compose.is_file() and private_env.is_file():
                run(["docker", "compose", "--project-directory", str(checkout), "--env-file", str(private_env),
                    "-f", str(compose), "--profile", "panel", "down", "--remove-orphans"],
                    cwd=checkout, timeout=90, check=False)
            run(["docker", "rm", "--force", "x-ui-panel"], timeout=30, check=False)

if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        raise SystemExit(1)
