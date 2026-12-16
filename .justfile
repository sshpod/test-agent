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
