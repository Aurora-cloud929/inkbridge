#!/usr/bin/env bash
set -euo pipefail

# Install InkBridge CLI + Universal AI Agent Skill for:
#   - Antigravity (agy)        : ~/.gemini/antigravity/skills/inkbridge
#   - Codex CLI                : ~/.codex/skills/inkbridge
#   - OpenCode / DeepSeek / All: ~/.agents/skills/inkbridge
#   - Claude Code              : ~/.claude/skills/inkbridge

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SKILL_SRC="${REPO_DIR}/skills/inkbridge/SKILL.md"

if [[ ! -f "${SKILL_SRC}" ]]; then
  echo "Error: ${SKILL_SRC} not found" >&2
  exit 1
fi

echo "[1/2] Installing inkbridge Python package..."
python3 -m pip install -e "${REPO_DIR}[onenote]" || python3 -m pip install --no-build-isolation --no-deps -e "${REPO_DIR}"

echo "[2/2] Installing InkBridge skill into AI agent skill directories..."
TARGETS=(
  "${HOME}/.gemini/antigravity/skills/inkbridge"
  "${HOME}/.codex/skills/inkbridge"
  "${HOME}/.agents/skills/inkbridge"
  "${HOME}/.claude/skills/inkbridge"
)

for dir in "${TARGETS[@]}"; do
  mkdir -p "${dir}"
  cp "${SKILL_SRC}" "${dir}/SKILL.md"
  echo "  Installed -> ${dir}/SKILL.md"
done

echo ""
echo "Done! Verify with: inkbridge --version"
