# Agent Dashboard for Claude Code

See which of your Claude Code chats are waiting for you, across every project, and jump straight into the one that needs you.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/dashboard-dark.png">
  <img alt="Web dashboard with made-up demo data: plan usage for the 5-hour and weekly windows, a queue of chats waiting for you, an AI summary, and project cards" src="docs/dashboard-light.png">
</picture>

*Screenshots use made-up data from `scripts/demo.py`. The UI text is Thai. It also fits a phone-width window ([screenshot](docs/dashboard-mobile.png)).*

## Why

When you run many Claude Code chats at once, the hard part is not the work. It is noticing which chat stopped and is waiting for a permission click, an answer or the next instruction. This tool watches every chat on your machine and keeps one short queue: **who is waiting for you**.

## What you get

**A Claude Code plugin** that records each chat's real state (working, waiting for a permission, asking, finished) for the dashboard, plus an optional queue pane
- The pane is off by default: type `/agent-board` to open it, or set the plugin's `pane` option to `widget` (a small corner widget in the desktop app that lists only chats needing an answer) or `full` (opens in every chat).
- A chat counts as waiting for you only when it really does: the desktop app's end-of-turn box carries a question, a tool waits for permission, or the reply ends with a question. Chats that finished with nothing pending, and turns woken by a side session or a background task, are folded away at the bottom of the web queue. Each queue row is just the chat name and its question; click anywhere on the row to open that chat in the app, and the next one moves up into the same spot.
- The pane shows only the chats that wait for you. Chats that need a permission or asked a question come first, then chats that finished their turn. The chat you are in is left out.
- Click a row and the Claude desktop app switches to that chat. For chats in a terminal, the row copies the `claude --resume` command instead.
- The status line shows `agent: รอนาย N · ทำงาน M` (waiting for you N · working M).

**A local web dashboard** at http://127.0.0.1:8765, opened with `/agent-web` (the link carries a private token, see Privacy)
- Every project with its chats: state, a 1-hour activity sparkline, the context-window bar, token burn, subagents still running, and work left running in the background.
- Plan usage at the top: how much of the 5-hour and weekly limits is used (account-wide, from the last API response a chat saw), when each window resets, whether you are on pace, and the tokens your chats on this machine used in the same window, split into input, cache writes, cache reads and output, and by model.
- Which chats used this week's quota: a fold-out list under the usage card ranks the top 12 chats on this machine ([screenshot](docs/dashboard-quota.png)). Each chat's share is weighted by API price per model rather than raw tokens, because cache reads are most of the tokens but cost far less. Subagents count toward their parent chat, and a chat that reloaded its whole context many times is flagged. Click a name to open the chat.
- How much of the account's weekly percent came from this machine: the dashboard compares the weekly percent the desktop app records with what this machine spent between readings, fits a percent-per-dollar rate (Fable separately), and shows the rest as "elsewhere" (other computers, the web, the phone). It reads nothing from other machines.
- Project notes from `.claude/worklog.md` and `.hub/board.md`, if your projects keep them.
- An optional AI summary of all projects. It runs `claude -p --model sonnet` only when you press the button, unless you start the server with `open_web.py --auto`.
- Browser notifications with a short beep when a chat joins the queue. Light, dark and auto themes. Works on a phone-width window.

**It knows a turn that ended from work that is still going.** A chat that ended its turn but still has background agents or background commands running is counted as working, because it will continue by itself. A dev server left running in the background (for example `npm run dev`, `http.server`, `serve.py`) never finishes, so it does not hide the chat from the queue; it only adds a `server` tag.

## Privacy

- Reads only local files. Nothing is sent anywhere, except the optional AI summary, which goes through your own `claude` CLI. That call runs with no tools and, when your CLI supports it, `--safe-mode` (your CLAUDE.md, plugins, hooks and MCP servers are not loaded).
- The web server listens on 127.0.0.1 only.
- The page shows excerpts of your chats, so it is locked with a random token stored in `~/.claude/agent-dashboard/token`, which other non-administrator Windows accounts on the same PC cannot read. `/agent-web` and `open_web.py` open `http://127.0.0.1:8765/?t=<token>`; the server swaps the token for a cookie and redirects to `/`. Opening http://127.0.0.1:8765 without it shows a "401" page. Requests from other websites are refused.
- No telemetry.

## Requirements

- Windows 10 or 11. The chat deep links and the start-at-sign-in shortcut are Windows-only. The collector and the web page are plain Python and HTML but are untested on macOS and Linux.
- Python 3.10 or newer on `PATH` as `python` (or set the plugin's `python` option).
- Claude Code with plugin support (built and tested on 2.1.330), in the desktop app or the terminal.
- Edge or Chrome to open the dashboard as an app window (without them, `open_web.py` opens the link in your default browser).

## Install

In any Claude Code chat:

```
/plugin marketplace add tayakorn221/claude-code-agent-dashboard
/plugin install agent-dashboard@agent-dashboard
```

The side pane appears in chats you open after installing. Type `/agent-board` to open it and `/agent-web` to open the web dashboard.

Optional, start the dashboard server when you sign in to Windows (it runs without a window). The plugin is installed in a folder per version, `%USERPROFILE%\.claude\plugins\cache\agent-dashboard\agent-dashboard\<version>\`; run `open_web.py` from any of them:

```powershell
python "$env:USERPROFILE\.claude\plugins\cache\agent-dashboard\agent-dashboard\<version>\open_web.py" --autostart on   # off | status
```

This writes a small launcher, `~/.claude/agent-dashboard/autostart_launcher.py`, and a shortcut in your Startup folder that runs it. At sign-in the launcher starts the newest installed version of the plugin, so an update never leaves an old server running. If you run `python mod\open_web.py --autostart on` from a clone of this repository instead, the launcher keeps using that clone.

Optional, put an **Agent Dashboard** icon on your desktop that opens the dashboard (and starts the server if it is not running):

```powershell
python "$env:USERPROFILE\.claude\plugins\cache\agent-dashboard\agent-dashboard\<version>\open_web.py" --desktop on   # off | status
```

It uses the same kind of launcher, `~/.claude/agent-dashboard/desktop_launcher.py`, so the icon keeps opening the newest installed version. Both shortcuts use the dashboard's icon, copied to `~/.claude/agent-dashboard/icon.ico`.

`open_web.py` also replaces a running server from an older version of the plugin, and `python open_web.py --stop` stops it. Both only touch a process that answers as this dashboard.

## How it works

```
every chat ── plugin hooks ──▶ ~/.claude/agent-status/<session>.json   (real state: working · permission · asking · waiting · ended)
                                          │
~/.claude/projects/*/*.jsonl ─────────────┤   transcripts, read incrementally (offsets cached in %TEMP%)
<projects>/.claude/worklog.md, .hub/ ─────┤
desktop app session index ────────────────┘   to build claude://code/continue?session=local_<id> links
                                          ▼
                                    mod/collect.py  ──▶ one JSON document
                                          │
                 side pane (every 30 s) ◀─┴─▶ mod/server.py ──▶ web page (polls /api/data)
```

The plugin also saves the plan's rate-limit reading (`session.measure`) to `~/.claude/agent-status/_limits.json`. The server counts tokens per window from the transcripts in a background thread: the first pass reads the last 8 days and can take a minute on a busy machine, later passes read only what was added. Each new percent reading is appended to `~/.claude/agent-dashboard/limits-history.jsonl`; together with the history the desktop app keeps in `%LOCALAPPDATA%\Claude-Data\*\plan-usage-history.json`, it gives the intervals used to estimate this machine's share.

| State | Meaning |
|---|---|
| blocked | waiting for you to allow a tool or answer a question |
| waiting | turn finished, waiting for your next message (a final question marks it urgent) |
| working | running, or finished its turn but background work is still going |
| recent / idle | quiet for a while |

## Configuration

Environment variables (all optional):

| Variable | Default | Purpose |
|---|---|---|
| `CLAUDE_CONFIG_DIR` | `~/.claude` | Claude Code config folder |
| `AGENT_DASH_ROOT` | `~/Documents` | main folder that holds your projects (for worklog and hub files) · any other folder you have opened a Claude Code chat in is added on its own, with its worktrees folded into it |
| `AGENT_DASH_STATUS_DIR` | `<config>/agent-status` | where the plugin writes chat states |
| `AGENT_DASH_STATE_DIR` | `<config>/agent-dashboard` | server log, saved summary, page token, autostart launcher |
| `AGENT_DASH_APP_DATA` | `%LOCALAPPDATA%\Claude-Data` | desktop app data, for deep links |
| `AGENT_DASH_BROWSER` | Edge, then Chrome | browser used for the app window |
| `CLAUDE_BIN` | found on `PATH` or in the app folder | `claude` CLI for the AI summary |

Plugin options (`/plugin` → agent-dashboard → configure): `pane` (`off` · `widget` · `full`), `python`, `root`, `refreshSeconds`, `collectPath`.

## Try it without your data

```
python scripts/demo.py        # http://127.0.0.1:8766, made-up projects and chats
```

## Caveats

- It depends on undocumented internals that can change with any Claude Code update: the transcript record format, the desktop app's session index and its `claude://code/continue` link, and the plugin API.
- Background work is detected from transcript records. A command left running after the app closes leaves no "finished" record, so time limits apply: agents count for at most 6 hours (30 minutes without activity), commands for 2 hours. Server detection uses a pattern list in `mod/collect.py` (`SERVER_RE`).
- Usage percentages come from the last chat that got an API response. With no chat active, the page keeps the last reading and says when it was taken; after a window resets the percent stays empty until the next response. Token counts cover this machine only, not chats on other computers or claude.ai.
- This machine's share of the weekly percent is an estimate. It needs at least 3 intervals in which this machine spent $20 or more (API prices); until then the chat list falls back to each chat's share of this machine's spend times the account percent. Use elsewhere at the same time skews it, so the card shows how many intervals it used and the average error.
- Tested on one Windows 11 machine.

## Development

```
claude plugin validate mod
claude plugin test mod                      # plugin tests
python -m unittest discover -s tests        # collector tests
python scripts/demo.py                      # UI with made-up data
```

## License

MIT. Not affiliated with or endorsed by Anthropic.

---

### ภาษาไทย (สั้น ๆ)

แดชบอร์ดบอกว่าแชต Claude Code ตัวไหนในทุกโปรเจกต์กำลังรอเรา: แผงข้างแชตโชว์เฉพาะคิวที่รอ (กดชื่อแล้วแอปสลับไปแชตนั้น) และหน้าเว็บในเครื่องที่ 127.0.0.1:8765 โชว์ภาพรวมทั้งหมด พร้อมการใช้แพ็กเกจรอบ 5 ชั่วโมง/สัปดาห์ โทเค็นที่ใช้ แชตไหนกินโควตาสัปดาห์นี้ และเครื่องนี้ใช้ไปกี่ % ของทั้งบัญชี (เปิดด้วย `/agent-web` — ลิงก์มีรหัสกันบัญชี Windows อื่นในเครื่องเดียวกัน) อ่านแค่ไฟล์ในเครื่อง ไม่ส่งข้อมูลออก ติดตั้งด้วยสองคำสั่ง `/plugin` ข้างบน · ลองดูหน้าตาด้วยข้อมูลสมมติ: `python scripts/demo.py`
