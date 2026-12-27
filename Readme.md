# Simple Docker Symfony environment

Run a local Symfony application with PHP-FPM, nginx and MariaDB.

## Requirements

- Docker with access to its daemon and the Docker Compose v5 CLI plugin.
- Internet access for release metadata, container images, build tools and Symfony packages on the first installation.

Setup runs its resolver in a pinned Docker image. Host PHP and Composer are optional.

## Quick start

```sh
./setup install
```

Review the proposed configuration and confirm to build the images, start the services and initialize Symfony in the selected directory. Use `--non-interactive` to apply the plan without a prompt or terminal color.

Lifecycle commands use the wrapper's `docker-compose.yml`. They reject custom `COMPOSE_FILE` selections and any default discovery that would use a different base file or load an override. To explicitly select the wrapper file in `.env`, use `COMPOSE_FILE=docker-compose.yml`. For a custom stack, use configuration-only setup and manage Compose separately.

The app directory defaults to `project/`. Open [HTTP localhost](http://localhost:8880/) or [HTTPS localhost](https://localhost:8843/). HTTPS uses a local self-signed certificate. MariaDB is available on host port `33006` by default and to the app at `mysql:3306`.

To generate configuration and manage Compose separately:

```sh
./setup --version 7 --php latest --app-dir apps/site --project-name my-site
docker compose up -d --build --wait --wait-timeout 240
```

Stop the environment with `docker compose down`. Application files and database directories remain on disk.

## Setup and version selection

Run `./setup help` for command usage. Configuration-only setup writes the ignored local `.env`. The committed `.env.dist` provides defaults.

| Option | Selection |
| --- | --- |
| `--version` | `lts` (default), `latest`, a Symfony major such as `7`, or a branch such as `6.4`. A major selects its highest released stable branch. |
| `--php` | `latest` (default), `minimum`, or a branch such as `8.4`. Eligible branches need a published stable FPM image and stable build tools compatible with that PHP and Symfony selection. |
| `--mariadb` | A major.minor branch or exact patch. A branch selects its latest available stable patch. The default branch is `11.8`. |
| `--app-dir` | A safe relative directory inside the wrapper. |
| `--project-name` | A Compose name beginning with a lowercase letter or digit and containing lowercase letters, digits, dashes or underscores. |
| `--force` | Reset settings from `.env.dist` for configuration-only setup or install. Pass explicit selections to keep overrides you still need. |
| `--offline` | Resolve using validated metadata already cached in `.setup-cache/` and the locally available resolver image. Builds and package installation may still need network access. |
| `--matrix` | Print JSON with the eligible minimum and latest PHP branches for each covered maintained Symfony branch. Combine with `--offline` to use the local cache. |

Setup warns when it uses stale metadata, selects an end-of-life PHP or Symfony branch, or selects a MariaDB branch past community maintenance. MariaDB selections also warn when their community support status is unknown. An unavailable or incompatible selection stops configuration publication. Use online setup to populate missing metadata before resolving offline.

On an existing installation, run `./setup` without `--force` before the first build with the updated wrapper. Run it again after editing version settings in `.env`. Setup retains local settings written with either `=` or `:`, fills missing settings and resolves dependent tool pins and checksums together. It builds a missing `DATABASE_URL` from the local database name, user and password. Supply an explicit URL if setup cannot resolve those values. Setup refreshes the MariaDB `serverVersion` in wrapper-generated URLs that match the configured database settings. Custom URLs are preserved and may need a manual edit. If retained PHP and Symfony choices conflict, supply a compatible selection explicitly.

The project name and application directory can combine literal text with one or more `$NAME` or `${NAME}` references to earlier literal assignments in `.env`. Use an unquoted or double-quoted value, such as `APP_GROUP=apps` followed by `SYMFONY_APP_DIR="${APP_GROUP}/site"`. Setup validates the expanded identity and preserves the expression on reruns unless you override that setting or reset the configuration.

If `.env` changes while setup prepares a configuration, publication stops. Review the saved file and retry. Uncommon `.env` syntax outside the cases covered by wrapper tests may fail during setup.

## Bootstrap and recovery

Normal PHP startup creates Symfony when automatic installation is enabled and the selected directory is absent or empty. If `composer.json` exists and the autoloader is missing from the configured Composer vendor directory, startup requires a readable `composer.lock` containing a JSON `packages` array and installs the locked dependencies in place. The vendor directory must be inside the selected app. If Composer metadata records missing package directories, startup requires a matching `composer.lock` before repairing the packages. Repair preserves a recorded Composer `--no-dev` installation. Restore a matching lockfile or repair the application dependencies yourself before retrying.

Startup reuses complete dependency installations even without a lockfile. Both reuse and repair check the selected dependencies against the container's PHP and extensions as the project user with Composer plugins and scripts disabled. Occupied non-app directories cause initialization to fail. Inspect the startup error and restore the app or choose an empty directory before retrying.

Set `SYMFONY_INSTALL_ON_START=0` in `.env` to start PHP-FPM without automatically changing the app directory. With the PHP service running, `./install` scaffolds Symfony into an empty selected directory and forwards additional Symfony CLI arguments. Explicit `./setup install` initializes or repairs the app even when automatic startup installation is disabled and preserves that preference.

Run app tools in the PHP container:

```sh
./composer install
./console cache:clear
./symfony check:requirements
```

## Environment upgrades

```sh
./setup check
./setup upgrade --dry-run
./setup upgrade
```

`check` reports the proposed versions and separately lists newer compatible PHP branches and Symfony scaffold releases. Both previews show pending runtime checks and potential database storage changes. Previews and declined confirmations leave the local configuration and services intact. Metadata may be refreshed in the cache.

Upgrade retains the project name, app directory, Symfony scaffold branch and PHP branch by default. It refreshes eligible stable tool releases and the MariaDB patch within the current branch. Supply explicit version options to select another branch. After confirmation, upgrade validates Compose and builds candidate images. Online upgrades request fresh base images. With `--offline`, builds use the existing Docker pull behavior. Upgrade checks the app's installed Composer packages against candidate PHP and extensions, or checks locked packages if the autoloader is missing. Restore missing package directories or metadata and correct incompatible PHP or package requirements before retrying.

After validation succeeds, setup applies the new configuration, waits for the services to become healthy and sends a fresh request through nginx to PHP-FPM. The request uses the FPM pool's ping endpoint and works independently of application routes. If activation fails, inspect `docker compose ps --all` and `docker compose logs`, correct the reported problem and retry the same command. An activation failure can occur after the new configuration has been saved.

Symfony application upgrades and dependency updates are performed by the developer. A version option selects the version used for new scaffolds. Follow the application's upgrade process to change its dependencies and code.

## MariaDB data

MariaDB releases past community maintenance may fail to start or pass readiness checks if the wrapper has not been tested with those releases.

The database uses `docker/data/mariadb-<major.minor>/`, for example `docker/data/mariadb-11.8/`. Patch updates reuse the directory. Switching branches selects a separate directory. Selecting the prior branch again reuses its database. Changing the Compose project name preserves the configured database name. Fresh setup and `--force` derive the default database name from the selected project name.

Setup warns when it finds the legacy `docker/data/mysql/` directory or data for other branches. Those directories remain separate even on a configuration reset. For deliberate transfer, start the source data with its compatible MariaDB version, make a logical dump, initialize the destination branch, and import the dump there. For legacy storage, use the previous compatible wrapper configuration or a separate compatible database instance to export it.

## Xdebug

Start the IDE listener on port `9003` and trigger debugging with an `XDEBUG_TRIGGER` query parameter or cookie for HTTP, or an `XDEBUG_TRIGGER` environment variable for PHP CLI. Configure the IDE path mapping for the selected app under `/var/www/`. In `docker/config/php/override-php.ini`, set `xdebug.client_host` to the host address reachable by the container. Docker Desktop generally uses `host.docker.internal`. The shipped Linux setting is `172.17.0.1`. Restart PHP after editing the override.


## Wrapper tests

Use a local Docker daemon with Docker Compose v5, Python 3, Git, Bash, curl and GNU coreutils. The tests download release metadata, container images and Symfony dependencies as needed.

```sh
./docker/tests/run.py
./docker/tests/run.py 6.4 8.1
./docker/tests/run.py --matrix
```

The first command uses the default Symfony and PHP selections. The second accepts explicit Symfony and PHP branches, in that order. The matrix command resolves the same pairs as GitHub Actions, runs common validation once and attempts every pair even if an earlier one fails.

Each scenario copies current wrapper sources into a disposable fixture, starts a separate Compose project and uses automatically assigned loopback ports. The runner prints service diagnostics on failure and removes the fixture's containers, network, image tags and files before moving to the next scenario.
