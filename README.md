# sshpod-agent minimal-image tests

This repository tests the optional `sshpod-agent` SSH integration on four
minimal Linux images without `openssh-server`. `debian` and `alpine` install
only `git` and `ca-certificates` via `postCreateCommand` so the harness also
exercises sshpod's built-in `dotfiles:` installer with
[`sshpod/dotfiles`](https://github.com/sshpod/dotfiles); `busybox` and
`ubi-micro` use the stock images with no packages added. Each mounts this
checkout at `/workspaces/test-agent` with shared SELinux relabeling (`z`) for
hosts such as Fedora. [Podman bind mount options](https://docs.podman.io/en/stable/markdown/podman-run.1.html#mount-type-type-type-specific-option)

| Dev Container config | Image | Coverage |
| --- | --- | --- |
| [`debian`](.devcontainer/debian/devcontainer.json) | `docker.io/library/debian:trixie-slim` | Slim glibc baseline + `sshpod/dotfiles` portable install |
| [`alpine`](.devcontainer/alpine/devcontainer.json) | `docker.io/library/alpine:latest` | musl/BusyBox + `sshpod/dotfiles` portable install |
| [`busybox`](.devcontainer/busybox/devcontainer.json) | `docker.io/library/busybox:latest` | Stock BusyBox applets and sparse filesystem (zero packages added) |
| [`ubi-micro`](.devcontainer/ubi-micro/devcontainer.json) | `registry.access.redhat.com/ubi9/ubi-micro` | Stock minimal Red Hat userspace without a package manager or `awk` |

## Requirements

- `sshpod` 0.7.0 or later, or a compatible build via `SSHPOD_BIN=/path/to/sshpod`
- Rootless Podman on Linux
- OpenSSH client tools `ssh`, `sftp`, `ssh-keygen`, `ssh-agent`, and `ssh-add`
- Python 3 (3.8 or later) and `just`

## Automated tests

```sh
just check                                      # Python and JSON syntax
just test                                       # All four images, continuing after failures
just test-one alpine                            # One named image
SSHPOD_BIN=/path/to/sshpod just test              # Use a different sshpod build
SSHPOD_AGENT_RELEASE_DIR=/path/to/release just test
SSHPOD_DOTFILES_REPO=https://github.com/sshpod/dotfiles.git just test
```

The release directory supplies the assets, including checksums, for the
`sshpod-agent` version pinned by the selected sshpod build. On `debian` and
`alpine`, the harness configures sshpod's `dotfiles.repository` (defaulting to
`https://github.com/sshpod/dotfiles.git`, overridable via
`SSHPOD_DOTFILES_REPO`) and verifies that `install.sh` installs `~/.profile`,
`~/.gitconfig`, `~/.gitignore_global`, and `~/.ssh/config` (`0600`) without
interfering with `~/.ssh/authorized_keys`. For an offline run, also have the
four images available in the local Podman store.

Each run uses a unique workspace name, temporary XDG config and cache, and a
disposable SSH identity. The harness verifies `sshpod/dotfiles` on `debian` and
`alpine`, checks for `sshd` before configuring `sshpod-agent`, repeats
`--authorize-key` to verify idempotent merges, then checks SSH exec and
workspace variables, an interactive PTY and its exit status, a byte-for-byte
SFTP round trip, a forwarded agent socket, workspace health, and one JSON
monitor sample. Cleanup calls `sshpod delete` and uses Podman to remove
remaining containers with the test workspace's labels.

## Known issues

- **`ubi-micro` (`--authorize-key` / `--authorize-agent`)**: Stock
  `registry.access.redhat.com/ubi9/ubi-micro` omits `awk`. This was fixed in
  [sshpod/sshpod#77](https://github.com/sshpod/sshpod/issues/77) (included in
  `sshpod` `0.7.0`). On earlier pre-fix builds, `sshpod ssh-config --authorize-key`
  exits `127`, so `just test` reports `ubi-micro FAIL`; pre-seeding
  `~/.ssh/authorized_keys` manually lets you diagnose the remaining
  `sshpod-agent` checks.

## Manual test

Run from the repository root. Set `image` to the config you want to test. The
subshell uses temporary client state and deletes the workspace on exit.

```sh
(
  set -eu
  image=alpine
  tmp=$(mktemp -d /tmp/sshpod-agent-manual.XXXXXXXX)
  ws="agent-manual-${tmp##*.}"
  host="$ws.local.sshpod"
  export XDG_CONFIG_HOME="$tmp/config" XDG_CACHE_HOME="$tmp/cache"
  unset SSH_AUTH_SOCK SSH_AGENT_PID
  cleanup() {
    result=$?
    sshpod delete "$ws" --provider local || result=1
    rm -rf -- "$tmp"
    exit "$result"
  }
  trap cleanup EXIT

  # Start the stock image and confirm it has no sshd.
  sshpod provider add local --type local
  sshpod up "$ws" --provider local --config ".devcontainer/$image/devcontainer.json"
  sshpod exec "$ws" --provider local -- sh -c '! command -v sshd'

  # Generate a key and an OpenSSH host entry for sshpod-agent.
  ssh-keygen -q -t ed25519 -N '' -f "$tmp/id_ed25519"
  sshpod ssh-config "$ws" --provider local --sshpod-agent \
    --authorize-key "$tmp/id_ed25519.pub" --forward-agent --file "$tmp/ssh_config" --check
  set -- -F "$tmp/ssh_config" -i "$tmp/id_ed25519" -o IdentitiesOnly=yes \
    -o BatchMode=yes -o UserKnownHostsFile="$tmp/known_hosts"

  # Inspect the workspace variables, then check the interactive terminal.
  ssh -a "$@" -o StrictHostKeyChecking=accept-new "$host" \
    'printf "%s\n" "$PWD" "$SSHPOD" "$SSHPOD_WORKSPACE_ID" "$SSHPOD_WORKSPACE_FOLDER"'
  ssh -a -tt "$@" -o StrictHostKeyChecking=yes "$host"
  # In the interactive shell, run: test -t 0 && test -t 1 && echo PTY-ready
  # Then type exit to continue.

  printf 'sshpod-agent SFTP test\n' > "$tmp/upload.txt"
  sftp "$@" -o StrictHostKeyChecking=yes -o ForwardAgent=no -b - "$host" <<EOF
put $tmp/upload.txt /tmp/$ws-sftp.txt
get /tmp/$ws-sftp.txt $tmp/download.txt
rm /tmp/$ws-sftp.txt
EOF
  cmp "$tmp/upload.txt" "$tmp/download.txt"

  ssh-agent -a "$tmp/agent.sock" sh -c 'ssh-add "$1" && shift && exec "$@"' sh \
    "$tmp/id_ed25519" ssh -A "$@" -o StrictHostKeyChecking=yes "$host" \
    'test -n "${SSH_AUTH_SOCK:-}" && test -S "$SSH_AUTH_SOCK"'

  sshpod status "$ws" --provider local --health
  sshpod status "$ws" --provider local --health --output json
  sshpod monitor "$ws" --provider local --once --output json
)
```
