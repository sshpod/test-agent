"""Exercise sshpod-agent with real OpenSSH clients and rootless Podman."""

import argparse
from contextlib import contextmanager, suppress
import errno
import fcntl
import json
import os
from pathlib import Path
import pty
import select
import shlex
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import termios
import time
import uuid


ROOT = Path(__file__).resolve().parents[1]
IMAGES = ("debian", "alpine", "busybox", "ubi-micro")
DOTFILES_IMAGES = frozenset({"debian", "alpine"})
DEFAULT_DOTFILES_REPO = "https://github.com/sshpod/dotfiles.git"
WORKSPACE_FOLDER = "/workspaces/test-agent"
CHECK_ERRORS = (OSError, RuntimeError, ValueError, TypeError, KeyError, subprocess.TimeoutExpired)


@contextmanager
def process(args, env, **options):
    with subprocess.Popen(args, cwd=ROOT, env=env, start_new_session=True, **options) as child:
        try:
            yield child
        except BaseException:
            # Stop OpenSSH's ProxyCommand and other subprocesses before deleting the workspace.
            with suppress(ProcessLookupError):
                os.killpg(child.pid, signal.SIGKILL)
            raise


def run(*args, env, input_text=None, timeout=90):
    stdin = subprocess.PIPE if input_text is not None else subprocess.DEVNULL
    with process(
        args, env, stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        encoding="utf-8", errors="replace",
    ) as child:
        stdout, stderr = child.communicate(input_text, timeout=timeout)
    if child.returncode != 0:
        raise RuntimeError(
            f"{shlex.join(args)} exited {child.returncode}\n"
            f"stdout: {stdout.rstrip()}\nstderr: {stderr.rstrip()}"
        )
    return stdout


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


@contextmanager
def step(image, description):
    try:
        yield
    except CHECK_ERRORS as error:
        raise RuntimeError(f"{description}\n{error}") from error
    print(f"[{image}] OK   {description}", flush=True)


def check_pty(ssh, host, env):
    master, slave = pty.openpty()
    try:
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 80, 0, 0))
        with process(
            [*ssh, "-a", "-tt", host], dict(env, TERM="xterm"),
            stdin=slave, stdout=slave, stderr=slave,
        ) as child:
            os.close(slave)
            slave = None
            # The complete marker only appears in shell output, never in echoed input.
            os.write(master, b"if test -t 0 && test -t 1; then "
                     b"printf 'sshpod-pty-%s\\n' ready; exit 19; else exit 1; fi\n")
            deadline = time.monotonic() + 30
            output = bytearray()
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not select.select([master], [], [], remaining)[0]:
                    raise TimeoutError(f"PTY shell timed out. Output: {output!r}")
                try:
                    chunk = os.read(master, 4096)
                except OSError as error:
                    if error.errno != errno.EIO:
                        raise
                    break  # Linux PTY masters report EIO when the slave closes.
                if not chunk:
                    break
                output.extend(chunk)
            status = child.wait(timeout=max(0, deadline - time.monotonic()))
            require(status == 19 and b"sshpod-pty-ready" in output,
                    f"Expected the PTY marker and exit 19, got exit {status}. Output: {output!r}")
    finally:
        if slave is not None:
            os.close(slave)
        os.close(master)


def check_schema(sample):
    version = sample["schema_version"]
    require(type(version) is int and version == 1, f"Expected schema_version 1, got {sample!r}")


def exercise(image, workspace, root, env, sshpod, dotfiles_repo):
    key = root / "id_ed25519"
    config = root / "ssh_config"
    host = f"{workspace}.local.sshpod"
    options = [
        "-F", str(config), "-i", str(key),
        "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes", "-o", "ConnectTimeout=15",
        "-o", f"UserKnownHostsFile={root / 'known_hosts'}",
        "-o", "GlobalKnownHostsFile=/dev/null",
    ]
    ssh = ["ssh", *options, "-o", "StrictHostKeyChecking=yes"]

    with step(image, "Start stock image"):
        sshpod("up", "--config", f".devcontainer/{image}/devcontainer.json", timeout=600)

    if dotfiles_repo is not None:
        with step(image, "Verify sshpod/dotfiles installation"):
            remote_url = sshpod(
                "exec", "--", "sh", "-c",
                'set -eu; '
                'test -f "$HOME/.profile" && test ! -L "$HOME/.profile"; '
                'test -f "$HOME/.gitconfig" && test ! -L "$HOME/.gitconfig"; '
                'test -f "$HOME/.gitignore_global" && test ! -L "$HOME/.gitignore_global"; '
                'test -d "$HOME/.ssh" && test ! -L "$HOME/.ssh"; '
                'test -d "$HOME/.ssh/sockets" && test ! -L "$HOME/.ssh/sockets"; '
                'test -f "$HOME/.ssh/config" && test ! -L "$HOME/.ssh/config"; '
                'test "$(stat -c %a "$HOME/.ssh")" = 700; '
                'test "$(stat -c %a "$HOME/.ssh/sockets")" = 700; '
                'test "$(stat -c %a "$HOME/.ssh/config")" = 600; '
                'git -C "$HOME/.local/share/sshpod/dotfiles" remote get-url origin',
            ).strip()
            require(remote_url == dotfiles_repo,
                    f"Expected dotfiles origin {dotfiles_repo!r}, got {remote_url!r}")

    with step(image, "Confirm sshd is absent"):
        sshpod(
            "exec", "--", "sh", "-c",
            'if command -v sshd || test -e /usr/sbin/sshd || test -e /sbin/sshd; then '
            'echo "sshd is installed" >&2; exit 1; fi',
        )

    with step(image, "Generate and check sshpod-agent SSH configuration"):
        run("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key), env=env)
        pub_key = key.with_suffix(".pub")
        sshpod(
            "ssh-config", "--sshpod-agent", "--authorize-key", str(pub_key),
            "--forward-agent", "--file", str(config), "--check", timeout=180,
        )
        require("--sshpod-agent" in config.read_text(encoding="utf-8"),
                "Generated SSH configuration is missing --sshpod-agent")

    with step(image, "Repeat key authorization idempotently"):
        before = sshpod("exec", "--", "sh", "-c", 'cat -- "$HOME/.ssh/authorized_keys"')
        sshpod(
            "ssh-config", "--sshpod-agent", "--authorize-key", str(pub_key),
            "--forward-agent", "--file", str(config), "--check", timeout=180,
        )
        after = sshpod("exec", "--", "sh", "-c", 'cat -- "$HOME/.ssh/authorized_keys"')
        expected_key = pub_key.read_text(encoding="utf-8").strip()
        require(after == before,
                f"Repeated --authorize-key modified authorized_keys.\nBefore: {before!r}\nAfter: {after!r}")
        require(after.splitlines() == [expected_key],
                f"Expected exactly one copy of the test key, got {after!r}")
        if dotfiles_repo is not None:
            sshpod(
                "exec", "--", "sh", "-c",
                'test -f "$HOME/.ssh/config" && test "$(stat -c %a "$HOME/.ssh/config")" = 600 '
                '&& test "$(stat -c %a "$HOME/.ssh/authorized_keys")" = 600',
            )

    with step(image, "OpenSSH exec checks working directory and workspace environment"):
        output = run(
            "ssh", *options, "-o", "StrictHostKeyChecking=accept-new", "-a", host,
            "printf '%s\\n' \"$PWD\" \"$SSHPOD\" \"$SSHPOD_WORKSPACE_ID\" \"$SSHPOD_WORKSPACE_FOLDER\"",
            env=env,
        )
        expected = [WORKSPACE_FOLDER, "true", workspace, WORKSPACE_FOLDER]
        require(output.splitlines() == expected, f"Expected {expected!r}, got {output!r}")

    with step(image, "Interactive SSH PTY and exit status 19"):
        check_pty(ssh, host, env)

    with step(image, "SFTP batch put, get, and rm"):
        upload, download = root / "upload.bin", root / "download.bin"
        remote = f"/tmp/{workspace}-sftp.bin"
        payload = b"sshpod-agent SFTP round trip\n\x00\xff\r\n"
        upload.write_bytes(payload)
        run(
            "sftp", *options, "-o", "StrictHostKeyChecking=yes", "-o", "ForwardAgent=no",
            "-b", "-", host, env=env,
            input_text=f"put {upload} {remote}\nget {remote} {download}\nrm {remote}\n",
        )
        require(download.read_bytes() == payload, "SFTP download differs from the uploaded bytes")

    with step(image, "OpenSSH agent forwarding with a disposable ssh-agent"):
        run(
            "ssh-agent", "-a", str(root / "agent.sock"), "sh", "-c",
            'ssh-add "$1" && shift && exec "$@"', "sh", str(key),
            *ssh, "-A", host, 'test -n "${SSH_AUTH_SOCK:-}" && test -S "$SSH_AUTH_SOCK"',
            env=env,
        )

    with step(image, "Workspace health in text and JSON"):
        health_text = sshpod("status", "--health")
        require("Workspace health: sampled" in health_text, f"Health sample missing\n{health_text}")
        health = json.loads(sshpod("status", "--health", "--output", "json"))["workspace_health"]
        check_schema(health)
        require(health["workspace"]["workspace_folder"] == WORKSPACE_FOLDER,
                f"Unexpected workspace folder in health sample: {health!r}")

    with step(image, "Single JSON monitor sample"):
        sample = json.loads(sshpod("monitor", "--once", "--output", "json"))
        check_schema(sample)
        require(sample["source"] == "sshpod:health"
                and isinstance(sample["pressure_percent"], dict)
                and isinstance(sample["alerts"], list),
                f"Unexpected monitor source or pressure/alerts structure: {sample!r}")


def cleanup(image, workspace, env, sshpod):
    try:
        sshpod("delete")
    except CHECK_ERRORS as error:
        print(f"[{image}] sshpod delete failed\n{error}", file=sys.stderr, flush=True)

    # An interrupted `up` can leave a container without a workspace binding.
    lookup = (
        "podman", "ps", "--all", "--no-trunc", "--format", "{{.ID}}",
        "--filter", "label=sshpod.managed=true",
        "--filter", f"label=sshpod.workspace={workspace}",
        "--filter", "label=sshpod.provider=local",
    )
    containers = run(*lookup, env=env).split()
    if containers:
        print(f"[{image}] Removing leftover container(s) via Podman", flush=True)
        run("podman", "rm", "-f", *containers, env=env)
        remaining = run(*lookup, env=env).split()
        require(not remaining, f"Workspace {workspace} still has containers: {remaining!r}")


def test_image(image, binary, release_dir, dotfiles_repo):
    workspace = f"agent-{image}-{uuid.uuid4().hex[:12]}"
    print(f"[{image}] RUN  {workspace}", flush=True)
    image_dotfiles = dotfiles_repo if image in DOTFILES_IMAGES else None
    # Keep the SSH agent's Unix socket path short, including on hosts with a long TMPDIR.
    with tempfile.TemporaryDirectory(prefix="sshpod-agent-", dir="/tmp") as directory:
        root = Path(directory)
        env = dict(os.environ, XDG_CONFIG_HOME=str(root / "config"), XDG_CACHE_HOME=str(root / "cache"))
        env.pop("SSH_AUTH_SOCK", None)
        env.pop("SSH_AGENT_PID", None)

        def sshpod(action, *args, **options):
            return run(binary, action, workspace, "--provider", "local", *args, env=env, **options)

        attempted_up = False
        passed = True
        try:
            with step(image, "Prepare isolated state and rootless local provider"):
                Path(env["XDG_CONFIG_HOME"]).mkdir()
                Path(env["XDG_CACHE_HOME"]).mkdir()
                config_sections = []
                if release_dir is not None:
                    config_sections.append(
                        f"sshpodAgent:\n  releaseDir: {json.dumps(str(release_dir), ensure_ascii=False)}\n"
                    )
                if image_dotfiles is not None:
                    config_sections.append(
                        f"dotfiles:\n  repository: {json.dumps(image_dotfiles, ensure_ascii=False)}\n"
                    )
                if config_sections:
                    config = root / "config" / "sshpod" / "config.yaml"
                    config.parent.mkdir(mode=0o700)
                    config.write_text("".join(config_sections), encoding="utf-8")
                rootless = run("podman", "info", "--format", "{{.Host.Security.Rootless}}", env=env)
                require(rootless.strip() == "true", "The live matrix requires rootless Podman")
                run(binary, "provider", "add", "local", "--type", "local", env=env)
            attempted_up = True
            exercise(image, workspace, root, env, sshpod, image_dotfiles)
        except CHECK_ERRORS as error:
            print(f"[{image}] FAIL {error}", file=sys.stderr, flush=True)
            passed = False
        finally:
            if attempted_up:
                try:
                    with step(image, "Delete the workspace and verify container cleanup"):
                        cleanup(image, workspace, env, sshpod)
                except CHECK_ERRORS as error:
                    print(f"[{image}] FAIL {error}", file=sys.stderr, flush=True)
                    passed = False
    if passed:
        print(f"[{image}] PASS", flush=True)
    return passed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", nargs="?", choices=IMAGES, help="image to test (default: all four)")
    parser.add_argument("--keep-going", action="store_true", help="continue the matrix after a failure")
    args = parser.parse_args()

    binary = os.environ.get("SSHPOD_BIN", "sshpod")
    executable = shutil.which(binary)
    if executable is None:
        parser.error(f"sshpod executable {binary!r} not found. Set SSHPOD_BIN to a runnable build.")
    for tool in ("podman", "ssh", "sftp", "ssh-keygen", "ssh-agent", "ssh-add"):
        if shutil.which(tool) is None:
            parser.error(f"required command not found: {tool}")

    release = os.environ.get("SSHPOD_AGENT_RELEASE_DIR")
    release_dir = Path(release).expanduser().resolve() if release else None
    if release is not None and (release_dir is None or not release_dir.is_dir()):
        parser.error("SSHPOD_AGENT_RELEASE_DIR must point to an existing release directory")

    dotfiles_repo = os.environ.get("SSHPOD_DOTFILES_REPO", DEFAULT_DOTFILES_REPO)
    images = (args.image,) if args.image else IMAGES
    results = []
    for image in images:
        try:
            passed = test_image(image, os.path.abspath(executable), release_dir, dotfiles_repo)
        except OSError as error:
            print(f"[{image}] FAIL temporary test state\n{error}", file=sys.stderr, flush=True)
            passed = False
        results.append((image, passed))
        if not passed and not args.keep_going:
            break
    print("\n" + ", ".join(f"{image} {'PASS' if passed else 'FAIL'}" for image, passed in results))
    return 0 if all(passed for _, passed in results) else 1


def terminate(signum, _frame):
    raise SystemExit(128 + signum)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, terminate)
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
