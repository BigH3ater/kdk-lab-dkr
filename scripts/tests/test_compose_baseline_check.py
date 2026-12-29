"""Tests for the docker-sock gate in scripts/compose-baseline-check.py.

Run: python3 -m pytest scripts/tests/test_compose_baseline_check.py
"""
import importlib.util
import pathlib

import pytest

HERE = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location(
    "compose_baseline_check", HERE / "compose-baseline-check.py")
cb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cb)


def gaps(volumes, labels=None):
    svc = {"image": "x/y:1.2.3", "volumes": volumes}
    if labels:
        svc["labels"] = labels
    missing, waived, _ = cb.evaluate(svc)
    return missing, waived


@pytest.mark.parametrize("src", [
    "/var/run/docker.sock", "/run/docker.sock", "/run/containerd/containerd.sock",
    "/", "//", "/run", "/run/", "//run", "/run/.", "/var/../run", "/var/run",
    "/var/run/", "/run/containerd", "/run/containerd/io.containerd.runtime.v2.task",
    "${DOCKER_SOCK:-/var/run/docker.sock}", "${RUNDIR:-/run}", "${RUNDIR-/run/}",
])
def test_flags_socket_and_its_directories(src):
    missing, _ = gaps([f"{src}:/mnt/x:ro"])
    assert "docker-sock" in missing


@pytest.mark.parametrize("src", [
    "/run/dbus", "/run/udev", "/var/lib/docker", "/srv/run", "./run.py",
    "/opt/kdk-lab/app/data", "${DATA:-/srv/data}",
])
def test_ignores_other_paths(src):
    missing, _ = gaps([f"{src}:/data:ro"])
    assert "docker-sock" not in missing


def test_long_syntax_directory_bind_is_flagged():
    vol = {"type": "bind", "source": "/run", "target": "/host-run",
           "read_only": True, "bind": {"recursive": "disabled"}}
    missing, _ = gaps([vol])
    assert "docker-sock" in missing


def test_bare_variable_source_checked_by_target():
    missing, _ = gaps(["${SOCK}:/var/run/docker.sock:ro"])
    assert "docker-sock" in missing
    missing, _ = gaps(["${DATA}:/data"])
    assert "docker-sock" not in missing


def test_exception_label_waives_it():
    missing, waived = gaps(["/run:/host-run:ro"],
                           {"kdk.baseline.exception": "docker-sock: socket proxy"})
    assert "docker-sock" not in missing
    assert waived["docker-sock"] == "socket proxy"


@pytest.mark.parametrize("raw,want", [
    ("//run", "/run"), ("/run/.", "/run"), ("/var/../run", "/run"),
    ("/run/", "/run"), ("/", "/"), ("${X:-/var/run/}", "/var/run"), ("./a/../b", "./a/../b"),
])
def test_norm_path(raw, want):
    assert cb.norm_path(raw) == want
