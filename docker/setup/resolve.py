"""Resolve wrapper selections and publish Compose configuration."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from html import unescape
import json
import os
from pathlib import Path
import re
import stat
import sys
from tempfile import NamedTemporaryFile
from time import sleep
from urllib.error import HTTPError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import Request, urlopen

CACHE = Path(".setup-cache")
FRESHNESS = timedelta(days=1).total_seconds()
PHP_FLOOR = (8, 1)
SYMFONY_FLOOR = (6, 4)
VERSION = r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){0,2}"
DIGEST = r"[0-9a-f]{64}"
ASSIGNMENT = re.compile(r"^(?:[ \t]*export[ \t]+)?[ \t]*([\w.\[\]-]+)[ \t]*[=:][ \t]*(.*?)$")
LOCAL_REFERENCE = re.compile(r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Za-z_][A-Za-z0-9_]*))")
IMAGE_API = "https://hub.docker.com/v2/repositories/library/"
GITHUB = "https://api.github.com/repos/"
MARIADB_MAINTENANCE_URL = "https://mariadb.org/about/"


class SetupError(Exception):
    """An invalid selection or unavailable prerequisite."""


def warn(message):
    print(f"setup: warning: {message}", file=sys.stderr)


def version(value, parts=None):
    if not isinstance(value, str) or not re.fullmatch(VERSION, value):
        raise ValueError("Invalid version")
    numbers = tuple(map(int, value.split(".")))
    if parts is not None and len(numbers) != parts:
        raise ValueError("Unexpected version precision")
    return numbers


def configuration_snapshot(path):
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError:
        if path.is_symlink():
            raise SetupError(".env must not be a symbolic link") from None
        raise
    with os.fdopen(descriptor, "rb") as file:
        if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
            raise SetupError(".env must be a regular file")
        return file.read()


def atomic_write(path, contents, *, configuration=None):
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
        temporary = Path(file.name)
        try:
            file.write(contents)
            file.close()
            if path == Path(".env"):
                try:
                    current = configuration_snapshot(path)
                except (OSError, SetupError):
                    raise SetupError(".env changed during setup. Review it and retry.") from None
                if current != configuration:
                    raise SetupError(".env changed during setup. Review it and retry.")
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def download(url):
    request = Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "*/*"})
    for delay in (1, 2, None):
        try:
            with urlopen(request, timeout=12) as response:
                return response.read(8_000_001).decode()
        except HTTPError as error:
            error.close()
            if error.code != 503 or delay is None:
                raise
            sleep(delay)


def metadata(key, url, parse, offline):
    path = CACHE / f"{key}.json"
    cached = None
    try:
        record = json.loads(path.read_text())
        if record["url"] == url:
            cached = (float(record["time"]), parse(record["body"]))
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        pass

    now = datetime.now(timezone.utc).timestamp()
    if cached and 0 <= now - cached[0] < FRESHNESS:
        return cached[1]

    failure = "offline mode"
    if not offline:
        try:
            body = download(url)
            value = parse(body)
            atomic_write(path, json.dumps({"url": url, "time": now, "body": body}))
            return value
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as error:
            failure = str(error)
    if cached:
        warn(f"using stale {key} metadata ({failure})")
        return cached[1]
    raise SetupError(f"{key} metadata unavailable ({failure})")


def symfony_releases(body):
    feed = json.loads(body)
    latest = version(feed["latest_stable_version"], 2)
    maintained = set(feed["supported_versions"]) | set(feed["security_maintained_versions"])
    stable = {
        branch: version(requirement, 3)
        for branch, requirement in feed["min_php_requirements"].items()
        if SYMFONY_FLOOR <= version(branch, 2) <= latest
    }
    lts = ".".join(feed["symfony_versions"]["lts"].split(".")[:2])
    if lts not in stable or feed["latest_stable_version"] not in stable:
        raise ValueError("Missing stable Symfony branches")
    return lts, feed["latest_stable_version"], stable, maintained


def html_cells(row):
    return [
        unescape(re.sub(r"<[^>]+>", " ", cell)).strip()
        for cell in re.findall(r"<t[dh]\b[^>]*>(.*?)</t[dh]\s*>", row, flags=re.S)
    ]


def mariadb_maintenance(body):
    dates = {}
    for table in re.findall(r"<table\b[^>]*>(.*?)</table\s*>", body, flags=re.S):
        community_column = None
        for row in re.findall(r"<tr\b[^>]*>(.*?)</tr\s*>", table, flags=re.S):
            cells = [" ".join(cell.split()) for cell in html_cells(row)]
            if cells[:1] == ["Release"]:
                community_column = next(
                    (index for index, cell in enumerate(cells) if cell in {"Community", "Community EOL"}),
                    None,
                )
                continue
            if community_column is None or len(cells) <= community_column:
                continue
            try:
                version(cells[0], 2)
                dates[cells[0]] = datetime.strptime(cells[community_column], "%d %b %Y").date()
            except ValueError:
                continue
    if not dates:
        raise ValueError("Missing MariaDB community maintenance dates")
    return dates


def xdebug_compatibility(body):
    compatibility = {}
    columns = []
    for row in re.split(r"<tr\b", body)[1:]:
        cells = html_cells(row.split("</tr>", 1)[0])
        if row.startswith((" class='xdebugversion'", ' class="xdebugversion"')):
            columns = [version(cell, 2) for cell in cells]
        elif cells and re.fullmatch(r"PHP \d+\.\d+", cells[0]):
            php = version(cells[0].removeprefix("PHP "), 2)
            if len(cells) != len(columns) + 1:
                raise ValueError(f"Unexpected Xdebug compatibility table for {cells[0]} ({len(cells) - 1} cells, {len(columns)} columns)")
            compatibility[php] = {
                column for column, cell in zip(columns, cells[1:]) if "✔" in cell
            }
    if PHP_FLOOR not in compatibility:
        raise ValueError("Missing Xdebug compatibility rows")
    return compatibility


def xdebug_releases(body):
    releases = {
        version(number, 3): digest
        for digest, number in re.findall(
            rf"""title=["']SHA256:(?:&nbsp;|\s)*({DIGEST})["']\s+href=["']/files/xdebug-({VERSION})\.tgz["']""",
            body,
        )
        if number.count(".") == 2
    }
    if not releases:
        raise ValueError("Missing stable Xdebug source checksums")
    return releases


def composer_releases(body):
    releases = {
        version(item["version"], 3): item["min-php"]
        for item in json.loads(body)["stable"]
        if item["path"] == f"/download/{item['version']}/composer.phar"
        and isinstance(item["min-php"], int)
    }
    if not releases:
        raise ValueError("Missing stable Composer releases")
    return releases


def release_assets(body, names):
    release = json.loads(body)
    if release["draft"] or release["prerelease"]:
        raise ValueError("Expected a stable release")
    number = version(release["tag_name"].removeprefix("v"), 3)
    digests = {asset["name"]: asset["digest"] for asset in release["assets"]}
    return number, [parse_digest(digests[name].removeprefix("sha256:")) for name in names]


def parse_digest(body):
    match = re.match(rf"^({DIGEST})(?:[ \t]|$)", body.strip())
    if not match:
        raise ValueError("Missing SHA-256 release digest")
    return match[1]


def php_eol(body):
    branches = set()
    for row in re.findall(r"<tr\b[^>]*>(.*?)</tr>", body, flags=re.S):
        cells = html_cells(row)
        if cells and re.fullmatch(r"\d+\.\d+", cells[0]):
            branches.add(version(cells[0], 2))
    if not branches:
        raise ValueError("Missing PHP EOL branches")
    return branches


def image_tags(repository, prefix, offline):
    query = urlencode({"page_size": 100, "name": prefix})
    endpoint = f"{IMAGE_API}{repository}/tags/"

    def parse(body):
        page = json.loads(body)
        return [entry["name"] for entry in page["results"]], page["next"]

    results = set()
    url = f"{endpoint}?{query}"
    page = 1
    while url:
        tags, url = metadata(f"{repository}-{prefix}-{page}", url, parse, offline)
        results.update(tags)
        if url and (urlsplit(url).scheme != "https"
                    or urlsplit(url).netloc != "hub.docker.com"
                    or urlsplit(url).path != urlsplit(endpoint).path):
            raise SetupError(f"Unexpected {repository} tags pagination URL")
        page += 1
    return results


def dotted(numbers):
    return ".".join(map(str, numbers))


def php_id(numbers):
    major, minor, patch = (*numbers, 0)[:3]
    return major * 10000 + minor * 100 + patch


def select_symfony(choice, releases):
    lts, latest, stable, _ = releases
    if choice in ("lts", "latest"):
        return lts if choice == "lts" else latest
    parts = version(choice)
    if len(parts) == 1:
        branches = [branch for branch in stable if version(branch)[0] == parts[0]]
        if branches:
            return max(branches, key=version)
    elif len(parts) == 2 and choice in stable:
        return choice
    raise SetupError(f"Symfony {choice} is outside the released branches supported by this wrapper")


def select_php(branch, choice, releases, compatibility, xdebug, composer, pie, offline):
    required = releases[2][branch]
    candidates = (
        [php for php in compatibility if php >= PHP_FLOOR]
        if choice in ("minimum", "latest")
        else [version(choice, 2)]
    )
    descending = choice == "latest"
    failure = ""
    for php in sorted(candidates, reverse=descending):
        label = dotted(php)
        if php < PHP_FLOOR or (*php, 0) < required:
            failure = f"Symfony {branch} requires PHP {dotted(max(required, (*PHP_FLOOR, 0)))} or newer"
        elif not any(release[:2] in compatibility.get(php, set()) for release in xdebug):
            failure = f"PHP {label} has no compatible stable Xdebug release with a published digest"
        elif not any(supports_php(php, constraint) for _, constraint in pie):
            failure = f"PHP {label} is outside the selected stable PIE release requirements"
        elif not any(php_id(php) >= requirement for requirement in composer.values()):
            failure = f"PHP {label} has no compatible stable Composer release"
        elif f"{label}-fpm" not in image_tags("php", f"{label}-fpm", offline):
            failure = f"PHP {label} has no published FPM image"
        else:
            return php
    raise SetupError(f"No eligible PHP for Symfony {branch} ({choice}): {failure}")


def select_mariadb(choice, offline):
    selected = version(choice)
    if len(selected) < 2:
        raise SetupError("MariaDB needs a major.minor line or exact patch")
    try:
        tags = image_tags("mariadb", dotted(selected[:2]), offline)
    except SetupError:
        if len(selected) != 3:
            raise
        tags = image_tags("mariadb", choice, offline)
    patches = sorted(
        version(tag, 3) for tag in tags
        if re.fullmatch(r"\d+\.\d+\.\d+", tag) and version(tag)[:len(selected)] == selected
    )
    if not patches:
        raise SetupError(f"No published stable MariaDB image matches {choice}")
    return dotted(patches[-1])


def quoted_end(raw, delimiter):
    closing = re.match(rf"(?:[^{delimiter}\\]|\\.)*{delimiter}", raw)
    return closing.end() if closing else None


def split_value(raw):
    if raw.startswith(("'", '"')):
        end = quoted_end(raw[1:], raw[0])
        if end is None:
            return raw, ""
        return raw[1:end], raw[end + 1:]
    value, separator, comment = raw.partition(" #")
    return value.rstrip(), separator + comment


def assignments(lines):
    result = {}
    end = 0
    for index, line in enumerate(lines):
        if index < end:
            continue
        match = ASSIGNMENT.fullmatch(line)
        if not match:
            continue
        key, raw = match.groups()
        end = index + 1
        if raw.startswith(("'", '"')):
            delimiter = raw[0]
            fragment = raw[1:]
            fragments = []
            closing = quoted_end(fragment, delimiter)
            while closing is None:
                fragments.append(fragment)
                if end == len(lines):
                    raise SetupError(f"Unterminated quoted value for {key} in .env")
                fragment = lines[end]
                end += 1
                closing = quoted_end(fragment, delimiter)
            fragments.append(fragment[:closing - 1])
            value, comment = "\n".join(fragments), fragment[closing:]
        else:
            value, comment = split_value(raw)
        result[key] = index, value, comment, end
    return result


def identity_value(key, lines, entries):
    index, value, _, _ = entries[key]
    if not LOCAL_REFERENCE.search(value):
        return value
    raw = ASSIGNMENT.fullmatch(lines[index])[2]
    earlier = assignments(lines[:index])
    label = "App directory" if key == "SYMFONY_APP_DIR" else "Compose project name"

    def interpolate(reference):
        source = reference[1] or reference[2]
        literal = earlier[source][1] if source in earlier else ""
        if raw.startswith("'") or not re.fullmatch(r"[A-Za-z0-9_.\-/]+", literal):
            raise SetupError(f"{label} needs an earlier literal .env assignment for its reference")
        return literal

    return LOCAL_REFERENCE.sub(interpolate, value)


def app_directory(value):
    parts = value.split("/")
    invalid = any(not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", part) for part in parts)
    if invalid or parts[0] in {"docker"}:
        raise SetupError("App directory must be a safe relative path outside wrapper internals")
    path = Path()
    for part in parts:
        path /= part
        if path.is_symlink() or (path.exists() and not path.is_dir()):
            raise SetupError("App directory must use real directories within the wrapper")
    return value


def database_value(key, lines, entries):
    index, value, _, _ = entries[key]
    raw = ASSIGNMENT.fullmatch(lines[index])[2]
    if raw.startswith("'"):
        return value.replace(r"\'", "'")
    if raw.startswith('"'):
        escapes = {"n": "\n", "r": "\r", "t": "\t", '"': '"', "\\": "\\"}
        value = re.sub(r'\\([nrt"\\])', lambda match: escapes[match[1]], value)

    def interpolate(match):
        token = match[0]
        if token == "$$":
            return "$"
        reference = LOCAL_REFERENCE.fullmatch(token)
        if reference is None:
            raise ValueError()
        source = reference[1] or reference[2]
        earlier = assignments(lines[:index])
        if source not in earlier:
            raise ValueError()
        return database_value(source, lines, earlier)

    return re.sub(r"\$\$|\$\{[^}]*\}|\$[A-Za-z_][A-Za-z0-9_]*|\$\{", interpolate, value)


def generated_url(database, user, password, mariadb):
    database, user, password = (quote(component, safe="") for component in (database, user, password))
    return f"pdo-mysql://{user}:{password}@mysql:3306/{database}?serverVersion={mariadb}-MariaDB&charset=utf8mb4"


def update_config(lines, defaults, values):
    existing = assignments(lines)
    for key, (_, default, _, _) in defaults.items():
        if key not in existing and key not in values:
            values[key] = default
    replacements = []
    for key, value in values.items():
        if key not in existing:
            lines.append(format_assignment(key, value))
        else:
            index, previous, comment, end = existing[key]
            if previous != value:
                replacements.append((index, end, format_assignment(key, value) + comment))
    for index, end, replacement in sorted(replacements, reverse=True):
        lines[index:end] = [replacement]
    return "\n".join(lines) + "\n"


def format_assignment(key, value):
    if key in {"PROJECT_DOMAINS", "DATABASE_URL"}:
        return f'{key}="{value}"'
    if key == "MYSQL_DATABASE" and not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        return "'" .join((f"{key}=", value.replace("'", r"\'"), ""))
    return f"{key}={value}"


def check_compose_selection(candidate):
    # Skip complete quoted values, which can span lines and contain assignment text.
    dotenv = re.compile(
        r"[^\S\n]*(?:#[^\n]*|"
        r"(?:export[^\S\n]+)?(?P<key>[^:=\s]+)[^\S\n]*"
        r"""(?:[:=][^\S\n]*(?P<value>"(?:[^"\\]|\\[\s\S])*"|'(?:[^'\\]|\\[\s\S])*'|[^\n]*))?"""
        r"|[^\n]+)"
    )
    selection_keys = {"COMPOSE_FILE", "COMPOSE_PATH_SEPARATOR"}
    entries = {
        match["key"]: match["value"]
        for match in dotenv.finditer(candidate.removeprefix("\ufeff"))
        if match["key"] in selection_keys
    }
    guidance = "Use configuration-only ./setup and manual Compose management for a custom stack."
    wrapper = Path("docker-compose.yml")
    if not wrapper.is_file() or wrapper.is_symlink():
        raise SetupError(f"Lifecycle commands require the wrapper Compose file. {guidance}")
    if "COMPOSE_FILE" in entries:
        selection = split_value(entries["COMPOSE_FILE"] or "")[0]
        configured_separator = entries.get("COMPOSE_PATH_SEPARATOR", "")
        separator = split_value(configured_separator or "")[0]
        root = os.environ.get("WRAPPER_SETUP_ROOT")
        allowed = {str(wrapper), f"./{wrapper}"}
        if root:
            allowed.add(str(Path(root) / wrapper))
        if (
            selection not in allowed
            or re.search(r"[$\\]", selection)
            or (separator or ":") in selection
            or re.search(r"[$\\]", separator)
            or configured_separator is None
        ):
            raise SetupError(f"Lifecycle commands require a literal wrapper Compose selection. {guidance}")
        return

    alternatives = ("compose.yaml", "compose.yml", *(
        f"{name}.override.{extension}"
        for name in ("compose", "docker-compose")
        for extension in ("yaml", "yml")
    ))
    if any(path.exists() or path.is_symlink() for path in map(Path, alternatives)):
        raise SetupError(f"Default Compose discovery would select additional or different files. {guidance}")


def options():
    parser = argparse.ArgumentParser(prog="./setup")
    parser.add_argument("command", nargs="?", choices=("install", "check", "upgrade", "help"))
    parser.add_argument("--dry-run", action="store_true", help="preview an upgrade")
    parser.add_argument("--non-interactive", action="store_true", help="apply without confirmation or color")
    parser.add_argument("--version", metavar="LTS|LATEST|MAJOR|BRANCH")
    parser.add_argument("--php", metavar="MINIMUM|LATEST|MAJOR.MINOR")
    parser.add_argument("--mariadb", metavar="MAJOR.MINOR[.PATCH]")
    parser.add_argument("--project-name")
    parser.add_argument("--app-dir")
    parser.add_argument("--force", action="store_true", help="reset configuration from defaults")
    parser.add_argument("--offline", action="store_true", help="resolve using cached metadata")
    parser.add_argument("--matrix", action="store_true", help="print CI matrix JSON without writing .env")
    args = parser.parse_args()
    if args.matrix and any(
        value is not None
        for value in (args.version, args.php, args.mariadb, args.project_name, args.app_dir)
    ):
        parser.error("--matrix cannot be combined with selection options")
    if args.command == "help":
        parser.print_help()
        parser.exit()
    if args.dry_run and args.command != "upgrade":
        parser.error("--dry-run requires upgrade")
    if args.matrix and args.command:
        parser.error("--matrix cannot be combined with a lifecycle command")
    if args.force and args.command in {"check", "upgrade"}:
        parser.error("--force is only available for setup and install")
    if args.matrix and args.force:
        parser.error("--matrix cannot be combined with --force")
    return args


def supports_php(php, constraints):
    for constraint in constraints.split("||"):
        constraint = constraint.strip()
        if re.fullmatch(r"\d+\.\d+\.\*", constraint):
            if php == version(constraint.removesuffix(".*"), 2):
                return True
        elif constraint.startswith("^"):
            minimum = version(constraint[1:])
            minimum = (*minimum, 0, 0)[:3]
            if php[0] == minimum[0] and (*php, 0) >= minimum:
                return True
        else:
            raise SetupError(f"Unsupported upstream PHP requirement syntax: {constraint}")
    return False


def php_constraint(repository, tag, offline):
    def parse(body):
        constraint = json.loads(body)["require"]["php"]
        if not isinstance(constraint, str):
            raise ValueError("Missing PHP requirement")
        return constraint

    return metadata(
        f"{repository.replace('/', '-')}-{tag}-php",
        f"https://raw.githubusercontent.com/{repository}/{tag}/composer.json",
        parse,
        offline,
    )


def tool_release(repository, pinned, names, offline):
    def parse(body):
        return release_assets(body, names)

    key = repository.replace("/", "-")
    endpoint = f"{GITHUB}{repository}/releases/"
    latest = metadata(f"{key}-latest", f"{endpoint}latest", parse, offline)
    if pinned and pinned != dotted(latest[0]) and re.fullmatch(r"\d+\.\d+\.\d+", pinned):
        tag = f"v{pinned}" if repository.startswith("symfony-cli/") else pinned
        try:
            retained = metadata(f"{key}-{pinned}", f"{endpoint}tags/{tag}", parse, offline)
            if dotted(retained[0]) == pinned:
                return retained
        except SetupError:
            warn(f"could not validate retained {repository} release {pinned}")
    return latest


def resolve_tools(php, selected, compatibility, xdebug, composer, pie, cli, offline):
    composer_candidates = {
        number for number, min_php in composer.items() if php_id(php) >= min_php
    }
    composer_pin = selected("COMPOSER_VERSION")
    composer_version = (
        composer_pin if composer_pin in map(dotted, composer_candidates)
        else dotted(max(composer_candidates))
    )
    if composer_pin and composer_pin != composer_version and re.fullmatch(r"\d+\.\d+\.\d+", composer_pin):
        try:
            requirement = php_constraint("composer/composer", composer_pin, offline)
            if supports_php(php, requirement):
                composer_version = composer_pin
        except SetupError:
            warn(f"could not validate retained Composer release {composer_pin}")
    checksum = metadata(
        f"composer-{composer_version}",
        f"https://getcomposer.org/download/{composer_version}/composer.phar.sha256sum",
        parse_digest,
        offline,
    )
    compatible_xdebug = {number for number in xdebug if number[:2] in compatibility[php]}
    xdebug_pin = selected("XDEBUG_VERSION")
    if xdebug_pin and re.fullmatch(r"\d+\.\d+\.\d+", xdebug_pin):
        pinned_xdebug = version(xdebug_pin, 3)
        if pinned_xdebug not in xdebug and pinned_xdebug[:2] in compatibility[php]:
            try:
                historical = metadata(
                    "xdebug-historical", "https://xdebug.org/download/historical", xdebug_releases, offline
                )
                if pinned_xdebug in historical:
                    xdebug = xdebug | {pinned_xdebug: historical[pinned_xdebug]}
                    compatible_xdebug.add(pinned_xdebug)
            except SetupError:
                warn(f"could not validate retained Xdebug release {xdebug_pin}")
    xdebug_version = (
        version(xdebug_pin, 3) if xdebug_pin in map(dotted, compatible_xdebug)
        else max(compatible_xdebug)
    )
    pie_version, (pie_digest,) = pie
    cli_version, (cli_amd64, cli_arm64) = cli
    return {
        "COMPOSER_VERSION": composer_version,
        "COMPOSER_SHA256": checksum,
        "XDEBUG_VERSION": dotted(xdebug_version),
        "XDEBUG_SHA256": xdebug[xdebug_version],
        "PIE_VERSION": dotted(pie_version),
        "PIE_SHA256": pie_digest,
        "SYMFONY_CLI_VERSION": dotted(cli_version),
        "SYMFONY_CLI_SHA256_AMD64": cli_amd64,
        "SYMFONY_CLI_SHA256_ARM64": cli_arm64,
    }


def main():
    args = options()
    transaction = os.environ.get("WRAPPER_SETUP_TRANSACTION")
    if transaction == "publish":
        baseline = Path("/lifecycle/baseline")
        candidate = Path("/lifecycle/candidate").read_text()
        check_compose_selection(candidate)
        atomic_write(
            Path(".env"), candidate,
            configuration=baseline.read_bytes() if baseline.is_file() else None,
        )
        return
    if CACHE.is_symlink():
        raise SetupError("Setup cache must not be a symbolic link")
    CACHE.mkdir(mode=0o700, exist_ok=True)
    env = Path(".env")
    baseline = None if args.matrix else configuration_snapshot(env)
    refresh = args.command in {"check", "upgrade"}
    if refresh and baseline is None:
        raise SetupError("Run ./setup to configure the environment before check or upgrade")
    template = Path(".env.dist").read_text().splitlines()
    defaults = assignments(template)
    lines = baseline.decode("utf-8-sig").splitlines() if baseline is not None and not args.force else template
    existing = assignments(lines)
    retained = existing if lines is not template else {}

    def selected(key, override=None):
        if override is not None:
            return override
        if key in existing:
            if key in {"COMPOSE_PROJECT_NAME", "SYMFONY_APP_DIR"}:
                return identity_value(key, lines, existing)
            return existing[key][1]
        return defaults[key][1] if key in defaults else None

    project = selected("COMPOSE_PROJECT_NAME", args.project_name)
    directory = selected("SYMFONY_APP_DIR", args.app_dir)
    if refresh:
        if {"COMPOSE_PROJECT_NAME", "SYMFONY_APP_DIR"} - retained.keys():
            raise SetupError("Run ./setup to record the project name and app directory before check or upgrade")
        if project != selected("COMPOSE_PROJECT_NAME") or directory != selected("SYMFONY_APP_DIR"):
            raise SetupError("Upgrade must retain the configured project name and app directory")

    symfony_choice = selected("SYMFONY_VERSION", args.version)
    php_choice = selected("PHP_VERSION", args.php)
    mariadb_choice = selected("MARIADB_VERSION", args.mariadb)
    if refresh and args.mariadb is None:
        mariadb_choice = dotted(version(mariadb_choice)[:2])
        storage_branch = selected("MARIADB_STORAGE_BRANCH")
        if storage_branch and storage_branch != mariadb_choice:
            raise SetupError("MariaDB version and storage branch differ. Select the intended branch with --mariadb.")
    if not args.matrix:
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", project):
            raise SetupError("Compose project name must match [a-z0-9][a-z0-9_-]*")
        app_directory(directory)
        if symfony_choice not in ("lts", "latest"):
            version(symfony_choice)
        if php_choice not in ("minimum", "latest"):
            version(php_choice, 2)
        if len(version(mariadb_choice)) < 2:
            raise SetupError("MariaDB needs a major.minor line or exact patch")

    with ThreadPoolExecutor() as pool:
        def fetch(key, url, parse):
            return pool.submit(metadata, key, url, parse, args.offline)

        symfony = fetch("symfony", "https://symfony.com/releases.json", symfony_releases)
        compatibility = fetch("xdebug-compat", "https://xdebug.org/docs/compat", xdebug_compatibility)
        xdebug = fetch("xdebug-releases", "https://xdebug.org/download", xdebug_releases)
        composer = fetch("composer", "https://getcomposer.org/versions", composer_releases)
        pie_pin = None if args.matrix or refresh else selected("PIE_VERSION")
        pie = pool.submit(tool_release, "php/pie", pie_pin, ["pie.phar"], args.offline)
        latest_pie = pool.submit(tool_release, "php/pie", None, ["pie.phar"], args.offline)
        cli = pool.submit(
            tool_release,
            "symfony-cli/symfony-cli",
            None if args.matrix or refresh else selected("SYMFONY_CLI_VERSION"),
            ["symfony-cli_linux_amd64.tar.gz", "symfony-cli_linux_arm64.tar.gz"],
            args.offline,
        )
        if not args.matrix:
            mariadb = pool.submit(select_mariadb, mariadb_choice, args.offline)
            mariadb_dates = fetch("mariadb-maintenance", MARIADB_MAINTENANCE_URL, mariadb_maintenance)
            eol = fetch("php-eol", "https://www.php.net/eol.php", php_eol)
        releases = symfony.result()
        compatibility = compatibility.result()
        xdebug = xdebug.result()
        composer = composer.result()
        pie, cli = pie.result(), cli.result()
        pie_releases = [pie]
        if latest_pie.result() != pie:
            pie_releases.append(latest_pie.result())
        pie_candidates = [
            (release, php_constraint("php/pie", dotted(release[0]), args.offline))
            for release in pie_releases
        ]

        def choose_php(branch, choice):
            return select_php(branch, choice, releases, compatibility, xdebug, composer, pie_candidates, args.offline)

        if args.matrix:
            jobs = []
            for branch in sorted(releases[2].keys() & releases[3], key=version):
                minimum = choose_php(branch, "minimum")
                latest = choose_php(branch, "latest")
                jobs.append({"symfony": branch, "php": dotted(minimum)})
                if latest != minimum:
                    jobs.append({"symfony": branch, "php": dotted(latest)})
            if not jobs:
                raise SetupError("No maintained Symfony branches available for CI")
            print(json.dumps({"include": jobs}, separators=(",", ":")))
            return

        branch = select_symfony(symfony_choice, releases)
        php = choose_php(branch, php_choice)
        mariadb = mariadb.result()
        if branch not in releases[3]:
            warn(f"Symfony {branch} has reached end of life")
        if php in eol.result():
            warn(f"PHP {dotted(php)} has reached end of life")
        mariadb_branch = dotted(version(mariadb, 3)[:2])
        try:
            mariadb_eol = mariadb_dates.result().get(mariadb_branch)
        except SetupError:
            mariadb_eol = None
        if mariadb_eol is None:
            warn(f"MariaDB {mariadb_branch} community support status is unknown")
        elif datetime.now(timezone.utc).date() >= mariadb_eol:
            warn(f"MariaDB {mariadb_branch} has reached community end of life ({mariadb_eol})")
        pie = next(release for release, requirement in pie_candidates if supports_php(php, requirement))
        def selected_tool(key):
            return None if refresh else selected(key)

        pins = resolve_tools(php, selected_tool, compatibility, xdebug, composer, pie, cli, args.offline)
        if args.command == "check":
            latest_php = choose_php(branch, "latest")
            if latest_php > php:
                print(f"Newer compatible PHP branch available: {dotted(latest_php)}")
            newer_symfony = [item for item in releases[2] if version(item) > version(branch)]
            if newer_symfony:
                available = ", ".join(sorted(newer_symfony, key=version))
                print(f"Newer Symfony scaffold branches available: {available}")

    values = {
        "COMPOSE_PROJECT_NAME": project,
        "SYMFONY_APP_DIR": directory,
        "SYMFONY_VERSION": branch,
        "PHP_VERSION": dotted(php),
        "MARIADB_VERSION": mariadb,
        "MARIADB_STORAGE_BRANCH": dotted(version(mariadb, 3)[:2]),
        **pins,
    }
    for key, user_id in (("PROJECT_USER_ID", os.getuid()), ("PROJECT_GROUP_ID", os.getgid())):
        if key not in retained:
            values[key] = str(user_id)

    if "MYSQL_DATABASE" not in retained:
        values["MYSQL_DATABASE"] = project

    data = Path("docker/data")
    selected_storage = data / f"mariadb-{values['MARIADB_STORAGE_BRANCH']}"
    previous_storage = sorted(
        path for path in data.iterdir()
        if path != selected_storage
        and (path.name == "mysql" or re.fullmatch(r"mariadb-[0-9]+\.[0-9]+", path.name))
        and path.is_dir()
    ) if data.is_dir() else []

    configured = values.copy()
    for key, override in (("COMPOSE_PROJECT_NAME", args.project_name), ("SYMFONY_APP_DIR", args.app_dir)):
        if override is None and key in retained and LOCAL_REFERENCE.search(retained[key][1]):
            configured.pop(key)
    candidate = update_config(lines.copy(), defaults, configured.copy())
    candidate_lines = candidate.splitlines()
    candidate_entries = assignments(candidate_lines)
    url_missing = "DATABASE_URL" not in retained
    try:
        database = database_value("MYSQL_DATABASE", candidate_lines, candidate_entries)
        if args.project_name is not None and "MYSQL_DATABASE" in retained:
            previous_database = database_value("MYSQL_DATABASE", lines, retained)
            if database != previous_database:
                configured["MYSQL_DATABASE"] = database = previous_database
                candidate_lines = update_config(lines.copy(), defaults, configured.copy()).splitlines()
                candidate_entries = assignments(candidate_lines)
        credentials = [
            database_value(key, candidate_lines, candidate_entries) for key in ("MYSQL_USER", "MYSQL_PASSWORD")
        ]
    except ValueError:
        if url_missing:
            raise SetupError("Could not resolve local database settings. Set literal values or supply an explicit DATABASE_URL.") from None
    else:
        previous_url = selected("DATABASE_URL")
        prefix, suffix = generated_url(database, *credentials, "").split("serverVersion=")
        generated_pattern = rf"{re.escape(prefix)}serverVersion={VERSION}{re.escape(suffix)}"
        if url_missing or re.fullmatch(generated_pattern, previous_url):
            configured["DATABASE_URL"] = generated_url(database, *credentials, mariadb)
    candidate = update_config(lines, defaults, configured)
    candidate_lines = candidate.splitlines()
    candidate_entries = assignments(candidate_lines)
    for key in ("COMPOSE_PROJECT_NAME", "SYMFONY_APP_DIR"):
        if identity_value(key, candidate_lines, candidate_entries) != values[key]:
            raise SetupError(f"{key} changed while resolving .env. Use a stable literal assignment and retry.")
    if args.command:
        check_compose_selection(candidate)
        report_candidate(args, retained, values, selected_storage)
        if transaction == "prepare" and args.command != "check" and not args.dry_run:
            if baseline is not None:
                Path("/lifecycle/baseline").write_bytes(baseline)
            atomic_write(Path("/lifecycle/candidate"), candidate)
            atomic_write(Path("/lifecycle/identity"), f"{project}\n{directory}\n{args.command}\n")
    else:
        atomic_write(env, candidate, configuration=baseline)
    for path in previous_storage:
        warn(f"Existing database storage {path} stays separate from the selected storage {selected_storage}")
    if not args.command:
        print(f"Configured .env for Symfony {branch} with PHP {dotted(php)}")
        print("Next: docker compose up -d --build")


def report_candidate(args, retained, values, selected_storage):
    versions = (
        ("Symfony scaffold", "SYMFONY_VERSION"),
        ("PHP", "PHP_VERSION"),
        ("MariaDB", "MARIADB_VERSION"),
        ("Composer", "COMPOSER_VERSION"),
        ("Xdebug", "XDEBUG_VERSION"),
        ("PIE", "PIE_VERSION"),
        ("Symfony CLI", "SYMFONY_CLI_VERSION"),
    )
    if os.environ.get("WRAPPER_SETUP_COLOR") == "1" and not args.non_interactive:
        print("\033[1mEnvironment candidate\033[0m")
    else:
        print("Environment candidate")
    print(f"  Compose project: {values['COMPOSE_PROJECT_NAME']}")
    print(f"  App directory: {values['SYMFONY_APP_DIR']}")
    for label, key in versions:
        current = retained.get(key, (None, "", None))[1]
        try:
            version(current)
        except ValueError:
            current = "unresolved"
        print(f"  {label}: {current} -> {values[key]}")
    current_storage = retained.get("MARIADB_STORAGE_BRANCH", (None, "", None))[1]
    if re.fullmatch(r"[0-9]+\.[0-9]+", current_storage):
        current_storage = f"docker/data/mariadb-{current_storage}"
    else:
        current_storage = "unresolved"
    print(f"  MariaDB storage: {current_storage} -> {selected_storage}")
    print("Symfony and PHP selections are compatible with the resolved build tools.")
    if args.command in {"check", "upgrade"}:
        print("Pending runtime checks: candidate image builds, existing application platform requirements, and service readiness.")
    else:
        print("Pending runtime checks: image builds, Symfony initialization, and service readiness.")


if __name__ == "__main__":
    try:
        main()
    except (SetupError, OSError, ValueError) as error:
        sys.exit(f"setup: {error}")
