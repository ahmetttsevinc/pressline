#!/usr/bin/env bash
# Deploy or roll back the PressLine production stack on the homelab host.
#
# Usage (as the deploy user, normally invoked by GitHub Actions over SSH):
#   remote_deploy.sh <image_tag>     deploy ghcr.io/<owner>/pressline:<image_tag>
#   remote_deploy.sh --rollback      switch back to the tag in .previous_tag
#
# Files in the deploy directory (default /opt/pressline):
#   docker-compose.prod.yml   copied by CI before each run
#   .env                      host-only configuration; PRESSLINE_IMAGE_TAG is managed here
#   .current_tag              tag that last passed the health check
#   .previous_tag             tag that was current before it (the rollback target)
#
# A deploy pulls the image, runs `docker compose up -d --remove-orphans` (the
# migrate service runs first through depends_on) and polls /readyz for up to
# 120 s. If the new tag never becomes ready, the script prints the last 200 log
# lines, switches back to the previous tag and exits non-zero. Database
# migrations must therefore stay backward compatible for one release
# (expand/contract, see docs/adr/0008-*.md).

set -euo pipefail

readonly DEPLOY_DIR="${PRESSLINE_DEPLOY_DIR:-/opt/pressline}"
readonly COMPOSE_FILE="${DEPLOY_DIR}/docker-compose.prod.yml"
readonly ENV_FILE="${DEPLOY_DIR}/.env"
readonly CURRENT_TAG_FILE="${DEPLOY_DIR}/.current_tag"
readonly PREVIOUS_TAG_FILE="${DEPLOY_DIR}/.previous_tag"
readonly LOCK_FILE="${DEPLOY_DIR}/.deploy.lock"
readonly READY_URL="${PRESSLINE_READY_URL:-http://127.0.0.1:8000/readyz}"
readonly READY_TIMEOUT_S="${PRESSLINE_READY_TIMEOUT_S:-120}"
readonly LOCK_TIMEOUT_S=600
readonly TAG_PATTERN='^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$'

COMPOSE=(docker compose --project-directory "${DEPLOY_DIR}" -f "${COMPOSE_FILE}" --env-file "${ENV_FILE}")

log() {
    printf '%s remote_deploy: %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" >&2
}

die() {
    log "ERROR: $*"
    exit 1
}

usage() {
    cat >&2 <<'EOF'
Usage: remote_deploy.sh <image_tag>
       remote_deploy.sh --rollback
EOF
    exit 2
}

read_tag_file() {
    local file="$1"
    if [[ -s "${file}" ]]; then
        tr -d '[:space:]' <"${file}"
    fi
}

write_tag_file() {
    local file="$1" tag="$2"
    printf '%s\n' "${tag}" >"${file}.tmp"
    mv "${file}.tmp" "${file}"
}

env_value() {
    local key="$1"
    sed -n "s/^${key}=//p" "${ENV_FILE}" | tail -n 1
}

# Replace (or append) PRESSLINE_IMAGE_TAG in .env, keeping the file's permissions.
set_image_tag() {
    local tag="$1" tmp
    tmp="$(mktemp "${DEPLOY_DIR}/.env.XXXXXX")"
    grep -v '^PRESSLINE_IMAGE_TAG=' "${ENV_FILE}" >"${tmp}" || true
    printf 'PRESSLINE_IMAGE_TAG=%s\n' "${tag}" >>"${tmp}"
    chmod --reference="${ENV_FILE}" "${tmp}"
    mv "${tmp}" "${ENV_FILE}"
    log "PRESSLINE_IMAGE_TAG=${tag}"
}

wait_until_ready() {
    local deadline=$((SECONDS + READY_TIMEOUT_S))
    log "waiting up to ${READY_TIMEOUT_S}s for ${READY_URL}"
    while ((SECONDS < deadline)); do
        if curl --silent --fail --max-time 5 --output /dev/null "${READY_URL}"; then
            log "ready after $((SECONDS - deadline + READY_TIMEOUT_S))s"
            return 0
        fi
        sleep 3
    done
    log "not ready after ${READY_TIMEOUT_S}s"
    return 1
}

# Switch the stack to a tag and wait for readiness. Returns non-zero instead of
# exiting, so the caller can roll back.
activate() {
    local tag="$1"
    set_image_tag "${tag}"
    log "pulling images for ${tag}"
    # A failed pull is not fatal by itself: a rollback target is usually still
    # present locally. If the image really is missing, `up` fails below.
    "${COMPOSE[@]}" pull --quiet || log "pull failed; continuing with local images"
    log "starting stack"
    "${COMPOSE[@]}" up -d --remove-orphans || return 1
    wait_until_ready
}

dump_logs() {
    log "last 200 log lines per service:"
    "${COMPOSE[@]}" logs --no-color --tail 200 >&2 || true
    "${COMPOSE[@]}" ps --all >&2 || true
}

# Remove PressLine images other than the current and the previous tag.
prune_images() {
    local current="$1" previous="$2" owner repository image
    owner="$(env_value PRESSLINE_IMAGE_OWNER)"
    repository="ghcr.io/${owner}/pressline"
    while IFS= read -r image; do
        case "${image}" in
            "${repository}:${current}" | "${repository}:${previous}") ;;
            *)
                log "removing old image ${image}"
                docker image rm "${image}" >/dev/null 2>&1 || log "could not remove ${image} (in use?)"
                ;;
        esac
    done < <(docker image ls --format '{{.Repository}}:{{.Tag}}' "${repository}" | grep -v ':<none>$' || true)
    docker image prune --force >/dev/null || true
}

deploy() {
    local tag="$1" current
    current="$(read_tag_file "${CURRENT_TAG_FILE}")"
    log "deploying ${tag} (current: ${current:-none})"

    if activate "${tag}"; then
        if [[ -n "${current}" && "${current}" != "${tag}" ]]; then
            write_tag_file "${PREVIOUS_TAG_FILE}" "${current}"
        fi
        write_tag_file "${CURRENT_TAG_FILE}" "${tag}"
        prune_images "${tag}" "$(read_tag_file "${PREVIOUS_TAG_FILE}")"
        log "deployed ${tag}"
        return 0
    fi

    dump_logs
    if [[ -z "${current}" || "${current}" == "${tag}" ]]; then
        die "deploy of ${tag} failed and there is no earlier tag to return to; stack left as is"
    fi
    log "deploy of ${tag} failed, returning to ${current}"
    if activate "${current}"; then
        die "deploy of ${tag} failed; rolled back to ${current}"
    fi
    dump_logs
    die "deploy of ${tag} failed and the rollback to ${current} did not become ready either"
}

rollback() {
    local current previous
    current="$(read_tag_file "${CURRENT_TAG_FILE}")"
    previous="$(read_tag_file "${PREVIOUS_TAG_FILE}")"
    [[ -n "${previous}" ]] || die "no ${PREVIOUS_TAG_FILE}: nothing to roll back to"
    log "rolling back from ${current:-none} to ${previous}"

    if activate "${previous}"; then
        write_tag_file "${CURRENT_TAG_FILE}" "${previous}"
        # The rolled-back tag is not a sensible target for a second rollback.
        rm -f "${PREVIOUS_TAG_FILE}"
        log "rolled back to ${previous}"
        return 0
    fi

    dump_logs
    if [[ -n "${current}" ]]; then
        log "rollback target ${previous} is not ready, restoring ${current}"
        activate "${current}" || dump_logs
    fi
    die "rollback to ${previous} failed"
}

main() {
    [[ $# -eq 1 ]] || usage
    [[ -d "${DEPLOY_DIR}" ]] || die "deploy directory ${DEPLOY_DIR} does not exist"
    [[ -f "${COMPOSE_FILE}" ]] || die "${COMPOSE_FILE} is missing"
    [[ -f "${ENV_FILE}" ]] || die "${ENV_FILE} is missing (copy .env.prod.example and fill it in)"
    command -v curl >/dev/null || die "curl is not installed"

    # One deploy at a time on this host, whoever starts it.
    exec 9>"${LOCK_FILE}"
    flock --wait "${LOCK_TIMEOUT_S}" 9 || die "another deploy holds ${LOCK_FILE}"

    case "$1" in
        --rollback) rollback ;;
        -*) usage ;;
        *)
            [[ "$1" =~ ${TAG_PATTERN} ]] || die "invalid image tag: $1"
            deploy "$1"
            ;;
    esac
}

main "$@"
