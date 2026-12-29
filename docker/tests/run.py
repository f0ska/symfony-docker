#!/usr/bin/env python3
"""Run wrapper checks with disposable Docker Compose projects."""

import argparse
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
SHELLS = {"bash", "dash", "sh"}
# Keep Docker client settings, including credential helpers and SSH-based contexts.
CLIENT_ENVIRONMENT = {
    "PATH", "HOME", "USERPROFILE", "XDG_CONFIG_HOME", "XDG_RUNTIME_DIR", "SSH_AUTH_SOCK",
    "DOCKER_CONFIG", "DOCKER_CONTEXT", "DOCKER_HOST", "DOCKER_CERT_PATH", "DOCKER_TLS",
    "DOCKER_TLS_VERIFY",
}
FIXTURE_FILES = (
    ".env.dist", "docker-compose.yml", "setup", "composer", "console", "symfony", "install",
    "docker/config/nginx/Dockerfile", "docker/config/nginx/templates/default.conf.template",
    "docker/config/php/Dockerfile", "docker/config/php/entrypoint.sh",
    "docker/config/php/override-fpm.conf", "docker/config/php/override-php.ini",
    "docker/setup/check-compose.sh", "docker/setup/check.py", "docker/setup/resolve.py",
    "docker/tests/run.py", "docker/tests/scenario.sh",
)


def repository_paths():
    entries = subprocess.check_output(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"], cwd=ROOT,
    )
    return sorted({Path(os.fsdecode(path)) for path in entries.split(b"\0") if path})


def copy_sources(destination):
    for name in FIXTURE_FILES:
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / name, target)
    for name in ("docker/data", "docker/var"):
        (destination / name).mkdir()


def validate_shell(paths):
    for path in paths:
        source = ROOT / path
        if not source.is_file():
            continue
        with source.open("rb") as file:
            first = file.readline()
        if not first.startswith(b"#!"):
            continue
        words = shlex.split(os.fsdecode(first[2:]))
        interpreter = Path(words[0]).name
        if interpreter == "env" and len(words) > 1:
            interpreter = words[2] if words[1] == "-S" else words[1]
        if interpreter in SHELLS:
            print(f"Checking {path} with {interpreter}", file=sys.stderr)
            subprocess.run([interpreter, "-n", str(source)], check=True)

    # These entry points and Docker build recipes pass inline scripts to a separate shell.
    for name in ("composer", "console", "setup", "docker/tests/scenario.sh"):
        for invocation in re.finditer(
            r"""\b(sh|bash) -[a-z]*c ((?:'[^']*'|"[^"]*")+)""", (ROOT / name).read_text(),
        ):
            interpreter, quoted = invocation.groups()
            script, = shlex.split(quoted)
            subprocess.run([interpreter, "-n"], input=script, text=True, check=True)
    for dockerfile in (ROOT / "docker/config").glob("*/Dockerfile"):
        for instruction in dockerfile.read_text().replace("\\\n", "").splitlines():
            if instruction.startswith("RUN "):
                subprocess.run(["sh", "-n"], input=instruction[4:], text=True, check=True)


def run_scenario(env, cache, pair):
    project = f"wrapper-test-{uuid4().hex[:16]}"
    label = f"Symfony {pair[0]} / PHP {pair[1]}" if pair else "default Symfony / PHP selections"
    print(f"Running {label} ({project})", flush=True)
    with tempfile.TemporaryDirectory(prefix=f"{project}-") as directory:
        workspace = Path(directory).resolve()
        fixture = workspace / "wrapper"
        scratch = workspace / "scratch"
        scratch.mkdir()
        copy_sources(fixture)
        template = fixture / ".env.dist"
        settings = template.read_text()
        settings = re.sub(r"^PROJECT_IP=.*$", "PROJECT_IP=127.0.0.1", settings, flags=re.MULTILINE)
        settings = re.sub(r"^(PROJECT_SECURE_PORT|PROJECT_UNSECURE_PORT|MYSQL_EXT_PORT)=.*$",
                          r"\1=0", settings, flags=re.MULTILINE)
        template.write_text(settings)
        fixture_cache = fixture / ".setup-cache"
        if cache.exists():
            shutil.copytree(cache, fixture_cache)

        command = ["bash", "docker/tests/scenario.sh", project, str(scratch), *pair]
        with subprocess.Popen(command, cwd=fixture, env={**env, "TMPDIR": str(scratch)},
                              start_new_session=True) as scenario:
            try:
                result = scenario.wait()
            except KeyboardInterrupt:
                if scenario.poll() is None:
                    os.killpg(scenario.pid, signal.SIGTERM)
                scenario.wait()
                raise
        if fixture_cache.exists():
            shutil.copytree(fixture_cache, cache, dirs_exist_ok=True)
        if result:
            print(f"Failed {label} ({project}), exit status {result}", file=sys.stderr)
        return result == 0


def branch(value):
    if not re.fullmatch(r"[0-9]+\.[0-9]+", value):
        raise argparse.ArgumentTypeError("expected a major.minor branch")
    return value


def interrupted(signum, frame):
    raise KeyboardInterrupt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pair", metavar="BRANCH", type=branch, nargs="*",
                        help="Symfony and PHP branches, in that order")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--matrix", action="store_true", help="run every resolved CI pair")
    mode.add_argument("--matrix-json", action="store_true", help="validate and emit the CI matrix")
    mode.add_argument("--scenario", action="store_true", help="run only the specified CI pair")
    parser.add_argument("--cache-dir", type=Path, metavar="DIRECTORY",
                        help="export matrix metadata to a new directory, or seed scenarios from it")
    options = parser.parse_args()
    if ((options.pair and len(options.pair) != 2)
            or (options.scenario and not options.pair)
            or (options.pair and (options.matrix or options.matrix_json))):
        parser.error("provide a Symfony and PHP branch pair, or select a matrix mode")
    snapshot = options.cache_dir
    if snapshot is not None:
        snapshot = snapshot.resolve()
        if snapshot.is_relative_to(ROOT):
            parser.error("--cache-dir must be outside the checkout")
        if not options.matrix_json and not snapshot.is_dir():
            parser.error("--cache-dir must contain an exported matrix cache")

    for sig in (signal.SIGHUP, signal.SIGTERM):
        signal.signal(sig, interrupted)

    env = {name: os.environ[name] for name in CLIENT_ENVIRONMENT if name in os.environ}
    env["LC_ALL"] = "C"
    prerequisite = subprocess.run([ROOT / "docker/setup/check-compose.sh"], cwd=ROOT, env=env)
    if prerequisite.returncode:
        return prerequisite.returncode

    with tempfile.TemporaryDirectory(prefix="wrapper-test-validation-") as directory:
        common = Path(directory)
        cache = common / ".setup-cache"
        if snapshot is not None and not options.matrix_json:
            shutil.copytree(snapshot, cache)
        pairs = [options.pair]
        if not options.scenario:
            validate_shell(repository_paths())
            copy_sources(common)
            setup = ["./setup", "--matrix" if options.matrix or options.matrix_json else "help"]
            matrix = subprocess.check_output(setup, cwd=common, env=env, text=True)
            subprocess.run([sys.executable, "docker/setup/check.py"], cwd=common, env=env,
                           stdout=sys.stderr, check=True)
            if options.matrix_json:
                if snapshot is not None:
                    shutil.copytree(cache, snapshot)
                print(matrix.strip())
                return 0
            if options.matrix:
                pairs = [(entry["symfony"], entry["php"]) for entry in json.loads(matrix)["include"]]

        success = True
        for pair in pairs:
            if not run_scenario(env, cache, pair):
                success = False
        return 0 if success else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("Wrapper tests interrupted.", file=sys.stderr)
        sys.exit(130)
    except (OSError, subprocess.CalledProcessError) as error:
        print(f"Wrapper tests failed: {error}", file=sys.stderr)
        sys.exit(1)
