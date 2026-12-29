"""Exercise the setup entry point in a disposable repository copy."""

from io import BytesIO
import json
import os
from pathlib import Path
import re
import runpy
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlencode

import resolve

ROOT = Path(__file__).resolve().parents[2]
DIGEST = "a" * 64


def cache(root, key, url, body):
    path = root / ".setup-cache" / f"{key}.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps({"url": url, "time": time.time(), "body": body}))


def seed(root):
    symfony = {
        "symfony_versions": {"lts": "7.4.2"},
        "latest_stable_version": "8.1",
        "supported_versions": ["7.4", "8.1"],
        "security_maintained_versions": ["6.4"],
        "min_php_requirements": {
            "6.4": "8.1.0", "7.4": "8.2.0", "8.0": "8.4.0", "8.1": "8.4.0", "8.2": "8.4.0",
        },
    }
    cache(root, "symfony", "https://symfony.com/releases.json", json.dumps(symfony))
    cache(
        root, "xdebug-compat", "https://xdebug.org/docs/compat",
        "<tr class='xdebugversion'><th>3.6</th><th>3.5</th><th>3.4</th></tr>"
        "<tr><th>PHP 8.6</td><td>✔</td><td> </td><td> </td></tr>"
        "<tr><th>PHP 8.5</td><td>✔</td><td>✔</td><td> </td></tr>"
        "<tr><th>PHP 8.4</td><td>✔</td><td>✔</td><td>✔</td></tr>"
        "<tr><th>PHP 8.2</td><td>✔</td><td>✔</td><td>✔</td></tr>"
        "<tr><th>PHP 8.1</td><td>✔</td><td>✔</td><td>✔</td></tr>",
    )
    cache(
        root, "xdebug-releases", "https://xdebug.org/download",
        "".join(
            f'<a title="SHA256:&nbsp;{DIGEST}" href=\'/files/xdebug-{release}.tgz\'>source</a>'
            for release in ("3.4.7", "3.5.3", "3.6.0alpha1")
        ),
    )
    cache(root, "php-eol", "https://www.php.net/eol.php", "<tr><td>8.1</td></tr>")
    cache(
        root, "mariadb-maintenance", "https://mariadb.org/about/",
        "<table><tr><th></th><th></th><th colspan='3'>End of Life date for maintenance</th></tr>"
        "<tr><th>Release</th><th>GA release date</th><th>Community</th><th>Enterprise</th><th>Extended</th></tr>"
        "<tr><td><a>10.5</a></td><td>24 Jun 2020</td><td>24 Jun 2025</td><td>16 Jul 2099</td><td>16 Jul 2099</td></tr>"
        "<tr><td><a>11.8</a></td><td>4 Jun 2025</td><td>4 Jun 2099</td><td>22 Oct 2099</td><td>22 Oct 2099</td></tr></table>",
    )
    cache(
        root, "composer", "https://getcomposer.org/versions",
        json.dumps({"stable": [
            {"version": "2.11.4", "min-php": 70205, "path": "/download/2.11.4/composer.phar"}
        ]}),
    )
    cache(
        root, "composer-2.11.4", "https://getcomposer.org/download/2.11.4/composer.phar.sha256sum",
        f"{DIGEST}  composer.phar",
    )
    for repository, tag, files in (
        ("php/pie", "1.6.4", ["pie.phar"]),
        ("symfony-cli/symfony-cli", "v5.23.0",
         ["symfony-cli_linux_amd64.tar.gz", "symfony-cli_linux_arm64.tar.gz"]),
    ):
        release = {
            "draft": False, "prerelease": False, "tag_name": tag,
            "assets": [{"name": name, "digest": f"sha256:{DIGEST}"} for name in files],
        }
        cache(
            root, f"{repository.replace('/', '-')}-latest",
            f"https://api.github.com/repos/{repository}/releases/latest", json.dumps(release),
        )
    cache(
        root, "php-pie-1.6.4-php", "https://raw.githubusercontent.com/php/pie/1.6.4/composer.json",
        '{"require":{"php":"8.1.*||8.2.*||8.4.*||8.5.*||8.6.*"}}',
    )
    for repository, prefix, tags in (
        *[("php", f"8.{minor}-fpm", [f"8.{minor}-fpm"]) for minor in (1, 2, 4, 5, 6)],
        ("mariadb", "11.8", ["11.8.9", "11.8.10"]),
        ("mariadb", "11.8.10", ["11.8.10"]),
        ("mariadb", "11.8.9", ["11.8.9"]),
        ("mariadb", "11.4", ["11.4.10"]),
        ("mariadb", "10.5", ["10.5.29"]),
    ):
        query = urlencode({"page_size": 100, "name": prefix})
        cache(
            root, f"{repository}-{prefix}-1",
            f"https://hub.docker.com/v2/repositories/library/{repository}/tags/?{query}",
            json.dumps({"results": [{"name": tag} for tag in tags], "next": None}),
        )


def run(root, *arguments, error=None):
    result = subprocess.run(
        ["./setup", "--offline", *arguments], cwd=root, text=True, capture_output=True, check=False,
    )
    if error is None:
        assert result.returncode == 0, result.stderr
    else:
        assert result.returncode != 0 and error in result.stderr, result.stderr
    return result


def compose_services(root, error=None):
    result = subprocess.run(
        ["docker", "compose", "config", "--format", "json"],
        cwd=root, text=True, capture_output=True, check=False,
    )
    if error is not None:
        assert result.returncode != 0 and error in result.stderr, result.stderr
        return None
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)["services"]


def mysql_service(root):
    return compose_services(root)["mysql"]


def check_storage_mount(root, patch):
    service = mysql_service(root)
    branch = patch.rsplit(".", 1)[0]
    assert service["image"] == f"mariadb:{patch}"
    assert [volume["source"] for volume in service["volumes"] if volume["target"] == "/var/lib/mysql"] == [
        str(root / "docker/data" / f"mariadb-{branch}"),
    ]


def check_lifecycle_preview(root, fresh):
    env = root / ".env"
    original = fresh.replace("MARIADB_VERSION=11.8.10", "MARIADB_VERSION=11.8.9")
    original = original.replace("serverVersion=11.8.10", "serverVersion=11.8.9")
    original = original.replace("PHP_VERSION=8.5", "PHP_VERSION=8.4")
    original = original.replace("MYSQL_ROOT_PASSWORD=root", "MYSQL_ROOT_PASSWORD=private-preview-marker")
    env.write_text(original)
    check = run(root, "check", "--non-interactive").stdout
    preview = run(root, "upgrade", "--dry-run", "--non-interactive").stdout
    assert "Newer compatible PHP branch available: 8.5" in check
    assert "Newer Symfony scaffold branches available: 8.0, 8.1" in check
    assert "PHP: 8.4 -> 8.4" in preview
    assert "MariaDB: 11.8.9 -> 11.8.10" in preview
    assert "Pending runtime checks" in preview
    assert "private-preview-marker" not in check + preview
    assert "\033[" not in check + preview

    switched = run(root, "upgrade", "--dry-run", "--mariadb", "11.4").stdout
    assert "MariaDB storage: docker/data/mariadb-11.8 -> docker/data/mariadb-11.4" in switched
    run(root, "upgrade", "--dry-run", "--app-dir", "new-app", error="retain the configured project")
    run(root, "upgrade", "--dry-run", "--php", "8.6", error="no compatible stable Xdebug")

    master, terminal = os.openpty()
    try:
        os.write(master, b"n\n")
        declined = subprocess.run(
            ["./setup", "--offline", "upgrade"], cwd=root, stdin=terminal, text=True, capture_output=True,
        )
    finally:
        os.close(terminal)
        os.close(master)
    assert declined.returncode == 0, declined.stderr
    assert "Environment changes declined" in declined.stdout
    assert env.read_text() == original
    assert not (root / "project").exists()
    assert not (root / "docker/data").exists()
    env.write_text(fresh)


def check_aliases(root, fresh):
    env = root / ".env"
    aliases = (
        'SITE_DIR="apps/local-site"\nSITE_PROJECT=local-site\n'
        + re.sub(r"(?m)^COMPOSE_PROJECT_NAME=.*$", "COMPOSE_PROJECT_NAME=${SITE_PROJECT}", fresh)
    )
    aliases = re.sub(r"(?m)^SYMFONY_APP_DIR=.*$", 'SYMFONY_APP_DIR="$SITE_DIR"', aliases)
    env.write_text(aliases)
    run(root)
    migrated = env.read_text()
    assert 'SYMFONY_APP_DIR="$SITE_DIR"\n' in migrated
    assert "COMPOSE_PROJECT_NAME=${SITE_PROJECT}\n" in migrated
    configuration = subprocess.check_output(
        ["docker", "compose", "config", "--format", "json"], cwd=root, text=True,
    )
    rendered = json.loads(configuration)
    assert rendered["name"] == "local-site"
    assert rendered["services"]["php"]["environment"]["SYMFONY_APP_DIR"] == "apps/local-site"
    run(root)
    assert env.read_text() == migrated
    for replacement in ("SITE_DIR=../outside", "OTHER_DIR=apps/local-site"):
        invalid = aliases.replace('SITE_DIR="apps/local-site"', replacement)
        env.write_text(invalid)
        run(root, error="App directory")
        assert env.read_text() == invalid
    collision = aliases.replace("SITE_DIR=", "HOME=").replace("$SITE_DIR", "$HOME")
    env.write_text(collision)
    run(root, "install", "--non-interactive", error="Compose identity differs")
    assert env.read_text() == collision

    compound = aliases.replace('SITE_DIR="apps/local-site"', 'APP_GROUP="apps"\nSITE_NAME=site')
    compound = compound.replace('$SITE_DIR', '${APP_GROUP}/site')
    compound = compound.replace('${SITE_PROJECT}', 'prefix-${SITE_PROJECT}-$SITE_NAME')
    env.write_text(compound)
    run(root)
    migrated = env.read_text()
    assert 'SYMFONY_APP_DIR="${APP_GROUP}/site"\n' in migrated
    assert "COMPOSE_PROJECT_NAME=prefix-${SITE_PROJECT}-$SITE_NAME\n" in migrated
    rendered = json.loads(subprocess.check_output(
        ["docker", "compose", "config", "--format", "json"], cwd=root, text=True,
    ))
    assert rendered["name"] == "prefix-local-site-site"
    assert rendered["services"]["php"]["environment"]["SYMFONY_APP_DIR"] == "apps/site"
    run(root)
    preview = run(root, "upgrade", "--dry-run").stdout
    assert "Compose project: prefix-local-site-site" in preview
    assert "App directory: apps/site" in preview
    assert env.read_text() == migrated
    for invalid, error in (
        (compound.replace("APP_GROUP=", "OTHER_GROUP="), "earlier literal"),
        (compound.replace('APP_GROUP="apps"', 'APP_GROUP=".."'), "App directory"),
    ):
        env.write_text(invalid)
        run(root, error=error)
        assert env.read_text() == invalid
    changed = "PHP_VERSION=8.5\n" + re.sub(r"(?m)^PHP_VERSION=.*\n", "", compound)
    changed = changed.replace("${APP_GROUP}", "${PHP_VERSION}")
    env.write_text(changed)
    run(root, "--php", "8.4", error="SYMFONY_APP_DIR changed")
    assert env.read_text() == changed
    env.write_text(migrated)
    run(root, "--app-dir", "apps/override", "--project-name", "override")
    assert "SYMFONY_APP_DIR=apps/override\n" in env.read_text()
    assert "COMPOSE_PROJECT_NAME=override\n" in env.read_text()
    env.write_text(fresh)


def check_upgrade_publication(root, fresh):
    env = root / ".env"
    wrapper = root / "docker-client"
    wrapper.mkdir()
    docker = wrapper / "docker"
    docker.write_text(
        "#!/bin/sh\n"
        'case " $* " in\n'
        '    " compose "*" build "*)\n'
        '        printf "%s\\n" "$*" > build-request\n'
        '        printf "\\n# Edit while building\\n" >> .env\n'
        '        exit 0 ;;\n'
        '    " image rm "*) exit 0 ;;\n'
        '    " image tag "*|" compose "*" up "*) touch unexpected-activation; exit 1 ;;\n'
        'esac\n'
        f'exec "{shutil.which("docker")}" "$@"\n'
    )
    docker.chmod(0o755)
    client_env = os.environ | {"PATH": f"{wrapper}:{os.environ['PATH']}"}
    alternatives = (
        "compose.yaml", "compose.yml", "compose.override.yaml", "compose.override.yml",
        "docker-compose.override.yaml", "docker-compose.override.yml",
    )
    selections = (
        'COMPOSE_FILE="${CUSTOM_STACK:-private-compose-marker.yml}"\n',
        "COMPOSE_FILE=docker-compose.yml:private-compose-marker.yml\n",
        "COMPOSE_FILE=docker-compose.yml\nCOMPOSE_PATH_SEPARATOR=-\n",
        'COMPOSE_FILE=private-compose-marker.yml\nNOTES="line one\nCOMPOSE_FILE=docker-compose.yml\n"\n',
    )
    cases = [(name, "") for name in alternatives]
    cases.extend((None, selection) for selection in selections)
    for name, selection in cases:
        original = fresh + selection
        if name is not None:
            (root / name).write_text("deliberately invalid Compose file\n")
        env.write_text(original)
        for args in (("check",), ("upgrade", "--dry-run"), ("install",), ("upgrade",)):
            result = subprocess.run(
                ["./setup", "--offline", *args, "--non-interactive"],
                cwd=root, text=True, capture_output=True, check=False, env=client_env,
            )
            assert result.returncode != 0 and "manual Compose management" in result.stderr, result.stderr
            assert "private-compose-marker" not in result.stdout + result.stderr
            assert env.read_text() == original
            assert not (root / "build-request").exists()
            assert not (root / "unexpected-activation").exists()
        if name is not None:
            (root / name).unlink()

    override = root / "compose.override.yaml"
    override.write_text("deliberately invalid Compose file\n")
    for selection in ("docker-compose.yml", "./docker-compose.yml", str(root / "docker-compose.yml")):
        env.write_text(fresh + f'COMPOSE_FILE: "{selection}"\n')
        run(root, "upgrade", "--dry-run")
    override.unlink()
    fallback = root / "docker-compose.yaml"
    fallback.write_text("deliberately invalid Compose file\n")
    env.write_text(fresh)
    run(root, "upgrade", "--dry-run")
    fallback.unlink()

    for offline in (False, True):
        env.write_text(fresh)
        result = subprocess.run(
            ["./setup", "upgrade", "--non-interactive", *(["--offline"] if offline else [])],
            cwd=root, text=True, capture_output=True, check=False,
            env=client_env,
        )
        assert result.returncode != 0 and ".env changed" in result.stderr, result.stderr
        assert env.read_text() == fresh + "\n# Edit while building\n"
        assert not (root / "unexpected-activation").exists()
        assert ("--pull" in (root / "build-request").read_text().split()) != offline
    env.write_text(fresh)


def check_compose_prerequisite(root):
    with tempfile.TemporaryDirectory(prefix="compose-prerequisite-", dir=root) as directory:
        scratch = Path(directory)
        docker = scratch / "docker"
        docker.write_text(
            "#!/bin/sh\n"
            'if [ "$*" = "compose version --short" ]; then\n'
            '    IFS= read -r version < "${0%/*}/version"\n'
            '    [ -n "$version" ] || exit 1\n'
            '    printf "%s\\n" "$version"\n'
            'elif [ "$1" = run ]; then\n'
            '    printf "%s\\n" resolver-run\n'
            'else\n'
            '    printf "%s\\n" "Unexpected Docker invocation: $*" >&2\n'
            '    exit 99\n'
            'fi\n'
        )
        docker.chmod(0o755)
        version_file = scratch / "version"
        env = os.environ | {"PATH": f"{scratch}:{os.environ['PATH']}", "TMPDIR": str(scratch)}
        for version in ("5.8.1", "v5.8.1"):
            version_file.write_text(f"{version}\n")
            result = subprocess.run(["./setup", "help"], cwd=root, env=env,
                                    text=True, capture_output=True, check=True)
            assert result.stdout.strip() == "resolver-run", result
        for version in ("2.39.4", "50.0.0", ""):
            version_file.write_text(f"{version}\n")
            for command in (("./setup", "install", "--non-interactive"),
                            ("./docker/tests/run.py", "--matrix-json"),
                            ("./docker/tests/run.py", "--scenario", "7.4", "8.4")):
                result = subprocess.run(command, cwd=root, env=env,
                                        text=True, capture_output=True)
                detail = f'Found version "{version}"' if version else "Install the Docker Compose CLI plugin"
                assert result.returncode == 1, result
                assert "Docker Compose v5 is required" in result.stderr, result
                assert detail in result.stderr, result
                assert result.stdout == "", result
                assert set(scratch.iterdir()) == {docker, version_file}
                assert not (root / ".env").exists()
                assert not (root / ".setup-cache").exists()


def check_runner_cache():
    with tempfile.TemporaryDirectory(prefix="runner-cache-check-") as directory:
        workspace = Path(directory)
        root = workspace / "checkout"
        runner = runpy.run_path(str(ROOT / "docker/tests/run.py"))
        runner["copy_sources"](root)

        metadata = workspace / "metadata"
        metadata.mkdir()
        seed(metadata)
        source = shlex.quote(str(metadata / ".setup-cache"))
        scripts = {
            "bin/git": "exit 0\n",
            "bin/docker": "test \"$*\" = 'compose version --short' && echo 5.8.1\n",
            "setup": (
                'if [ "$*" = "--matrix" ]; then\n'
                f'    cp -R {source} .setup-cache\n'
                '    printf \'%s\\n\' \'{"include":[{"symfony":"7.4","php":"8.4"}]}\'\n'
                'fi\n'
            ),
            "docker/tests/scenario.sh": (
                f'diff -r {source} .setup-cache\n'
                'echo "Scenario started with the validation cache"\n'
                'echo refreshed > .setup-cache/php-pie-latest.json\n'
            ),
        }
        for name, script in scripts.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("#!/bin/sh\nset -eu\n" + script)
            path.chmod(0o755)
        (root / "docker/setup/check.py").write_text("print('Validation passed')\n")

        snapshot = workspace / "snapshot"
        command = ("./docker/tests/run.py", "--cache-dir", str(snapshot))
        env = os.environ | {"PATH": f"{root / 'bin'}:{os.environ['PATH']}"}
        produced = subprocess.run([*command, "--matrix-json"], cwd=root, env=env,
                                  capture_output=True, text=True, check=False)
        assert produced.returncode == 0, produced.stderr
        assert json.loads(produced.stdout) == {"include": [{"symfony": "7.4", "php": "8.4"}]}
        expected = {path.name: path.read_bytes() for path in (metadata / ".setup-cache").iterdir()}
        for mode in (("--scenario", "7.4", "8.4"), ()):
            consumed = subprocess.run([*command, *mode], cwd=root, env=env,
                                      capture_output=True, text=True, check=False)
            assert consumed.returncode == 0, consumed.stderr
            assert "Scenario started with the validation cache" in consumed.stdout, consumed.stdout
            assert {path.name: path.read_bytes() for path in snapshot.iterdir()} == expected


def check(root):
    env = root / ".env"
    run(root, error="metadata unavailable")
    assert not env.exists()

    seed(root)
    warnings = run(root).stderr
    assert "Symfony 7.4 has reached end of life" not in warnings
    assert "MariaDB 11.8" not in warnings
    fresh = env.read_text()
    assert "SYMFONY_VERSION=7.4\n" in fresh
    assert "PHP_VERSION=8.5\n" in fresh
    assert "MARIADB_VERSION=11.8.10\n" in fresh
    assert f"XDEBUG_SHA256={DIGEST}\n" in fresh
    check_storage_mount(root, "11.8.10")
    check_lifecycle_preview(root, fresh)
    check_aliases(root, fresh)
    check_upgrade_publication(root, fresh)
    env.write_text(re.sub(r"(?m)^MARIADB_STORAGE_BRANCH=.*\n", "", fresh))
    compose_services(root, error="Run ./setup to select MariaDB storage")
    env.write_text(fresh)
    run(root)
    assert env.read_text() == fresh

    warning = "Symfony 8.0 has reached end of life"
    assert warning in run(root, "--version", "8.0").stderr
    assert warning in run(root).stderr
    env.write_text(fresh)

    warning = "MariaDB 10.5 has reached community end of life"
    assert warning in run(root, "--mariadb", "10.5").stderr
    assert warning in run(root).stderr
    check_storage_mount(root, "10.5.29")
    (root / ".setup-cache/mariadb-maintenance.json").unlink()
    assert "MariaDB 10.5 community support status is unknown" in run(root).stderr
    check_storage_mount(root, "10.5.29")
    env.write_text(fresh)

    bom_project = "COMPOSE_PROJECT_NAME=existing-bom-project\n"
    pre_migration = "\ufeff" + bom_project + "SYMFONY_APP_DIR=site\n"
    env.write_text(pre_migration)
    run(root)
    migrated = env.read_text(encoding="utf-8-sig")
    assert migrated.startswith(bom_project)
    assert migrated.count("COMPOSE_PROJECT_NAME=") == 1
    assert "existing-bom-project.local" in compose_services(root)["nginx"]["networks"]["default"]["aliases"]
    migrated_bytes = env.read_bytes()
    run(root)
    assert env.read_bytes() == migrated_bytes
    env.write_text("\ufeff" + migrated)
    preview_bytes = env.read_bytes()
    preview = run(root, "upgrade", "--dry-run").stdout
    assert "Compose project: existing-bom-project" in preview
    assert env.read_bytes() == preview_bytes
    run(root, "--project-name", "renamed-bom-project")
    renamed = env.read_text(encoding="utf-8-sig")
    assert renamed.startswith("COMPOSE_PROJECT_NAME=renamed-bom-project\n")
    assert renamed.count("COMPOSE_PROJECT_NAME=") == 1
    env.write_text(fresh)

    for delimiter in ('"', "'"):
        quoted = (
            f"LOCAL.setting={delimiter}first escaped \\{delimiter}\n"
            "SYMFONY_APP_DIR=inside-quoted-value\n"
            f"last line{delimiter} # keep this comment\n"
        )
        env.write_text(fresh + quoted)
        run(root)
        assert env.read_text() == fresh + quoted
        assert compose_services(root)["php"]["environment"]["SYMFONY_APP_DIR"] == "project"
        run(root, "--app-dir", "quoted-override")
        assert quoted in env.read_text()
        assert compose_services(root)["php"]["environment"]["SYMFONY_APP_DIR"] == "quoted-override"
        env.write_text(fresh)

    matrix = json.loads(run(root, "--matrix").stdout)
    assert matrix == {"include": [
        {"symfony": "6.4", "php": "8.1"}, {"symfony": "6.4", "php": "8.5"},
        {"symfony": "7.4", "php": "8.2"}, {"symfony": "7.4", "php": "8.5"},
        {"symfony": "8.1", "php": "8.4"}, {"symfony": "8.1", "php": "8.5"},
    ]}
    for arguments, error in (
        (("--php", "8.6"), "no compatible stable Xdebug"),
        (("--version", "8", "--php", "8.1"), "requires PHP 8.4.0"),
        (("--app-dir", "../outside"), "safe relative path"),
        (("--project-name", "Wrong"), "Compose project name"),
        (("--php",), "expected one argument"),
    ):
        run(root, *arguments, error=error)
        assert env.read_text() == fresh

    original = (
        "# Preserve local settings\n"
        "SYMFONY_VERSION=6.4\nPHP_VERSION=8.1\nMARIADB_VERSION=11.8.9\n"
        'COMPOSE_PROJECT_NAME: custom\nMYSQL_DATABASE: "${COMPOSE_PROJECT_NAME}"\nSYMFONY_INSTALL_ON_START: 0\n'
        'DATABASE_URL="pdo-mysql://project:project@mysql:3306/custom?serverVersion=11.8.9-MariaDB&charset=utf8mb4"\n'
        "EXTRA_VALUE='$(touch executed)\nPHP_VERSION=9.9\n'\n"
    )
    env.write_text(original)
    data = root / "docker/data"
    legacy = data / "mysql"
    legacy.mkdir(parents=True)
    (legacy / "marker").write_text("legacy database")
    migration_warnings = run(root).stderr
    assert "PHP 8.1 has reached end of life" in migration_warnings
    assert "Symfony 6.4 has reached end of life" not in migration_warnings
    assert "docker/data/mysql stays separate from the selected storage docker/data/mariadb-11.8" in migration_warnings
    migrated = env.read_text()
    assert original in migrated
    assert "COMPOSER_VERSION=2.11.4\n" in migrated
    assert "PIE_VERSION=1.6.4\n" in migrated
    assert not (root / "executed").exists()
    check_storage_mount(root, "11.8.9")
    active = data / "mariadb-11.8"
    active.mkdir()
    (active / "marker").write_text("11.8 database")

    direct_edit = re.sub(r"(?m)^MARIADB_VERSION=.*$", "MARIADB_VERSION=11.8.10", migrated)
    direct_edit = direct_edit.replace("XDEBUG_VERSION=3.5.3", "XDEBUG_VERSION=3.6.0")
    direct_edit = direct_edit.replace(f"XDEBUG_SHA256={DIGEST}", "XDEBUG_SHA256=obsolete")
    env.write_text(direct_edit)
    run(root)
    repaired = env.read_text()
    assert "XDEBUG_VERSION=3.5.3\n" in repaired
    assert f"XDEBUG_SHA256={DIGEST}\n" in repaired
    assert "serverVersion=11.8.10-MariaDB" in repaired
    check_storage_mount(root, "11.8.10")
    run(root)
    assert env.read_text() == repaired

    custom_url = "sqlite:///%kernel.project_dir%/var/data.db"
    env.write_text(re.sub(r"(?m)^DATABASE_URL=.*$", f'DATABASE_URL="{custom_url}"', repaired))
    run(root, "--version", "8", "--php", "minimum", "--project-name", "next", "--app-dir", "app/site")
    updated = env.read_text()
    assert "SYMFONY_VERSION=8.1\nPHP_VERSION=8.4\n" in updated
    assert "SYMFONY_APP_DIR=app/site\n" in updated
    assert f'DATABASE_URL="{custom_url}"\n' in updated
    assert "MYSQL_DATABASE=custom\n" in updated
    assert "SYMFONY_INSTALL_ON_START: 0\n" in updated
    services = compose_services(root)
    assert services["mysql"]["environment"]["MYSQL_DATABASE"] == "custom"
    assert services["php"]["environment"]["SYMFONY_INSTALL_ON_START"] == "0"
    assert services["php"]["environment"]["DATABASE_URL"] == custom_url
    run(root)
    assert env.read_text() == updated

    credentials = (
        updated.replace("MYSQL_DATABASE=custom", "MYSQL_DATABASE: 'site/name'")
        .replace("MYSQL_USER=project", "MYSQL_USER: 'user@example.org'")
        .replace("MYSQL_PASSWORD=project", "MYSQL_PASSWORD: 'p@/ss:#$word'")
    )
    credentials = re.sub(r"(?m)^DATABASE_URL=.*\n", "", credentials)
    credentials = credentials.replace("MARIADB_VERSION=11.8.10", "MARIADB_VERSION: 11.8.9")
    env.write_text(credentials)
    run(root)
    url = "pdo-mysql://user%40example.org:p%40%2Fss%3A%23%24word@mysql:3306/site%2Fname"
    services = compose_services(root)
    assert services["mysql"]["environment"]["MYSQL_PASSWORD"].replace("$$", "$") == "p@/ss:#$word"
    assert services["php"]["environment"]["DATABASE_URL"] == f"{url}?serverVersion=11.8.9-MariaDB&charset=utf8mb4"
    env.write_text(env.read_text().replace("MARIADB_VERSION: 11.8.9", "MARIADB_VERSION: 11.8.10"))
    run(root)
    assert compose_services(root)["php"]["environment"]["DATABASE_URL"] == f"{url}?serverVersion=11.8.10-MariaDB&charset=utf8mb4"
    refreshed = env.read_text()
    run(root)
    assert env.read_text() == refreshed

    unresolved = credentials.replace("'p@/ss:#$word'", "${MISSING_PASSWORD}")
    env.write_text(unresolved)
    run(root, error="supply an explicit DATABASE_URL")
    assert env.read_text() == unresolved
    env.write_text(updated)

    switched = run(root, "--mariadb", "11.4")
    assert "docker/data/mariadb-11.8 stays separate from the selected storage docker/data/mariadb-11.4" in switched.stderr
    check_storage_mount(root, "11.4.10")
    alternate = data / "mariadb-11.4"
    alternate.mkdir()
    (alternate / "marker").write_text("11.4 database")
    env.write_text(env.read_text().replace("MARIADB_VERSION=11.4.10", "MARIADB_VERSION=11.8.10"))
    stale_mysql = mysql_service(root)
    entrypoint = [argument.replace("$$", "$") for argument in stale_mysql["entrypoint"]]
    result = subprocess.run(entrypoint, env=stale_mysql["environment"], text=True, capture_output=True, check=False)
    assert result.returncode == 1 and "Run ./setup before starting MariaDB" in result.stderr, result.stderr
    returned = run(root)
    assert "docker/data/mariadb-11.4 stays separate from the selected storage docker/data/mariadb-11.8" in returned.stderr
    check_storage_mount(root, "11.8.10")

    stale = root / ".setup-cache/symfony.json"
    stale_feed = json.loads(stale.read_text())
    stale_feed["time"] = 0
    stale.write_text(json.dumps(stale_feed))
    run(root, "--mariadb", "11.4")
    reset_warnings = run(root, "--force").stderr
    assert "using stale symfony metadata" in reset_warnings
    assert "docker/data/mariadb-11.4 stays separate from the selected storage docker/data/mariadb-11.8" in reset_warnings
    reset = env.read_text()
    assert reset == fresh
    check_storage_mount(root, "11.8.10")
    assert (legacy / "marker").read_text() == "legacy database"
    assert (active / "marker").read_text() == "11.8 database"
    assert (alternate / "marker").read_text() == "11.4 database"


def check_metadata_retry():
    url = "https://example.org/metadata"
    busy = HTTPError(url, 503, "Backend.max_conn reached", {}, None)
    with patch.object(resolve, "urlopen", side_effect=[busy, BytesIO(b"ok")]) as request:
        assert resolve.download(url) == "ok"
        assert request.call_count == 2


if __name__ == "__main__":
    check_metadata_retry()
    prerequisite = subprocess.run([ROOT / "docker/setup/check-compose.sh"], cwd=ROOT)
    if prerequisite.returncode:
        sys.exit(prerequisite.returncode)
    # The caller may select an existing ignored scratch parent for local checks.
    with tempfile.TemporaryDirectory(prefix="setup-check-") as fixture:
        root = Path(fixture)
        for name in ("setup", ".env.dist", "docker-compose.yml", "docker/setup/resolve.py",
                     "docker/setup/check-compose.sh", "docker/tests/run.py"):
            destination = root / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / name, destination)
        check_compose_prerequisite(root)
        check_runner_cache()
        check(root)
    print("Setup regression checks passed")
