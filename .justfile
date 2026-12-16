default:
    @just --list

# Check Python and Dev Container JSON syntax.
check:
    python3 -m py_compile scripts/test-agent.py
    @for config in .devcontainer/*/devcontainer.json; do python3 -m json.tool "$config" > /dev/null || exit 1; done

# Run the live matrix and report every image result.
test:
    python3 scripts/test-agent.py --keep-going

# Run a single image (debian, alpine, busybox, or ubi-micro).
test-one image:
    python3 scripts/test-agent.py {{quote(image)}}

# Start a persistent workspace (debian, alpine, busybox, or ubi-micro) ready for SSH/Herdr.
up image key="":
    #!/bin/sh
    set -eu
    img={{quote(image)}}
    key={{quote(key)}}
    ws="test-agent-$img"
    cfg=".devcontainer/$img/devcontainer.json"
    if [ ! -f "$cfg" ]; then
        printf 'Unknown image %s (expected: debian, alpine, busybox, or ubi-micro)\n' "$img" >&2
        exit 1
    fi
    sshpod provider list 2>/dev/null | grep -Eq '^local([[:space:]]|$)' || sshpod provider add local --type local
    sshpod up "$ws" --provider local --config "$cfg"
    if [ -n "$key" ]; then
        sshpod ssh-config "$ws" --provider local --sshpod-agent --authorize-key "$key" --forward-agent --check
    elif [ -f "$HOME/.ssh/id_ed25519.pub" ]; then
        sshpod ssh-config "$ws" --provider local --sshpod-agent --authorize-key "$HOME/.ssh/id_ed25519.pub" --forward-agent --check
    else
        sshpod ssh-config "$ws" --provider local --sshpod-agent --authorize-agent --forward-agent --check
    fi
    printf '\nReady! Connect with:\n  ssh %s.local.sshpod\n' "$ws"

# Open an SSH session into a persistent workspace created with `just up <image>`.
ssh image:
    ssh "test-agent-{{image}}.local.sshpod"

# Show workspace status and sshpod-agent health for a persistent workspace.
status image:
    sshpod status "test-agent-{{image}}" --provider local --health

# Delete a persistent workspace created with `just up <image>`.
delete image:
    #!/bin/sh
    set -eu
    img={{quote(image)}}
    ws="test-agent-$img"
    sshpod delete "$ws" --provider local
    ssh-keygen -R "$ws.local.sshpod" >/dev/null 2>&1 || true
