#!/bin/sh

if ! version=$(docker compose version --short 2>/dev/null); then
    printf '%s\n' 'Docker Compose v5 is required. Install the Docker Compose CLI plugin and verify docker compose version --short.' >&2
    exit 1
fi

version=${version#v}
case $version in
    5.[0-9]*) exit 0 ;;
    *)
        printf 'Docker Compose v5 is required. Found version "%s".\n' "$version" >&2
        exit 1 ;;
esac
