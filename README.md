# roomcheck

Photographs your room on a schedule, asks Claude whether it's a mess, and texts
your phone until you clean it.

A check runs at your chosen hours (default noon and 6pm). If the room comes back
dirty you get a photo and a list of what's wrong — then another every hour, with
a fresh photo each time, until a check comes back clean. There is no snooze and
no mute: the hourly run re-judges *before* it notifies, so cleaning the room is
the only way to stop it.

```
🚨 Room's dirty.
• clothes on floor
• plate of food on chair
• headphones and cables on floor
```

## Requirements

- A v4l2 webcam pointed at the room
- `ffmpeg`, `curl`, `python3` — no pip packages, no virtualenv
- [Claude Code](https://claude.com/claude-code) — judging shells out to
  `claude -p`, so it runs on a Claude subscription with no API key
- A Telegram bot (free, 2 minutes with [@BotFather](https://t.me/BotFather))
- systemd (for the timer)

## Install

```bash
git clone https://github.com/chasebrowndev/roomcheck ~/Projects/roomcheck
cd ~/Projects/roomcheck && ./install.sh
```

`install.sh` discovers your `python3` and `claude` paths, generates the systemd
unit from them, copies the config and criteria templates, enables the hourly
timer, and turns on lingering so checks survive logout. Re-running it never
overwrites an existing config.

Then create your bot:

1. Message [@BotFather](https://t.me/BotFather) → `/newbot` → copy the token
2. Put the token in `~/.config/roomcheck/config.env`
3. Send your new bot any message, then run `./roomcheck.py setup` to capture the
   chat ID automatically

## Usage

```bash
./roomcheck.py status            # state, resolved config, next steps
./roomcheck.py check --dry-run   # capture + judge, print verdict, send nothing
./roomcheck.py check --force     # a real check right now, ignoring the schedule
```

`--dry-run` is the one to use while tuning: it exercises the whole pipeline
without touching state or sending anything.

## Tuning

Everything lives in `~/.config/roomcheck/config.env`, re-read on every run.
The keys worth knowing:

| Key | Default | Notes |
|---|---|---|
| `CHECK_HOURS` | `12,18` | When to check while the room is clean |
| `DEVICE` | `/dev/video0` | Find yours with `v4l2-ctl --list-devices` |
| `ROTATE` | `0` | Use `180` for an upside-down camera |
| `WARMUP_FRAMES` | `30` | Raise if photos come out blown out or black |
| `SHOTS` | `3` | Frames per check, judged together |
| `MIN_CONFIDENCE` | `0.6` | Below this, the verdict is discarded |
| `RETAIN_DAYS` | `14` | Photo retention |

What counts as dirty is a prompt, not code — edit
`~/.config/roomcheck/criteria.md`. It's an eight-item checklist with a "2 or
more violations = dirty" threshold. Adjust the items or the threshold to taste.

## How it stays honest

A vision model asked "is this room messy?" will happily give you different
answers for the same room five minutes apart, and a flapping verdict means
alternating "🚨 dirty" / "✅ clean" texts every hour. Three things prevent that:

- **Several frames per check.** One frame is enough for a person walking through
  or a single odd angle to flip the result.
- **A countable rule instead of a vibe.** The criteria file is a checklist with
  an explicit threshold, applied mechanically, rather than "does this look messy".
- **Inconclusive is a real outcome.** A verdict that fails to parse, times out,
  reads `unclear`, or lands under `MIN_CONFIDENCE` changes no state and sends
  nothing. A flaky judge must never be able to start a nag loop it can't stop.

Likewise, the checker refuses to run at all when no bot token is configured —
otherwise it would flip itself to "dirty" and re-judge every hour into the void.

## Files

| Path | What |
|---|---|
| `~/.config/roomcheck/config.env` | Credentials and tuning (mode `0600`) |
| `~/.config/roomcheck/criteria.md` | What counts as dirty — a prompt, edit freely |
| `~/.local/state/roomcheck/state.json` | Current clean/dirty state |
| `~/.local/state/roomcheck/photos/` | Captured frames, pruned by `RETAIN_DAYS` |

Paths honour `XDG_CONFIG_HOME` / `XDG_STATE_HOME`.

## Troubleshooting

```bash
systemctl --user list-timers roomcheck.timer    # when it next fires
journalctl --user -u roomcheck -f               # watch a run
./roomcheck.py status                           # what config it actually resolved
```

**Photos are blown out or black** — raise `WARMUP_FRAMES`; the sensor needs
frames to settle before the keeper.

**"claude not found"** under systemd but fine in your shell — set `CLAUDE_BIN`
to an absolute path; systemd's `PATH` is narrower than a login shell's.

**Nothing happens at the scheduled hour** — the run is silent by design when the
room is already clean. `journalctl` will show the check; only a *dirty* verdict
sends anything.

**Emergency stop.** There's intentionally no mute, but the state file is just a
file: `rm ~/.local/state/roomcheck/state.json` resets to clean and ends the
nagging.

## License

MIT
