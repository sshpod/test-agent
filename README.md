# sshpod-agent minimal-image tests

This repository provides copy-and-paste Dev Container examples and automated
tests for sshpod's optional [`sshpod-agent`](https://github.com/sshpod/agent)
SSH integration on four minimal Linux images without `openssh-server`.

- `debian` installs `ca-certificates`, `curl`, `git`, and `zsh` via
  `postCreateCommand`, sets `zsh` as the login shell, and runs
  [`sshpod/dotfiles`](https://github.com/sshpod/dotfiles) with full `chezmoi`
  (installing `~/.zshrc`, `~/.zshrc.d/`, `~/.config/{nvim,tmux,herdr}`, `mise`,
  `slick`, and `zinit`).
- `alpine` installs only `ca-certificates` and `git` and exercises the portable
  POSIX-shell fallback of [`sshpod/dotfiles`](https://github.com/sshpod/dotfiles).
- `busybox` and `ubi-micro` use the stock images with zero packages added.

Each config mounts this checkout at `/workspaces/test-agent` with shared
SELinux relabeling (`z`) for hosts such as Fedora. [Podman bind mount options](https://docs.podman.io/en/stable/markdown/podman-run.1.html#mount-type-type-type-specific-option)

| Dev Container config | Image | Coverage |
| --- | --- | --- |
| [`debian`](.devcontainer/debian/devcontainer.json) | `docker.io/library/debian:trixie-slim` | Slim glibc + `zsh` + full `chezmoi` `sshpod/dotfiles` (`slick` prompt) |
| [`alpine`](.devcontainer/alpine/devcontainer.json) | `docker.io/library/alpine:latest` | musl/BusyBox + portable POSIX `sshpod/dotfiles` fallback |
| [`busybox`](.devcontainer/busybox/devcontainer.json) | `docker.io/library/busybox:latest` | Stock BusyBox applets and sparse filesystem (zero packages added) |
| [`ubi-micro`](.devcontainer/ubi-micro/devcontainer.json) | `registry.access.redhat.com/ubi9/ubi-micro` | Stock minimal Red Hat userspace without a package manager or `awk` |

> **Why dotfiles differ across images:** [`sshpod/dotfiles`](https://github.com/sshpod/dotfiles)
> is POSIX `/bin/sh` and is not Debian-specific. Each config here exercises a
> different tier on purpose: `debian` installs `curl` and `zsh` so `install.sh`
> installs `chezmoi`, `mise`, `slick`, and `zinit`; `alpine` intentionally
> omits `curl` and `zsh` so `install.sh` exercises its portable fallback
> (`~/.profile`, `~/.gitconfig`, `~/.ssh/config`) — add `curl` and `zsh` to
> `apk add` if you want full `chezmoi` + `zsh` on Alpine; `busybox` and
> `ubi-micro` have no `git` or package manager and stay completely unmodified
> (to apply dotfiles there, bind-mount a host checkout of `sshpod/dotfiles` and
> run its `install.sh`, or use `ubi9/ubi-minimal` with `microdnf`).

## Quick start (launch and SSH)

Use the `just` shortcuts to launch any image (`debian`, `alpine`, `busybox`, or
`ubi-micro`) as a persistent workspace ready for OpenSSH or Herdr:

```sh
just up debian          # Starts test-agent-debian, installs dotfiles, configures sshpod-agent
just ssh debian         # Opens an SSH session (or connect Herdr to test-agent-debian.local.sshpod)
just status debian      # Checks workspace status + sshpod-agent health
just delete debian      # Removes the workspace when done
```

To use a specific public key file with `just up`:

```sh
just up debian ~/.ssh/id_ed25519.pub
```

Or run the underlying `sshpod` commands directly from the repository root:

```sh
img=debian   # or: alpine, busybox, ubi-micro

# Register the local provider once (skip if already configured)
sshpod provider add local --type local

# Start the workspace (debian and alpine apply sshpod/dotfiles automatically)
sshpod up "demo-$img" --provider local --config ".devcontainer/$img/devcontainer.json"

# Configure OpenSSH for sshpod-agent, authorize your key, and check readiness
# (use --authorize-agent instead of --authorize-key if your agent has no sk-* keys)
sshpod ssh-config "demo-$img" --provider local --sshpod-agent \
  --authorize-key ~/.ssh/id_ed25519.pub --forward-agent --check

# Connect with OpenSSH or Herdr
ssh "demo-$img.local.sshpod"

# Optional health / monitor checks and cleanup
sshpod status "demo-$img" --provider local --health
sshpod monitor "demo-$img" --provider local --once
sshpod delete "demo-$img" --provider local
```

> **Personal dotfiles globally:** To apply your own dotfiles automatically to
> every new sshpod workspace instead of via `postCreateCommand`, add a
> `dotfiles` block to `~/.config/sshpod/config.yaml`:
>
> ```yaml
> dotfiles:
>   repository: https://github.com/sshpod/dotfiles.git
> ```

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
```

The release directory supplies the assets, including checksums, for the
`sshpod-agent` version pinned by the selected sshpod build. For an offline run,
also have the four images available in the local Podman store.

Each run uses a unique workspace name, temporary XDG config and cache, and a
disposable SSH identity. The harness verifies automatic `sshpod/dotfiles`
installation on `debian` and `alpine` (`~/.profile`, `~/.gitconfig`,
`~/.gitignore_global`, and `~/.ssh/config` mode `0600`), checks for `sshd`
before configuring `sshpod-agent`, repeats `--authorize-key` to verify
idempotent merges, then checks SSH exec and workspace variables, an interactive
PTY and its exit status, a byte-for-byte SFTP round trip, a forwarded agent
socket, workspace health, and one JSON monitor sample. Cleanup calls
`sshpod delete` and uses Podman to remove remaining containers with the test
workspace's labels.

## Manual test (isolated)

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
