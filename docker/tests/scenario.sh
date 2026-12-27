#!/bin/bash
set -euo pipefail

project=$1
scratch=$2
shift 2
app_dir=apps/ci-site
mysql_image=

if [[ ! $project =~ ^wrapper-test-[[:xdigit:]]{16}$ || ${PWD%/*}/scratch != "$scratch" ||
      ${PWD##*/} != wrapper || ! -d $scratch || -e .env ]]; then
    printf 'Run scenario.sh through docker/tests/run.py.\n' >&2
    exit 2
fi

compose() {
    docker compose --ansi never "$@"
}

cleanup() {
    local result=$? cleanup_failed=0 holders images tag
    trap '' HUP INT TERM
    if (( result )); then
        printf '%s (%s) failed during %s.\n' "${selection:-Scenario}" "$project" "${current_step:-initialization}" >&2
        if [[ -f .env ]]; then
            compose ps --all || :
            compose logs --no-color || :
        fi
    fi

    if [[ -f .env ]]; then
        if holders=$(docker ps --all --quiet --filter "label=wrapper-test-holder=$project"); then
            if [[ -n $holders ]]; then
                mapfile -t holder_ids <<< "$holders"
                docker rm --force "${holder_ids[@]}" >/dev/null || cleanup_failed=1
            fi
        else
            cleanup_failed=1
        fi
        compose down --remove-orphans || cleanup_failed=1
        for tag in "$project-php" "$project-nginx" "$project-bad-checksum-php"; do
            if images=$(docker image ls --quiet "$tag"); then
                if [[ -n $images ]]; then
                    docker image rm "$tag" >/dev/null || cleanup_failed=1
                fi
            else
                cleanup_failed=1
            fi
        done
        # MariaDB creates files owned by the database user on the disposable bind mount.
        if [[ -n $mysql_image ]] && compgen -G "docker/data/mariadb-*" >/dev/null; then
            docker run --rm --pull=never --network none --user 0 --entrypoint find \
                --mount "type=bind,src=$PWD/docker/data,dst=/fixture" "$mysql_image" \
                /fixture -mindepth 1 -delete || cleanup_failed=1
        fi
    fi
    if (( cleanup_failed )); then
        printf 'Cleanup failed for project %s in %s.\n' "$project" "$PWD" >&2
        exit 1
    fi
    exit "$result"
}
trap cleanup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

step() {
    current_step=$1
    printf '\n%s\n' "$current_step"
}

php_address() {
    docker inspect --format '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$1"
}

http_status() {
    local endpoint
    endpoint=$(compose port nginx 80) || return
    curl --silent --show-error --max-time "$1" --output "$scratch/wrapper-http-body" \
        --write-out '%{http_code}' "http://$endpoint/_ci/wrapper"
}

assert_http() {
    test "$1" = 200
    cmp "$scratch/wrapper-http-expected" "$scratch/wrapper-http-body"
}

ensure_app() {
    compose run --rm --no-deps -T --entrypoint project-entrypoint php ensure-app
}

step 'Resolve configuration and validate Compose'
setup_options=()
selection="Default Symfony and PHP selections"
if (( $# )); then
    setup_options=(--version "$1" --php "$2")
    selection="Symfony $1 / PHP $2"
fi
./setup "${setup_options[@]}" --app-dir "$app_dir" --project-name "$project"
if [[ ${1:-} = 6.4 && ${2:-} = 8.1 ]]; then
    printf '\nCOMPOSE_COMPATIBILITY=1\n' >> .env
fi
compose config --quiet
compose config --format json | python3 -c '
import json, subprocess, sys
from pathlib import Path
services = json.load(sys.stdin)["services"]
expected_environment = {
    "php": {"SYMFONY_APP_DIR", "SYMFONY_VERSION", "SYMFONY_INSTALL_ON_START",
            "PHP_IDE_CONFIG", "APP_ENV", "DATABASE_URL"},
    "nginx": {"PROJECT_DOMAINS", "SYMFONY_APP_DIR", "SSL_CERT_PUBLIC", "SSL_CERT_PRIVATE"},
    "mysql": {"MARIADB_VERSION", "MARIADB_STORAGE_BRANCH", "MYSQL_DATABASE", "MYSQL_USER",
              "MYSQL_PASSWORD", "MYSQL_ROOT_PASSWORD", "MYSQL_ALLOW_EMPTY_PASSWORD",
              "MYSQL_RANDOM_ROOT_PASSWORD"},
}
for service, expected in expected_environment.items():
    assert services[service]["environment"].keys() == expected, service
for service, targets in {"nginx": {80, 443}, "mysql": {3306}}.items():
    ports = services[service]["ports"]
    assert {port["target"] for port in ports} == targets
    assert all(port["host_ip"] == "127.0.0.1" and port.get("published", "0") == "0"
               for port in ports), service
nginx = services["nginx"]
app = Path(sys.argv[1])
root = Path.cwd()
assert nginx["read_only"]
assert set(nginx["tmpfs"]) == {"/etc/nginx/conf.d", "/var/cache/nginx", "/run"}
assert {(v["type"], v["source"], v["target"], v.get("read_only")) for v in nginx["volumes"]} == {
    ("bind", str(root / "docker/config/nginx/templates"), "/etc/nginx/templates", True),
    ("bind", str(root / app), str(Path("/var/www") / app), True),
}
for service, field in (("nginx", "healthcheck"), ("mysql", "entrypoint"), ("mysql", "healthcheck")):
    command = services[service][field]
    if field == "healthcheck":
        command = command["test"][1:]
    subprocess.run([command[0], "-n"], input=command[2].replace("$$", "$"),
                   text=True, check=True)
' "$app_dir"

step 'Start legacy MariaDB releases and query their initialized databases'
for legacy_version in 10.3.32 10.3.39; do
    mysql_image="mariadb:$legacy_version"
    MARIADB_VERSION=$legacy_version MARIADB_STORAGE_BRANCH=10.3 \
        compose up --detach --wait --wait-timeout 120 mysql
    if [[ $legacy_version = 10.3.32 ]]; then
        compose exec -T mysql sh -ec '! command -v healthcheck.sh'
    fi
    result=$(compose exec -T mysql sh -ec '
        MYSQL_PWD="$MYSQL_PASSWORD" mysql --protocol=tcp --host=127.0.0.1 \
            --user="$MYSQL_USER" --database="$MYSQL_DATABASE" --skip-column-names -e "SELECT 1"
    ')
    test "$result" = 1
    compose rm --stop --force mysql
done

step 'Install and wait for healthy services'
./setup install --non-interactive
for endpoint in "$(compose port nginx 80)" "$(compose port nginx 443)" "$(compose port mysql 3306)"; do
    [[ $endpoint =~ ^127\.0\.0\.1:[1-9][0-9]*$ ]]
done
for service in php nginx; do
    container=$(compose ps -q "$service")
    test "$(docker inspect --format '{{.Config.Image}}' "$container")" = "$project-$service"
    test "$(docker inspect --format '{{.Image}}' "$container")" = \
        "$(docker image inspect --format '{{.Id}}' "$project-$service")"
done

step 'Reject a mismatched Composer download checksum'
build_file="$scratch/wrapper-bad-checksum.yml"
cat > "$build_file" <<YAML
services:
    php:
        image: ${project}-bad-checksum-php
YAML
if compose -f docker-compose.yml -f "$build_file" --progress plain build \
    --build-arg "COMPOSER_SHA256=$(printf '%064d' 0)" php \
    > "$scratch/wrapper-bad-checksum.log" 2>&1; then
    cat "$scratch/wrapper-bad-checksum.log"
    exit 1
fi
cat "$scratch/wrapper-bad-checksum.log"
grep -F 'composer: FAILED' "$scratch/wrapper-bad-checksum.log"

step 'Verify Symfony and FPM'
test -f "$app_dir/bin/console"
./composer check-platform-reqs --no-interaction
compose exec -T -u project php sh -ec 'exec "$SYMFONY_APP_DIR/bin/console" about'
compose exec -T php php -r '
$uid = posix_getpwnam("project")["uid"];
foreach (glob("/proc/[0-9]*/cmdline") as $path) {
    if (!str_starts_with(@file_get_contents($path) ?: "", "php-fpm: pool ")) {
        continue;
    }
    preg_match("/^Uid:\s+\d+\s+(\d+)/m", file_get_contents(dirname($path)."/status"), $match);
    if ((int) ($match[1] ?? 0) === $uid) {
        exit(0);
    }
}
exit(1);'

step 'Verify Symfony over HTTP'
cat > "$app_dir/config/routes/wrapper_ci.yaml" <<'ROUTE'
wrapper_ci:
    path: /_ci/wrapper
    controller: App\Controller\WrapperCiController
ROUTE
mkdir -p "$app_dir/src/Controller"
cat > "$app_dir/src/Controller/WrapperCiController.php" <<'PHP'
<?php
namespace App\Controller;

use Symfony\Bundle\FrameworkBundle\Controller\AbstractController;
use Symfony\Component\HttpFoundation\Response;

final class WrapperCiController extends AbstractController
{
    public function __invoke(): Response
    {
        return new Response('Symfony wrapper CI application');
    }
}
PHP
compose exec -T -u project php php -l \
    "$app_dir/src/Controller/WrapperCiController.php"
status=$(http_status 15)
printf 'Symfony wrapper CI application' > "$scratch/wrapper-http-expected"
assert_http "$status"

step 'Verify HTTP after direct PHP replacement'
previous_address=$(php_address "$(compose ps -q php)")
nginx=$(compose ps -q nginx)
test -n "$previous_address"
compose stop php
compose rm --force php
# Allocate another endpoint before starting PHP so its old address is not reused.
address_holder=$(docker run --detach --label "wrapper-test-holder=$project" --network "${project}_default" \
    --entrypoint sleep "$project-php" 300)
compose up -d --no-deps --no-build --wait --wait-timeout 240 php
current_address=$(php_address "$(compose ps -q php)")
test -n "$current_address"
test "$previous_address" != "$current_address"
for attempt in {1..10}; do
    status=$(http_status 5) || status=
    if [ "$status" = 200 ]; then
        break
    fi
    sleep 1
done
assert_http "$status"
test "$nginx" = "$(compose ps -q nginx)"
docker rm --force "$address_holder" >/dev/null

step 'Verify that Xdebug connects only when triggered'
compose exec -T -u project php env -u XDEBUG_TRIGGER XDEBUG_MODE=off php <<'PHP'
<?php
$listener = stream_socket_server('tcp://127.0.0.1:0');
if ($listener === false) {
    exit(1);
}
$address = stream_socket_get_name($listener, false);
$port = substr(strrchr($address, ':'), 1);
$command = [PHP_BINARY, '-d', 'xdebug.client_host=127.0.0.1',
            '-d', "xdebug.client_port=$port", '-r', 'exit(0);'];
$descriptors = [
    ['file', '/dev/null', 'r'],
    fopen('php://stdout', 'w'),
    fopen('php://stderr', 'w'),
];
foreach ([false, true] as $triggered) {
    $environment = ['XDEBUG_MODE' => 'debug'] + ($triggered ? ['XDEBUG_TRIGGER' => '1'] : []);
    $process = proc_open($command, $descriptors, $pipes, null, $environment);
    if ($process === false) {
        exit(1);
    }
    $connection = @stream_socket_accept($listener, 3);
    if ($connection !== false) {
        fclose($connection);
    }
    if (proc_close($process) !== 0 || ($connection !== false) !== $triggered) {
        file_put_contents('php://stderr', "Unexpected Xdebug connection behavior.\n");
        exit(1);
    }
}
PHP

step 'Check lifecycle previews, repeat installation and upgrade'
cp .env "$scratch/wrapper-env"
./setup check --non-interactive
./setup upgrade --dry-run --non-interactive
cmp .env "$scratch/wrapper-env"

sha256sum "$app_dir/composer.json" "$app_dir/composer.lock" \
    > "$scratch/wrapper-app"
./setup install --non-interactive
cat > "$scratch/wrapper-php-override.yml" <<'YAML'
services:
    php:
        hostname: pre-upgrade-php
YAML
compose -f docker-compose.yml -f "$scratch/wrapper-php-override.yml" \
    up -d --no-deps --no-build --wait --wait-timeout 240 php
previous_php=$(compose ps -q php)
test "$(docker inspect --format '{{.Config.Hostname}}' "$previous_php")" = pre-upgrade-php
previous_address=$(php_address "$previous_php")
test -n "$previous_address"
# Keep the old address allocated while Compose replaces the PHP container.
network="${project}_default"
docker network disconnect "$network" "$previous_php"
address_holders=()
for attempt in {1..8}; do
    holder=$(docker run --detach --label "wrapper-test-holder=$project" --network "$network" --entrypoint sleep "$project-php" 600)
    address_holders+=("$holder")
    held_address=$(php_address "$holder")
    if [ "$held_address" = "$previous_address" ]; then
        break
    fi
done
test "$held_address" = "$previous_address"
package="$app_dir/vendor/symfony/console"
mkdir -p ci-local-packages
mv "$package" ci-local-packages/console
ln -s "$(realpath --relative-to="$(dirname "$package")" ci-local-packages/console)" "$package"
./setup upgrade --non-interactive
test -L "$package"
unlink "$package"
mv ci-local-packages/console "$package"
rmdir ci-local-packages
for service in php nginx; do
    container=$(compose ps -q "$service")
    test "$(docker inspect --format '{{.Image}}' "$container")" = \
        "$(docker image inspect --format '{{.Id}}' "$project-$service")"
done
current_php=$(compose ps -q php)
test -n "$current_php"
test "$previous_php" != "$current_php"
test "$(docker inspect --format '{{.Config.Hostname}}' "$current_php")" = php
current_address=$(php_address "$current_php")
test -n "$current_address"
test "$previous_address" != "$current_address"
status=$(http_status 15)
assert_http "$status"
sha256sum --check "$scratch/wrapper-app"
docker rm --force "${address_holders[@]}" >/dev/null

step 'Require a lockfile for repair and reuse complete dependencies'
cp "$app_dir/composer.json" "$scratch/wrapper-manifest"
mv "$app_dir/composer.lock" "$scratch/wrapper-lock"
ensure_app
mv "$app_dir/vendor" "$scratch/wrapper-unlocked-vendor"
if ensure_app > "$scratch/wrapper-unlocked" 2>&1; then
    cat "$scratch/wrapper-unlocked"
    exit 1
fi
grep -F 'Restore composer.lock before repairing dependencies' "$scratch/wrapper-unlocked"
test ! -e "$app_dir/vendor"
test ! -e "$app_dir/composer.lock"
cmp "$scratch/wrapper-manifest" "$app_dir/composer.json"

printf '{}\n' > "$scratch/wrapper-invalid-lock"
cp "$scratch/wrapper-invalid-lock" "$app_dir/composer.lock"
if ensure_app > "$scratch/wrapper-invalid-lock-repair" 2>&1; then
    cat "$scratch/wrapper-invalid-lock-repair"
    exit 1
fi
grep -F 'Restore composer.lock before repairing dependencies' "$scratch/wrapper-invalid-lock-repair"
test ! -e "$app_dir/vendor"
cmp "$scratch/wrapper-manifest" "$app_dir/composer.json"
cmp "$scratch/wrapper-invalid-lock" "$app_dir/composer.lock"
mv "$scratch/wrapper-unlocked-vendor" "$app_dir/vendor"
mv "$scratch/wrapper-lock" "$app_dir/composer.lock"

step 'Use the configured Composer vendor directory'
./composer config vendor-dir deps
sed -i -e 's|/vendor/|/deps/|g' -e "s|/vendor'|/deps'|g" \
    "$app_dir/bin/console" "$app_dir/public/index.php"
mv "$app_dir/vendor" "$app_dir/deps"
sha256sum "$app_dir/composer.json" "$app_dir/composer.lock" \
    > "$scratch/wrapper-app"
compose run --rm --no-deps -T --entrypoint project-entrypoint php ensure-app
test ! -e "$app_dir/vendor"
./console about

step 'Reject incompatible installed packages before activation'
installed="$app_dir/deps/composer/installed.json"
cp "$installed" "$scratch/wrapper-installed"
python3 - "$installed" <<'PYTHON'
import json
import pathlib
import sys

path = pathlib.Path(sys.argv[1])
installed = json.loads(path.read_text())
installed["packages"][0].setdefault("require", {})["php"] = ">=99.0"
path.write_text(json.dumps(installed))
PYTHON
snapshot() {
    compose ps --all --quiet
    docker image inspect --format '{{.Id}}' "$project-php" "$project-nginx"
    sha256sum .env "$app_dir/composer.lock" "$installed"
}
snapshot > "$scratch/wrapper-before"
if ./setup upgrade --non-interactive > "$scratch/wrapper-upgrade" 2>&1; then
    cat "$scratch/wrapper-upgrade"
    exit 1
fi
cat "$scratch/wrapper-upgrade"
grep -F 'The installed Composer dependencies could not be verified' "$scratch/wrapper-upgrade"
snapshot > "$scratch/wrapper-after"
cmp "$scratch/wrapper-before" "$scratch/wrapper-after"
for attempt in 1 2; do
    if compose run --rm --no-deps -T --entrypoint project-entrypoint php ensure-app \
        > "$scratch/wrapper-incompatible" 2>&1; then
        cat "$scratch/wrapper-incompatible"
        exit 1
    fi
    grep -F 'Composer platform requirements failed' "$scratch/wrapper-incompatible"
done
cp "$scratch/wrapper-installed" "$installed"
compose run --rm --no-deps -T --entrypoint project-entrypoint php ensure-app

step 'Repair missing dependencies on startup'
test -f "$app_dir/deps/autoload.php"
mv "$app_dir/deps" "$scratch/wrapper-vendor"
compose stop php nginx
compose up -d --wait --wait-timeout 240
test -f "$app_dir/deps/autoload.php"
sha256sum --check "$scratch/wrapper-app"

step 'Reject partial package loss on upgrade and repair on startup'
package="$app_dir/deps/symfony/console"
dev_package="$app_dir/deps/symfony/maker-bundle"
test -d "$dev_package"
sed -i 's/^APP_ENV=.*/APP_ENV=prod/' .env
compose run --rm --no-deps -T --user project --entrypoint composer php \
    --working-dir="$app_dir" install --no-dev --no-interaction
test ! -e "$dev_package"
installed="$app_dir/deps/composer/installed.json"
cp "$installed" "$scratch/wrapper-no-dev-installed"
test -d "$package"
mv "$package" "$scratch/wrapper-console-package"
test -f "$app_dir/deps/autoload.php"
test -f "$app_dir/deps/composer/installed.json"
cp .env "$scratch/wrapper-env"
previous_php=$(compose ps -q php)
if ./setup upgrade --non-interactive > "$scratch/wrapper-upgrade" 2>&1; then
    cat "$scratch/wrapper-upgrade"
    exit 1
fi
grep -F 'Repair missing Composer package directories before upgrading' "$scratch/wrapper-upgrade"
cmp .env "$scratch/wrapper-env"
test "$previous_php" = "$(compose ps -q php)"
test ! -e "$package"
compose stop php nginx
compose up -d --wait --wait-timeout 240
test -d "$package"
test ! -e "$dev_package"
python3 - "$scratch/wrapper-no-dev-installed" "$installed" <<'PYTHON'
import json
import pathlib
import sys

before, after = (json.loads(pathlib.Path(path).read_text()) for path in sys.argv[1:])
assert before["dev"] is after["dev"] is False
assert before["packages"] == after["packages"]
PYTHON
./console about
sha256sum --check "$scratch/wrapper-app"

step 'Preserve occupied directories and allow manual installation'
manual_dir=apps/manual-site
mkdir -p "$manual_dir"
printf 'keep this file\n' > "$manual_dir/marker"
./setup --app-dir "$manual_dir"
if ./setup install --non-interactive > "$scratch/wrapper-occupied" 2>&1; then
    cat "$scratch/wrapper-occupied"
    exit 1
fi
cat "$scratch/wrapper-occupied"
grep -F 'App directory is not empty' "$scratch/wrapper-occupied"
grep -Fx 'keep this file' "$manual_dir/marker"
rm "$manual_dir/marker"
sed -i 's/^SYMFONY_INSTALL_ON_START=1$/SYMFONY_INSTALL_ON_START=0/' .env
compose up -d --wait --wait-timeout 240
test ! -e "$manual_dir/composer.json"
./install
test -f "$manual_dir/bin/console"
./composer check-platform-reqs --no-interaction
