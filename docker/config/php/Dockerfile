ARG PHP_VERSION
FROM php:${PHP_VERSION}-fpm

ARG PROJECT_USER_ID
ARG PROJECT_GROUP_ID

RUN groupadd -g "$PROJECT_GROUP_ID" project \
    && useradd -m -u "$PROJECT_USER_ID" -g "$PROJECT_GROUP_ID" project

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates git libicu-dev openssh-client unzip wget \
    && apt-get clean \
    && find /var/lib/apt/lists -type f -delete

RUN set -eu; \
    if ! php -r 'exit(extension_loaded("Zend OPcache") ? 0 : 1);'; then \
        docker-php-ext-install -j "$(nproc)" opcache; \
    fi; \
    docker-php-ext-install -j "$(nproc)" intl pdo_mysql

ARG COMPOSER_VERSION
ARG COMPOSER_SHA256
ARG XDEBUG_VERSION
ARG XDEBUG_SHA256
ARG PIE_VERSION
ARG PIE_SHA256
ARG SYMFONY_CLI_VERSION
ARG SYMFONY_CLI_SHA256_AMD64
ARG SYMFONY_CLI_SHA256_ARM64

# Build Xdebug from verified source with the target image's PHP toolchain.
RUN set -eu; \
    case "$(dpkg --print-architecture)" in \
        amd64) cli_arch=amd64; cli_sha256="$SYMFONY_CLI_SHA256_AMD64" ;; \
        arm64) cli_arch=arm64; cli_sha256="$SYMFONY_CLI_SHA256_ARM64" ;; \
        *) echo 'Symfony CLI requires an amd64 or arm64 PHP image.' >&2; exit 1 ;; \
    esac; \
    fetch_verified() { \
        if ! printf '%s\n' "$2" | grep -Eq '^[[:xdigit:]]{64}$'; then \
            echo "Invalid checksum for $3. Run ./setup to resolve build tool pins." >&2; \
            exit 1; \
        fi; \
        if ! wget -q -O "$3" "$1" || \
            ! printf '%s  %s\n' "$2" "$3" | sha256sum --check --strict; then \
            echo "Could not download and verify $3. Check your network and run ./setup to refresh build tool pins." >&2; \
            exit 1; \
        fi; \
    }; \
    work_dir=$(mktemp -d); \
    cd "$work_dir"; \
    fetch_verified "https://getcomposer.org/download/$COMPOSER_VERSION/composer.phar" \
        "$COMPOSER_SHA256" composer; \
    fetch_verified "https://github.com/php/pie/releases/download/$PIE_VERSION/pie.phar" \
        "$PIE_SHA256" pie; \
    fetch_verified "https://github.com/symfony-cli/symfony-cli/releases/download/v$SYMFONY_CLI_VERSION/symfony-cli_linux_$cli_arch.tar.gz" \
        "$cli_sha256" symfony.tar.gz; \
    fetch_verified "https://xdebug.org/files/xdebug-$XDEBUG_VERSION.tgz" \
        "$XDEBUG_SHA256" xdebug.tgz; \
    tar -xzf symfony.tar.gz symfony; \
    install -m 0755 composer pie symfony /usr/local/bin/; \
    composer_info=$(composer --version --no-ansi); \
    pie_info=$(pie --version --no-ansi); \
    symfony_info=$(symfony version); \
    test "$(printf '%s\n' "$composer_info" | awk '/^Composer version / {print $3}')" = "$COMPOSER_VERSION"; \
    test "$(printf '%s\n' "$pie_info" | awk '/\(PIE\) / {print $NF}')" = "$PIE_VERSION"; \
    test "$(printf '%s\n' "$symfony_info" | awk '/^Symfony CLI version / {print $4}')" = "$SYMFONY_CLI_VERSION"; \
    mkdir xdebug; \
    tar -xzf xdebug.tgz --strip-components=1 -C xdebug; \
    cd xdebug; \
    phpize; \
    ./configure --enable-xdebug || { echo 'Xdebug configuration failed. Run ./setup to resolve build tool pins.' >&2; exit 1; }; \
    make -j "$(nproc)"; \
    make install; \
    docker-php-ext-enable xdebug; \
    php -r 'exit(phpversion("xdebug") === $argv[1] ? 0 : 1);' "$XDEBUG_VERSION"; \
    cd /; \
    find "$work_dir" -depth -delete

COPY entrypoint.sh /usr/local/bin/project-entrypoint
RUN chmod +x /usr/local/bin/project-entrypoint

USER project
RUN git config --global user.email "dev@project.local"
RUN git config --global user.name "Project Dev"

ENTRYPOINT ["project-entrypoint"]
CMD ["php-fpm"]
