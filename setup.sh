#!/usr/bin/env bash
# OpenAI4S · environment setup (uv)
# Creates the .venv and installs the project + tooling with uv. Optionally also
# creates the comprehensive Python and R kernel environments. Run this once,
# then launch the app with ./start.sh.
set -euo pipefail
cd "$(dirname "$0")"

usage() {
  cat <<'EOF'
Usage: ./setup.sh [OPTION]

  (no option)              install the lightweight control .venv
  --with-kernel-envs       also build the standard Python + R kernel envs
                           (managed, under the OpenAI4S data directory)
  --update-kernel-envs     rebuild them from the specs (the previous ones stay
                           for `openai4s env rollback`)
  --no-link                do not link `openai4s` into ~/.local/bin
  -h, --help               show this help

The kernel-env options require micromamba, mamba, or conda on PATH.
By default the `openai4s` command is linked into ~/.local/bin so a new
terminal finds it; an existing file there that is not such a link is left
alone, and the one-line command to use instead is printed.
EOF
}

kernel_envs_mode="none"
link_cli="yes"
while [ "$#" -gt 0 ]; do
  case "$1" in
    --with-kernel-envs)
      kernel_envs_mode="create"
      ;;
    --update-kernel-envs)
      kernel_envs_mode="update"
      ;;
    --no-link)
      link_cli="no"
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "error: unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
  shift
done

if ! command -v uv >/dev/null 2>&1; then
  echo "error: 'uv' not found. Install it first:" >&2
  echo "  curl -LsSf https://astral.sh/uv/install.sh | sh    # or: pip install uv" >&2
  exit 1
fi

# 1) first-run config (secrets optional — set your model in the UI later)
if [ ! -f .env ] && [ -f .env.example ]; then
  cp .env.example .env
  echo "· created .env from .env.example"
fi

# 2) create .venv and install: core + dev tools (pytest, pre-commit) + science extra
uv sync --locked --extra science
echo "· environment ready → .venv/"

# 3) enable the git pre-commit hook (black · isort · ruff) for contributors.
#    Runs before the optional conda step below: a failed env solve must not cost
#    a contributor their git hook — the control .venv is already complete here.
if uv run pre-commit install >/dev/null 2>&1; then
  echo "· pre-commit hook installed"
else
  echo "warn: pre-commit hook was not installed." >&2
  echo "      contributor tooling requires Python 3.11+; in that environment, retry:" >&2
  echo "        uv run pre-commit install" >&2
fi

# 4) optionally build the comprehensive, persistent Python + R kernel envs
if [ "$kernel_envs_mode" != "none" ]; then
  setup_args=(setup --profile standard)
  if [ "$kernel_envs_mode" = "update" ]; then
    setup_args+=(--update)
  fi

  if uv run openai4s "${setup_args[@]}"; then
    echo "· Python + R kernel environments ready"
  else
    echo "warn: kernel environments are incomplete (see above)." >&2
    echo "      the control .venv is ready — ./start.sh still works, and the" >&2
    echo "      agent falls back to the base kernel. retry with:" >&2
    echo "        uv run openai4s ${setup_args[*]}" >&2
    exit 1
  fi
fi

# 5) put `openai4s` on PATH (G-15). The CLI lives in .venv/bin, which a new
#    terminal does not have on PATH, so link it into ~/.local/bin -- but only
#    where nothing is, or where a link this script made before is (one whose
#    target is some checkout's .venv/bin/openai4s). A foreign file is never
#    touched; the one-line alternative is printed instead. POSIX sh only.
cli_target="$PWD/.venv/bin/openai4s"
link_dir="${HOME:-}/.local/bin"
link_path="$link_dir/openai4s"
on_path="no"
linked="no"
if [ "$link_cli" = "yes" ] && [ -n "${HOME:-}" ] && [ -x "$cli_target" ]; then
  ours="no"
  if [ -L "$link_path" ]; then
    case "$(readlink "$link_path")" in
      */.venv/bin/openai4s) ours="yes" ;;
    esac
  elif [ ! -e "$link_path" ]; then
    ours="yes"
  fi
  if [ "$ours" = "yes" ]; then
    if mkdir -p "$link_dir" && ln -sfn "$cli_target" "$link_path"; then
      linked="yes"
      echo "· linked $link_path -> $cli_target"
    else
      echo "warn: could not link $link_path; run \`uv run openai4s <command>\` from this folder" >&2
    fi
  else
    echo "· $link_path already exists and was not made by this script; left alone."
    echo "  to run \`openai4s\` from any terminal, add this to your shell profile:"
    echo "    export PATH=\"$PWD/.venv/bin:\$PATH\""
  fi
  case ":${PATH:-}:" in
    *":$link_dir:"*) on_path="yes" ;;
  esac
fi

echo "· setup complete — launch with ./start.sh"
if [ "$linked" = "yes" ] && [ "$on_path" = "yes" ]; then
  echo "  other commands: \`openai4s <command>\` from any terminal"
elif [ "$linked" = "yes" ]; then
  # Linked, but ~/.local/bin is not on this shell's PATH (common on macOS).
  echo "  other commands: \`openai4s <command>\` once ~/.local/bin is on PATH:"
  echo "    export PATH=\"\$HOME/.local/bin:\$PATH\""
  echo "  until then: \`uv run openai4s <command>\` from this folder"
else
  echo "  other commands: \`uv run openai4s <command>\` from this folder, or"
  echo "  \`source .venv/bin/activate\` once per terminal and then \`openai4s <command>\`"
fi
