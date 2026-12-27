# Repository Guidelines

## Project Structure & Module Organization

- Use the root-level setup and application helpers to manage the Docker-based Symfony environment.
- Use `.env.dist` as the setup defaults template.

- `docker/setup/` contains the version resolver.
- `docker/setup/check.py` exercises setup in an isolated fixture.
- `docker/config/php/` configures the PHP image, PHP-FPM, Xdebug, application bootstrap and the project user.
- `docker/config/nginx/` configures the nginx image and virtual host templates.
- Reserve `docker/config/mysql/` for MariaDB configuration.
- `docker/data/` and `docker/var/` hold local runtime files.

- Keep application source, assets, migrations and tests under `SYMFONY_APP_DIR` from `.env`, which defaults to `project/`.
- Check local configuration before running commands that can change the generated application or its services.

## Build, Test, and Development Commands

- `./setup install` previews, configures, builds and starts the stack and installs or repairs Symfony.
- Use `./setup install --non-interactive` for unattended installation.
- `./setup --version 7 --php latest` resolves versions and generates local configuration.
- Use `./setup help` for available selections.
- `docker compose up -d --build --wait --wait-timeout 240` builds and starts the configured services.
- `./install` scaffolds the selected directory from the running PHP container when the destination is empty.
- Use `./symfony check:requirements` to check Symfony requirements in the PHP container.
- Use `./composer install` to install dependencies in the selected application from the PHP container.
- Use `./console cache:clear` to clear the selected application cache from the PHP container.
- `./setup check` or `./setup upgrade --dry-run` previews environment upgrades.
- `./setup upgrade` applies an environment upgrade after validation.
- Manage Symfony application upgrades and dependency updates within the application.
- `docker compose down` stops the environment.

- Use `http://localhost:8880/` or `https://localhost:8843/` with the default ports.

## Coding Style & Naming Conventions

- Keep shell scripts small.
- Match each shell script to its declared interpreter.
- Keep shell entry points executable.
- Use four-space indentation for nested Compose keys.
- Follow Symfony and PSR-12 conventions in Symfony applications.
- Use PascalCase for Symfony application classes.
- Use camelCase for Symfony application methods and properties.
- Use fully qualified class names for Symfony service names.

## Testing Guidelines

- Validate Compose changes with `docker compose config --quiet` after setup.
- Run `./docker/tests/run.py` to exercise the wrapper with the default Symfony and PHP selections.
- Run `./docker/tests/run.py 6.4 8.1` to exercise a specific Symfony and PHP pair.
- Run `./docker/tests/run.py --matrix` to exercise all pairs resolved for CI.
- Run wrapper tests with a local Docker daemon, Docker Compose v5, Python 3, Git, Bash, curl, GNU coreutils and network access for downloads.
- Run wrapper integration checks through disposable fixtures with automatically assigned loopback ports.
- Run `./composer test` if the app defines that test script.
- Place Symfony PHPUnit tests in the selected application's `tests/` directory.
- Name Symfony PHPUnit tests with the `*Test.php` suffix.
- Run `./console doctrine:migrations:migrate --dry-run` before applying migrations when the app uses Doctrine Migrations.

## Commit & Pull Request Guidelines

- Use concise, imperative commit subjects.
- Scope each commit to one change.
- Use a subject scope when it clarifies the change.
- State the purpose in pull requests.
- List the affected services in pull requests.
- Describe changes to `.env.dist` in pull requests.
- Include verification steps in pull requests.
- Include pull request screenshots only for browser-visible changes.

## Security & Configuration Tips

- Keep local `.env` out of wrapper commits.
- Keep generated application files out of wrapper commits.
- Keep runtime files under `docker/data/` and `docker/var/` out of wrapper commits.
- Keep production secrets out of this development environment.
- Run `./setup` to migrate old configuration.
- Run `./setup` after directly editing version settings.
- Preserve existing settings on setup reruns.
- Use `--force` only for an intentional configuration reset.
- If setup reports a concurrent configuration edit, review the saved file and retry.
- After changing the project name, ports or database credentials, validate Compose.
- After changing the project name, ports or database credentials, exercise the relevant helpers.
- Use an explicit `XDEBUG_TRIGGER` to request Xdebug.
- Start an IDE listener before triggering Xdebug.
- MariaDB uses branch-specific storage under `docker/data/mariadb-<major.minor>/`.
- MariaDB patch upgrades reuse the branch directory.
- Branch switches keep previous storage and legacy `docker/data/mysql/` separate.
- Review setup warnings for existing inactive database directories.
- Select the compatible MariaDB branch again to reuse an earlier database.
- To transfer data deliberately, export a logical dump with the compatible source server.
- To transfer data deliberately, import the logical dump into the destination branch.
