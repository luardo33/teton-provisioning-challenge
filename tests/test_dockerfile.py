"""
The Dockerfile is a review-environment convenience only (see README.md
and the Dockerfile's own header comment): it must never claim to drive
real Wi-Fi hardware. This suite cannot actually build the image (no
sandbox here can reach Docker Hub), so what it checks instead is the
one thing that would make the image actively misleading if it drifted:
TETON_SIMULATE must stay 1, never 0, and the entrypoint must be the
same scripts/demo.sh everything else in this repo already exercises.
"""

import os

DOCKERFILE_PATH = os.path.join(os.path.dirname(__file__), "..", "Dockerfile")
DOCKERIGNORE_PATH = os.path.join(os.path.dirname(__file__), "..", ".dockerignore")


def _read_dockerfile() -> str:
    with open(DOCKERFILE_PATH, encoding="utf-8") as f:
        return f.read()


def test_dockerfile_exists():
    assert os.path.isfile(DOCKERFILE_PATH)


def test_simulate_mode_is_pinned_to_one_not_zero():
    dockerfile = _read_dockerfile()
    assert "TETON_SIMULATE=1" in dockerfile
    # Only check actual Dockerfile instruction lines, not the header
    # comment that explains, in prose, why TETON_SIMULATE=0 would be
    # wrong here -- that comment legitimately contains the substring.
    instruction_lines = [
        line for line in dockerfile.splitlines() if line.strip() and not line.strip().startswith("#")
    ]
    assert not any("TETON_SIMULATE=0" in line for line in instruction_lines)


def test_entrypoint_is_the_same_demo_script_everything_else_uses():
    dockerfile = _read_dockerfile()
    assert 'CMD ["bash", "scripts/demo.sh"]' in dockerfile


def test_requirements_are_installed_from_the_real_requirements_file():
    dockerfile = _read_dockerfile()
    assert "requirements.txt" in dockerfile
    assert "pip install" in dockerfile or "pip3 install" in dockerfile


def test_curl_is_installed_since_demo_sh_needs_it_for_the_debug_pin_endpoint():
    dockerfile = _read_dockerfile()
    assert "curl" in dockerfile


def test_dockerignore_exists_and_excludes_git_and_evidence():
    assert os.path.isfile(DOCKERIGNORE_PATH)
    with open(DOCKERIGNORE_PATH, encoding="utf-8") as f:
        ignore = f.read()
    assert ".git" in ignore
    assert "evidence/" in ignore
