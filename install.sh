#!/usr/bin/env bash
# Install roomcheck as a systemd user timer.
#
# Everything machine-specific is discovered here and written into the generated
# unit and the config file — nothing is hardcoded in the repo. Safe to re-run:
# an existing config is never overwritten.
set -euo pipefail

REPO="$(cd "$(dirname "$0")" && pwd)"
CONFIG_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/roomcheck"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
CONFIG="$CONFIG_DIR/config.env"

echo "==> checking dependencies"
missing=()
for bin in ffmpeg curl python3; do
    command -v "$bin" >/dev/null 2>&1 || missing+=("$bin")
done
if (( ${#missing[@]} )); then
    echo "    missing: ${missing[*]}" >&2
    echo "    install them and re-run (Arch: sudo pacman -S ${missing[*]})" >&2
    exit 1
fi

CLAUDE_BIN="$(command -v claude || true)"
if [[ -z "$CLAUDE_BIN" ]]; then
    echo "    WARNING: 'claude' not found in PATH — the judge will not run." >&2
    echo "    Install Claude Code, then set CLAUDE_BIN in $CONFIG" >&2
fi
PYTHON="$(command -v python3)"
echo "    python=$PYTHON claude=${CLAUDE_BIN:-<none>}"

echo "==> config ($CONFIG_DIR)"
mkdir -p "$CONFIG_DIR"
if [[ -f "$CONFIG" ]]; then
    echo "    config.env exists, leaving it alone"
else
    install -m 600 "$REPO/config.example.env" "$CONFIG"
    # Bake in what we just discovered so the defaults work unattended.
    [[ -n "$CLAUDE_BIN" ]] && sed -i "s|^CLAUDE_BIN=.*|CLAUDE_BIN=$CLAUDE_BIN|" "$CONFIG"
    echo "    created config.env (0600) — add your BOT_TOKEN next"
fi
if [[ -f "$CONFIG_DIR/criteria.md" ]]; then
    echo "    criteria.md exists, leaving it alone"
else
    cp "$REPO/criteria.example.md" "$CONFIG_DIR/criteria.md"
    echo "    created criteria.md — edit it to tune what counts as dirty"
fi

echo "==> systemd user units ($UNIT_DIR)"
mkdir -p "$UNIT_DIR"
# The unit's PATH needs to cover ffmpeg/curl and claude, which often lives
# outside systemd's narrow default.
UNIT_PATH="/usr/local/bin:/usr/bin:/bin"
[[ -n "$CLAUDE_BIN" ]] && UNIT_PATH="$(dirname "$CLAUDE_BIN"):$UNIT_PATH"
sed -e "s|@REPO@|$REPO|g" \
    -e "s|@PYTHON@|$PYTHON|g" \
    -e "s|@PATH@|$UNIT_PATH|g" \
    "$REPO/systemd/roomcheck.service.in" > "$UNIT_DIR/roomcheck.service"
cp "$REPO/systemd/roomcheck.timer" "$UNIT_DIR/roomcheck.timer"
systemctl --user daemon-reload
systemctl --user enable --now roomcheck.timer
echo "    timer enabled"

# Without lingering, user units stop at logout — so the checks would only run
# while you happen to be signed in.
if [[ "$(loginctl show-user "$USER" -p Linger --value 2>/dev/null)" != "yes" ]]; then
    echo "==> enabling lingering (needs sudo, so timers survive logout)"
    sudo loginctl enable-linger "$USER" || \
        echo "    WARNING: could not enable lingering; checks will stop at logout" >&2
fi

echo
echo "Done. Next:"
echo "  1. Create a bot with @BotFather on Telegram (/newbot), put the token in:"
echo "       $CONFIG"
echo "  2. Message your bot once, then:  $REPO/roomcheck.py setup"
echo "  3. Verify:                       $REPO/roomcheck.py status"
echo "  4. Try it:                       $REPO/roomcheck.py check --dry-run"
echo
echo "Next fire: $(systemctl --user list-timers roomcheck.timer --no-pager | sed -n 2p)"
