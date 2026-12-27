#!/bin/sh
set -eu

fail() {
    printf '%s\n' "$*" >&2
    exit 1
}

# The nginx bind can create an empty destination as root before PHP starts.
# Only the empty scaffold destination needs privileged preparation.
uid=$(id -u)
as_project() {
    if [ "$uid" = 0 ]; then
        HOME=/home/project USER=project LOGNAME=project \
            setpriv --reuid=project --regid=project --init-groups -- "$@"
    else
        "$@"
    fi
}

app_directory() {
    app_dir=./${SYMFONY_APP_DIR:?Run ./setup to configure the app directory}
    resolved=$(realpath -m -- "$app_dir")
    [ "$resolved" = "$(pwd -P)/${SYMFONY_APP_DIR}" ] ||
        fail "App directory must use real paths inside the wrapper: $app_dir"
}

scaffold() {
    if [ -e "$app_dir" ]; then
        [ -d "$app_dir" ] || fail "App path is not a directory: $app_dir"
        contents=$(find "$app_dir" -mindepth 1 -maxdepth 1 -print -quit)
        [ -z "$contents" ] || fail "App directory is not empty: $app_dir"
        if [ "$uid" = 0 ]; then
            chown -h -- project:project "$app_dir"
        fi
    else
        as_project mkdir -p -- "$app_dir"
    fi
    as_project symfony new "$app_dir" --webapp --version="${SYMFONY_VERSION:?Run ./setup to resolve Symfony}" "$@" ||
        fail "Symfony initialization failed in $app_dir"
}

composer_vendor_directory() {
    app_root=$(realpath -e -- "$app_dir") || fail "Cannot resolve app directory: $app_dir"
    configured_vendor=$(as_project composer --working-dir="$app_dir" --no-interaction \
        --no-plugins --no-scripts config --absolute vendor-dir) ||
        fail "Cannot read the configured Composer vendor directory in $app_dir"
    vendor_dir=$(realpath -m -- "$configured_vendor") ||
        fail "Cannot resolve the configured Composer vendor directory in $app_dir"
    case "$vendor_dir" in
        "$app_root"/*) ;;
        *) fail "Composer vendor directory must stay inside the application: $app_dir" ;;
    esac
}

composer_no_dev_option() {
    metadata="$vendor_dir/composer/installed.json"
    if [ -f "$metadata" ]; then
        as_project php -r '
            $data = json_decode(file_get_contents($argv[1]), true, flags: JSON_THROW_ON_ERROR);
            if (($data["dev"] ?? true) === false) {
                echo "--no-dev";
            }
        ' -- "$metadata"
    fi
}

check_platform() {
    [ -f "$vendor_dir/autoload.php" ] || fail "Composer autoloader is missing in $app_dir"
    no_dev=$(composer_no_dev_option) || fail "Invalid Composer package metadata in $app_dir"
    as_project composer --working-dir="$app_dir" --no-interaction --no-plugins --no-scripts \
        check-platform-reqs ${no_dev:+"$no_dev"} ||
        fail "Composer platform requirements failed in $app_dir"
}

composer_packages() {
    as_project php -r '
        $operation = $argv[1];
        $directory = $argv[2];
        $vendor = $argv[3];
        $metadata = "$vendor/composer/installed.json";
        try {
            $data = json_decode(file_get_contents($metadata), true, flags: JSON_THROW_ON_ERROR);
            $packages = $data["packages"] ?? $data;
            if (!is_array($packages) || !array_is_list($packages) || ($operation === "upgrade" && !$packages)) {
                throw new RuntimeException("Invalid installed package metadata.");
            }
            $present = array_filter($packages, static function (array $package) use ($metadata): bool {
                $path = $package["install-path"] ?? null;
                return $path === null || $path === "" || is_dir(dirname($metadata)."/".$path);
            });
            if (count($present) === count($packages)) {
                exit(0);
            }
            if ($operation !== "repair") {
                exit(2);
            }

            if (!is_file("$directory/composer.lock")) {
                throw new RuntimeException("Restore a matching composer.lock before repairing partial package loss.");
            }
            Phar::loadPhar("/usr/local/bin/composer", "composer.phar");
            require "phar://composer.phar/vendor/autoload.php";
            $lock = json_decode(file_get_contents("$directory/composer.lock"), true, flags: JSON_THROW_ON_ERROR);
            $manifest = file_get_contents("$directory/composer.json");
            $locked = array_column(array_merge($lock["packages"], $lock["packages-dev"]), null, "name");
            if (Composer\Package\Locker::getContentHash($manifest) !== ($lock["content-hash"] ?? null)) {
                throw new RuntimeException("Restore a matching composer.lock before repairing partial package loss.");
            }
            foreach ($packages as $package) {
                $expected = $locked[$package["name"]] ?? [];
                if (($package["version"] ?? null) !== ($expected["version"] ?? null)
                    || ($package["source"]["reference"] ?? null) !== ($expected["source"]["reference"] ?? null)
                    || ($package["dist"]["reference"] ?? null) !== ($expected["dist"]["reference"] ?? null)) {
                    throw new RuntimeException("Restore a matching composer.lock before repairing partial package loss.");
                }
            }

            // Composer schedules installs from its local metadata, so forget only missing packages.
            if (array_is_list($data)) {
                $data = array_values($present);
            } else {
                $data["packages"] = array_values($present);
            }
            $temporary = tempnam(dirname($metadata), "installed-");
            if ($temporary === false) {
                throw new RuntimeException("Could not prepare Composer package metadata for repair.");
            }
            try {
                if (file_put_contents($temporary, json_encode($data, JSON_THROW_ON_ERROR)) === false) {
                    throw new RuntimeException("Could not prepare Composer package metadata for repair.");
                }
                $autoload = "$vendor/autoload.php";
                // A startup interrupted after updating metadata must retry Composer install.
                if ((is_file($autoload) && !unlink($autoload)) || !rename($temporary, $metadata)) {
                    throw new RuntimeException("Could not prepare Composer package metadata for repair.");
                }
            } finally {
                if (is_file($temporary)) {
                    unlink($temporary);
                }
            }
        } catch (Throwable $error) {
            fwrite(STDERR, $error->getMessage().PHP_EOL);
            exit(1);
        }
    ' -- "$1" "$app_dir" "$vendor_dir"
}

if [ "${1:-}" = check-upgrade-platform ]; then
    app_dir=.
    composer_vendor_directory
    if [ -f "$vendor_dir/autoload.php" ]; then
        if composer_packages upgrade; then
            set --
        else
            result=$?
            if [ "$result" = 2 ]; then
                fail "Repair missing Composer package directories before upgrading."
            fi
            fail "Installed Composer package metadata is missing or invalid."
        fi
        evidence=installed
    else
        [ -f "$app_dir/composer.lock" ] ||
            fail "The application has no composer.lock. Lock its dependencies before upgrading."
        set -- --lock
        evidence=locked
    fi
    no_dev=$(composer_no_dev_option) || fail "Invalid Composer package metadata in $app_dir"
    as_project composer --no-interaction --no-plugins --no-scripts \
        check-platform-reqs "$@" ${no_dev:+"$no_dev"} ||
        fail "The $evidence Composer dependencies could not be verified against candidate PHP."
    exit 0
fi

if [ "${1:-}" = install ]; then
    shift
    app_directory
    scaffold "$@"
    composer_vendor_directory
    check_platform
    exit 0
fi

ensure_app() {
    app_directory
    if [ ! -f "$app_dir/composer.json" ]; then
        scaffold
        composer_vendor_directory
        check_platform
        return
    fi

    composer_vendor_directory
    if [ ! -f "$vendor_dir/autoload.php" ]; then
        if [ ! -f "$app_dir/composer.lock" ] || ! as_project php -r '
            $lock = json_decode(file_get_contents($argv[1]));
            exit(is_array($lock->packages ?? null) ? 0 : 1);
        ' -- "$app_dir/composer.lock"; then
            fail "Restore composer.lock before repairing dependencies in $app_dir. Repair dependencies manually if the lockfile is missing or invalid."
        fi
    fi
    if [ -f "$vendor_dir/composer/installed.json" ]; then
        composer_packages repair ||
            fail "Composer package repair failed in $app_dir. Restore the dependencies and retry."
    elif [ -f "$vendor_dir/autoload.php" ]; then
        fail "Composer package metadata is missing in $app_dir. Restore the dependencies and retry."
    fi
    if [ ! -f "$vendor_dir/autoload.php" ]; then
        no_dev=$(composer_no_dev_option) || fail "Invalid Composer package metadata in $app_dir"
        as_project composer --working-dir="$app_dir" install --no-interaction ${no_dev:+"$no_dev"} ||
            fail "Composer dependency installation failed in $app_dir"
        composer_packages verify ||
            fail "Composer package directories are still missing in $app_dir"
    fi
    check_platform
}

case ${1:-} in
    ensure-app)
        app_directory
        if [ -f "$app_dir/composer.json" ] && [ ! -f "$app_dir/bin/console" ]; then
            fail "Symfony console is missing in $app_dir. Restore the application before retrying."
        fi
        ensure_app
        [ -f "$app_dir/bin/console" ] || fail "Symfony console is missing in $app_dir"
        exit 0
        ;;
esac

if [ "${SYMFONY_INSTALL_ON_START:-0}" = 1 ]; then
    ensure_app
fi

# FPM opens the container logs as root before starting workers as project.
case ${1:-} in
    php-fpm|/usr/local/sbin/php-fpm|-*) exec docker-php-entrypoint "$@" ;;
esac
if [ "$uid" = 0 ]; then
    export HOME=/home/project USER=project LOGNAME=project
    exec setpriv --reuid=project --regid=project --init-groups -- docker-php-entrypoint "$@"
fi
exec docker-php-entrypoint "$@"
