import { atom, read, update } from 'claude-code'
import type { EngineInterface, PluginOptions, Register, RenderSurface, SessionRateLimit, Timer } from 'claude-code'

import type { QueueRow, SelfStatus, SessionState, Snapshot } from '../types'

const PANE = 'agent-dashboard'
const TITLE = 'Agent · คิวรอนาย'

// ---------- ตั้งค่า (userConfig ใน plugin.json · แก้ได้ในเมนู config ของ plugin) ----------
// collectPath ว่าง = collect.py ที่มากับ mod (${$.plugin.root}/collect.py)
// status_dir = ที่ที่ collect.py อ่านไฟล์สถานะ: จำไว้ใน $.store ข้ามการโหลด · ถาม collect.py --paths ยืนยันทุกครั้งที่โหลด
// pane: off = ไม่เปิดแผงเอง (หน้าเว็บเป็นหลัก · /agent-board ยังเปิดได้) · widget = ชิ้นเล็กในแอป · full = แผงเต็มทุกแชต
type PaneMode = 'off' | 'widget' | 'full'
type Config = { python: string; collect: string; root: string; everyMs: number; pane: PaneMode }
const cfg: Config = { python: 'python', collect: '', root: '', everyMs: 30_000, pane: 'off' }
const STATUS_DIR_KEY = 'statusDir'
let statusDir = ''

export function readConfig(options: PluginOptions): Config {
  const str = (k: string) => (typeof options[k] === 'string' ? String(options[k]).trim() : '')
  const sec = typeof options.refreshSeconds === 'number' ? options.refreshSeconds : 30
  return {
    python: str('python') || 'python',
    collect: str('collectPath'),
    root: str('root'),
    everyMs: Math.max(10, sec) * 1000,
    pane: options.pane === 'widget' || options.pane === 'full' ? options.pane : 'off',
  }
}

function collectArgv($: EngineInterface, ...extra: string[]): string[] {
  if (!cfg.collect) cfg.collect = `${$.plugin.root}/collect.py`
  return [cfg.python, cfg.collect, ...(cfg.root ? ['--root', cfg.root] : []), ...extra]
}
// tool ที่หยุดรอผู้ใช้ (ถามคำถาม · ขออนุมัติแผน)
const ASK_TOOLS = ['AskUserQuestion', 'ExitPlanMode']
// ห้าม hook tool.call / tool.run แบบทุก tool: hook ที่อาจ match tool ไหน (แม้แค่ส่ง next(e) ต่อ) ปิดการย้าย tool นั้น
// ไปเบื้องหลังและ output สดของมัน (types: tool.run) → tool.run จับเฉพาะ tool ที่ไม่มีของพวกนั้น
// Bash · PowerShell · Agent · MCP: กล่องขออนุญาตปิดตอน tool จบ (classic.PostToolUse*) แทน — ช้ากว่า แต่ไม่ทำแชตเสียของ
const NOT_STREAMING = /^(?!(?:Bash|PowerShell|Agent|Task)$)(?!mcp__)/

// matcher ที่คีย์ด้วย tool: tsc กระจาย type ของ tool ทุกตัวที่ต่ออยู่ (รวม MCP — เครื่องที่ต่อหลายร้อยตัวได้ TS2589
// หรือหน่วยความจำหมด) → 2 hook นี้ใส่ type เอง + @ts-ignore บรรทัดลงทะเบียน (engine อ่าน matcher ตามเดิม)
type ToolEvent = { readonly tool: string; readonly tool_use_id?: string }
type ToolNext = (e: ToolEvent) => Promise<unknown>

const EMPTY: Snapshot = { generated: '', queue: [], workingIds: [], error: '' }
// เปลี่ยนโครงข้อมูลแล้ว → เปลี่ยน tag ให้ค่าที่รุ่นก่อนเก็บไว้ถูกทิ้ง
const snapshot = atom({ plugin: 'agent-dashboard', key: 'snapshot' } as const, EMPTY, {
  shape: 'snapshot-4',
})
// error ล่าสุดของการเขียนไฟล์สถานะ (แผงโชว์ · state ยังอยู่เพราะ type ใน types/index.d.ts บังคับ)
const self = atom({ plugin: 'agent-dashboard', key: 'self' } as const, { state: '', error: '' } as SelfStatus, {
  shape: 'self-2',
})

type RawSession = {
  id: string
  title?: string | null
  state: SessionState
  age_sec: number
  state_age_sec?: number
  last_assistant?: string
  first_user?: string
  reason?: string
  resume?: string
  question?: boolean | string
  settled?: boolean // จบงานแล้วไม่มีอะไรรอ (collect.py judge_turn) — ไม่ใช่รอนาย
  app_id?: string
}
type Raw = {
  generated: string
  projects: { name: string; sessions: RawSession[] }[]
}

// บรรทัดท้ายที่มีเนื้อ (คำถามมักอยู่ท้ายคำตอบ)
export const lastLine = (s: string | undefined, max = 140): string => {
  const t =
    (s ?? '')
      .split('\n')
      .map(l => l.replace(/^[-*#>\s]+/, '').replace(/\*\*|`/g, '').trim())
      .filter(Boolean)
      .pop() ?? ''
  return t.length > max ? `…${t.slice(-max)}` : t
}

// แปลง JSON ของ collect.py เป็นคิวรอนาย (แชตที่ blocked / จบเทิร์นที่ยังรอนาย) · ด่วนก่อน แล้วใหม่ก่อน
// จบงานแล้วไม่มีอะไรรอ (settled) ไม่เข้าคิว — ผู้ใช้กดเข้าไปแล้วไม่มีอะไรให้ทำ (2 ธ.ค. 69)
// เก็บคิวทั้งหมด — ตัดตามที่ว่างตอนวาด (นับรวมยังถูก และบอก "+N" ได้)
export function toSnapshot(raw: Raw): Snapshot {
  const queue = raw.projects
    .flatMap(p =>
      p.sessions
        .filter(s => s.state === 'blocked' || (s.state === 'waiting' && !s.settled))
        .map(
          (s): QueueRow => ({
            id: s.id,
            appId: s.app_id ?? '',
            project: p.name,
            title: s.title || s.first_user?.slice(0, 60) || s.id.slice(0, 8),
            state: s.state, // ไม่มีใครอ่าน · type ใน types/index.d.ts ยังบังคับ
            urgent: s.state === 'blocked' || Boolean(s.question),
            ageSec: s.state_age_sec ?? s.age_sec,
            reason: s.reason ?? '',
            tail: lastLine(s.last_assistant),
            resume: s.resume ?? '',
          }),
        ),
    )
    .sort((a, b) => Number(b.urgent) - Number(a.urgent) || a.ageSec - b.ageSec)
  const workingIds = raw.projects.flatMap(p => p.sessions.filter(s => s.state === 'working').map(s => s.id))
  return { generated: raw.generated, queue, workingIds, error: '' }
}

export function ago(sec: number): string {
  if (sec < 90) return `${sec} วิ`
  if (sec < 5400) return `${Math.round(sec / 60)} นาที`
  if (sec < 172800) return `${Math.round(sec / 3600)} ชม.`
  return `${Math.round(sec / 86400)} วัน`
}

// คิวและตัวนับ "ทำงาน" ที่ไม่นับแชตนี้เอง (กำลังดูอยู่แล้ว)
const othersOf = (snap: Snapshot) => snap.queue.filter(r => r.id !== sid)
const othersWorking = (snap: Snapshot) => snap.workingIds.filter(id => id !== sid).length

export function statusLine(queue: QueueRow[], working: number): string | undefined {
  const parts: string[] = []
  if (queue.length) parts.push(`รอนาย ${queue.length}`)
  if (working) parts.push(`ทำงาน ${working}`)
  return parts.length ? `agent: ${parts.join(' · ')}` : undefined
}
// collect.py พัง → ห้ามค้างตัวเลขเก่า
export const STATUS_FAILED = 'agent: อ่านคิวไม่ได้ (ดูในแผง)'

// แบ่งที่ว่างของแผงให้ทุกหมวดตั้งแต่ต้น (ด่วนก่อน) · counts = จำนวนแถวต่อหมวด · room = บรรทัดที่เหลือให้หมวดทั้งหมด
// ทุกหมวดที่มีแถวได้หัวเสมอ (เว้น 1 + ชื่อ 1) และจองบรรทัด "+ อีก N แชต" ไว้ · แถวละ 2 บรรทัด
// รอบแรกให้หมวดละ 1 แถว รอบสองเติมตามลำดับ · แถวสุดท้ายของหมวดคืนบรรทัด "+N" ที่จองไว้ (วาดครบก็ไม่ต้องบอก)
// ที่ไม่พอแม้แต่หัว → ยังวาดหัว + "+N" ครบทุกหมวด (แผงเลื่อนได้) — ตัวเลขที่เห็นรวมกันต้องเท่าหัวแผงเสมอ
export function fitRows(counts: readonly number[], room: number): number[] {
  const shown = counts.map(() => 0)
  let left = room - 3 * counts.filter(n => n > 0).length
  for (const cap of [1, Infinity]) {
    counts.forEach((n, i) => {
      let k = shown[i] ?? 0
      while (k < Math.min(n, cap)) {
        const cost = k + 1 === n ? 1 : 2
        if (cost > left) break
        left -= cost
        k++
      }
      shown[i] = k
    })
  }
  return shown
}

// ---------- สถานะจริงของแชตนี้ → <status_dir>/<session>.json (collect.py อ่าน) ----------
// สถานะคำนวณจากข้อเท็จจริงชุดเดียว (live) ทุกครั้งที่เขียน — ไม่มีใครเขียนสถานะเอาเอง:
//   มีคำถามค้าง → asking · มีกล่องขออนุญาตค้าง (รวมของ subagent) → permission · กลางเทิร์น → working · อื่น ๆ → waiting

type LiveState = 'working' | 'waiting' | 'permission' | 'asking'
type Ask = { tool: string; agentId?: string; shown: boolean }

let sid = ''
let cwd = ''
let turnOpen = false // อยู่กลางเทิร์นหลักไหม (นับตั้งแต่ก่อน activate ด้วย — แอปอาจเกาะกลางเทิร์น)
// tool_use_id → คำขออนุญาต · tool.check บอกแค่ "ask" (โหมด auto อาจให้ classifier ตัดสินโดยไม่ถามใคร)
// shown = มีคนถูกถามจริง (classic.PermissionRequest ยิง = ถึงกล่องขออนุญาต/host แล้ว ผ่าน classifier มาแล้ว)
const asks = new Map<string, Ask>()
const asking: string[] = [] // ASK_TOOLS ที่กำลังรอคำตอบ (ชื่อ tool)
let lastTurn: Record<string, unknown> = { answerTail: '' } // ของเทิร์นหลักล่าสุด — ติดไปกับทุก "waiting"
let lastKey = '' // สถานะ+tool ที่เขียนล่าสุด (ไม่เปลี่ยน = ไม่เขียนซ้ำ · since ไม่ขยับ)

function live(): { state: LiveState; extra: Record<string, unknown> } {
  const shown = [...asks.values()].filter(a => a.shown)
  if (asking.length) return { state: 'asking', extra: { tool: asking.at(-1) } }
  if (shown.length) return { state: 'permission', extra: { tool: shown.at(-1)?.tool } }
  if (turnOpen) return { state: 'working', extra: {} }
  return { state: 'waiting', extra: lastTurn }
}

// เขียนสถานะตอนนี้ถ้าเปลี่ยน · refreshWaiting = จบเทิร์นใหม่ ต้องเขียน answerTail ใหม่แม้เดิมก็ waiting อยู่
function sync($: EngineInterface, refreshWaiting = false): void {
  if (!cwd) return
  const { state, extra } = live()
  const key = `${state}|${String(extra.tool ?? '')}`
  if (key === lastKey && !(refreshWaiting && state === 'waiting')) return
  lastKey = key
  void writeStatus($, state, extra)
}

// ทิ้งคำขอของ loop หนึ่ง (agentId ว่าง = loop หลัก) — loop จบแล้วกล่องของมันก็ไม่ค้าง (กันรั่วตลอดกาล)
function dropAsks(agentId: string | undefined): void {
  for (const [id, a] of asks) if (a.agentId === agentId) asks.delete(id)
}

function settle($: EngineInterface, id: string | undefined): void {
  if (id && asks.delete(id)) sync($)
}

// หา status_dir (ครั้งเดียวต่อการโหลด · หลายคนรอพร้อมกันได้)
// ค่าที่จำไว้ใน $.store ใช้ได้ทันที (session.end ไม่ต้องรอ python) แล้วถาม collect.py ยืนยันอยู่เบื้องหลัง
let pathsPromise: Promise<void> | undefined
function resolvePaths($: EngineInterface): Promise<void> {
  pathsPromise ??= (async () => {
    const kept = await $.store.get(STATUS_DIR_KEY).catch(() => undefined)
    if (typeof kept === 'string' && kept !== '') {
      statusDir = kept
      void askPaths($).catch(() => undefined)
      return
    }
    await askPaths($)
  })().catch(err => {
    pathsPromise = undefined // พลาด → รอบหน้าถามใหม่
    throw err
  })
  return pathsPromise
}

async function askPaths($: EngineInterface): Promise<void> {
  const r = await $.process.run(collectArgv($, '--paths'), { timeoutMs: 20_000, env: { PYTHONIOENCODING: 'utf-8' } })
  if (r.exitCode !== 0) throw new Error(`collect.py --paths exit ${r.exitCode}: ${r.stderr.slice(-200)}`)
  statusDir = String((JSON.parse(r.stdout) as { status_dir: string }).status_dir)
  await $.store.set(STATUS_DIR_KEY, statusDir).catch(() => undefined)
}

// เขียนเรียงคิว: สถานะที่ส่งทีหลังต้องลงไฟล์ทีหลังเสมอ (ไม่งั้น "waiting" เก่าทับ "working" ใหม่ได้)
// epoch: session.end ขยับ → งานที่ค้างคิวของ session เก่าถูกทิ้ง (ห้ามลงทับ "ended" · ห้ามไปเขียนไฟล์ของ id ใหม่หลัง /clear)
let writeChain: Promise<void> = Promise.resolve()
let writing: Promise<unknown> = Promise.resolve() // fs.write ที่กำลังลงไฟล์
let epoch = 0
let lastError = ''

async function setError($: EngineInterface, error: string): Promise<void> {
  if (error === lastError) return
  lastError = error
  await update($, self, s => ({ ...s, error })).catch(() => undefined)
}

function writeStatus($: EngineInterface, state: LiveState, extra: Record<string, unknown>): Promise<void> {
  const at = epoch
  writeChain = writeChain.then(async () => {
    try {
      const id = sid || (await $.session.id())
      if (at !== epoch) return
      sid = id // ตั้งก่อนรอ python: แผง/บรรทัดสถานะใช้ตัดแชตนี้ออกจากคิว
      await resolvePaths($)
      const body = { id, cwd, state, since: await $.clock.now(), ...extra }
      if (at !== epoch) return
      writing = $.fs.write(`${statusDir}/${id}.json`, JSON.stringify(body))
      await writing
      await setError($, '')
    } catch (err) {
      // เขียนสถานะพลาด ห้ามทำให้แชตสะดุด — แค่โชว์ในแผง
      await setError($, String(err).slice(0, 240))
    }
  })
  return writeChain
}

// ยันแล้วว่ามี _limits.json → ต่อจากนี้เขียนเฉพาะตอนค่าขยับ (ไม่ถามดิสก์ทุกเทิร์น)
let limitsOnDisk = false

// moved = event บอกว่าค่าขยับ · ไม่ขยับแต่ยังไม่มีไฟล์ก็เขียน: ติดตั้งใหม่กลางแชตที่ได้ค่าไปก่อนปลั๊กอินโหลด
// จะไม่มี event "ขยับ" จนหน้าต่างไหนขยับเต็มจุด (เจอตอนติดตั้งเครื่องที่สอง 1 ธ.ค. 69 — หน้าเว็บว่างอยู่ครึ่งชั่วโมง)
async function writeLimits($: EngineInterface, rateLimits: readonly SessionRateLimit[], moved: boolean): Promise<void> {
  try {
    if (!moved && limitsOnDisk) return
    await resolvePaths($)
    const file = `${statusDir}/_limits.json`
    if (!moved && (limitsOnDisk = await $.fs.exists(file))) return
    const at = await $.clock.now()
    await $.fs.write(file, JSON.stringify({ at, rateLimits }))
    limitsOnDisk = true
  } catch {
    // ไม่ได้ก็แค่หน้าเว็บโชว์ค่าเก่า — ไม่ใช่เรื่องที่ต้องเตือนในแผง
  }
}

// ---------- ดึงข้อมูลทุกโปรเจกต์ ----------

let busy = false
let again = false // กดรีเฟรชตอนรอบอื่นวิ่งอยู่ → สแกนใหม่ทันทีที่รอบนั้นจบ (รอบที่วิ่งอาจใช้แคชเก่า)

async function refresh($: EngineInterface, force = false): Promise<void> {
  if (busy) {
    again ||= force
    return
  }
  busy = true
  const failed = async (msg: string) => {
    await update($, snapshot, s => ({ ...s, error: msg }))
    $.ui.status(STATUS_FAILED)
  }
  try {
    const age = force ? '0' : String(Math.max(5, cfg.everyMs / 1000 - 5))
    const r = await $.process.run(collectArgv($, '--max-age', age), {
      timeoutMs: 60_000,
      env: { PYTHONIOENCODING: 'utf-8' },
    })
    if (r.exitCode !== 0) return await failed(`collect.py exit ${r.exitCode}: ${r.stderr.slice(-300)}`)
    const snap = toSnapshot(JSON.parse(r.stdout) as Raw)
    await update($, snapshot, () => snap)
    $.ui.status(statusLine(othersOf(snap), othersWorking(snap)))
  } catch (err) {
    await failed(String(err).slice(0, 300))
  } finally {
    busy = false
    if (again) {
      again = false
      void refresh($, true)
    }
  }
}

async function copyResume($: EngineInterface, text: string, surface: RenderSurface): Promise<void> {
  if (!text) return
  // คัดลอกไม่ได้ (ไม่มี clipboard / หน้าจอปฏิเสธ) → โชว์คำสั่งใน toast ให้ก๊อปเอง
  const r = await $.ui.copy({ text, surface }).catch(() => undefined)
  $.ui.toast(r?.isCopied ? 'คัดลอกคำสั่ง resume แล้ว — วางใน PowerShell' : text)
}

// แชตในแอป desktop เปิดตรงด้วยลิงก์ claude://code/continue?session=local_… (ลองแล้วพาไปถึงแชตจริง)
// rundll32 url.dll = ShellExecute ของลิงก์ ไม่ต้องผ่าน cmd (ไม่มีปัญหา quote) · แชตใน terminal → คัดลอก resume
export const chatUrl = (appId: string) => `claude://code/continue?session=${encodeURIComponent(appId)}`
// ลิงก์เปิดแอปบนเครื่องนี้ — กดจากที่อื่น (มือถือ) จะไปเด้งบนคอมที่ไม่มีใครดู → คัดลอก resume ลง surface ที่กดแทน
const OPENS_HERE: readonly string[] = ['desktop', 'terminal']

async function goTo($: EngineInterface, row: QueueRow, surface: RenderSurface): Promise<void> {
  if (!row.appId || !OPENS_HERE.includes(surface)) return copyResume($, row.resume, surface)
  try {
    const r = await $.process.run(['rundll32.exe', 'url.dll,FileProtocolHandler', chatUrl(row.appId)], { timeoutMs: 10_000 })
    if (r.exitCode !== 0) throw new Error(`rundll32 exit ${r.exitCode}`)
  } catch (err) {
    $.ui.toast(`เปิดแชตไม่ได้ (${String(err).slice(0, 80)}) — คัดลอก resume แทน`)
    await copyResume($, row.resume, surface)
  }
}

// ---------- หน้าเว็บ (แบบ B) ----------
// open_web.py เปิด server แยกตัว (ปิดแชตแล้วยังอยู่) + หน้าต่างเบราว์เซอร์แบบแอป

async function openWeb($: EngineInterface): Promise<string> {
  const argv = [cfg.python, `${$.plugin.root}/open_web.py`, ...(cfg.root ? ['--root', cfg.root] : [])]
  try {
    const r = await $.process.run(argv, { timeoutMs: 45_000, env: { PYTHONIOENCODING: 'utf-8' } })
    const line = r.stdout.trim().split('\n').pop() ?? ''
    if (!line.startsWith('{')) return `open_web.py exit ${r.exitCode}: ${r.stderr.slice(-200)}`
    return String((JSON.parse(line) as { message: string }).message)
  } catch (err) {
    return `เปิดหน้าเว็บไม่ได้: ${String(err).slice(0, 200)}`
  }
}

// ---------- เริ่มนับแชตนี้ ----------
// แอป desktop รัน Claude Code ผ่าน SDK → isInteractive = false เหมือน claude -p
// ตัวแยกจริงคือ "มีหน้าจอเกาะไหม": -p ไม่มีวันมี · แอปเกาะตอนขอวาดครั้งแรก (session.attach)
// (โหลดใหม่ = register รันใน environment ใหม่ ตัวแปรระดับ module เริ่มจากค่าตั้งต้นเอง)

let timer: Timer | undefined
let startCwd = ''

async function inDesktopApp($: EngineInterface): Promise<boolean> {
  try {
    return (await $.env.get('CLAUDE_CODE_ENTRYPOINT')) === 'claude-desktop'
  } catch {
    return false
  }
}

async function activate($: EngineInterface): Promise<void> {
  if (cwd) return
  cwd = startCwd || (await $.session.cwd())
  sync($)
  timer?.cancel()
  void refresh($)
  timer = $.clock.every(cfg.everyMs, () => void refresh($))
}

export const register: Register = (on, options) => {
  Object.assign(cfg, readConfig(options))

  on('session.start', async ($, e, next) => {
    startCwd = e.cwd
    await $.command.register({
      name: 'agent-board',
      description: 'เปิดแผงคิวแชตที่รอนาย ทุกโปรเจกต์ (กดชื่อแชตเพื่อเปิดแชตนั้น)',
    })
    await $.command.register({
      name: 'agent-web',
      description: 'เปิดหน้าเว็บแดชบอร์ด + AI สรุป (เปิด server ให้ถ้ายังไม่รัน)',
    })
    if (cfg.pane !== 'off') void $.ui.open({ id: PANE, title: TITLE, ...(cfg.pane === 'widget' ? { placement: 'widget' as const } : {}) })
    // เริ่มเขียนสถานะ/สแกนเฉพาะแชตที่มีคนอยู่: REPL · มีหน้าจอเกาะแล้ว (hot reload กลางแชต) · แอปเดสก์ท็อป
    // แอปรันผ่าน SDK (isInteractive false · surface null เหมือน -p) และจะเกาะ (session.attach) ก็ต่อเมื่อขอวาดอะไรสักอย่าง
    // → ไม่เปิดแผงแล้วต้องดูจาก env ที่แอปตั้งให้ CLI แทน · -p / Agent SDK ไม่ใช่ค่านี้ จึงยังไม่เริ่ม
    if (e.isInteractive || (await $.session.surfaces()).length > 0 || (await inDesktopApp($))) await activate($)
    return next(e)
  })

  on('session.attach', async ($, e, next) => {
    const r = await next(e)
    await activate($)
    return r
  })

  // ---- จังหวะของแชตนี้ (เทิร์นของ subagent ไม่เปิด/ปิดเทิร์นหลัก: agentId) ----
  on('turn.start', async ($, e, next) => {
    if (!e.agentId) {
      turnOpen = true
      dropAsks(undefined) // เทิร์นใหม่ = คำขอ/คำถามของ loop หลักรอบก่อนจบไปแล้ว
      asking.length = 0
      sync($)
    }
    return next(e)
  })

  on('turn.complete', async ($, e, next) => {
    const r = await next(e)
    // loop นี้จบ → กล่องของมันปิดตาม · ของ subagent ตัวอื่น (งานเบื้องหลัง) ยังค้างได้หลังเทิร์นหลักจบ
    dropAsks(e.agentId)
    if (!e.agentId) {
      turnOpen = false
      lastTurn = { answerTail: e.answer.slice(-240), aborted: e.isAborted, reason: e.reason, durationMs: e.durationMs }
    }
    sync($, !e.agentId)
    return r
  })

  // ขออนุญาต: จดไว้ก่อน (ต้องมี tool_use_id · ไม่ใช่ op หรือคำถามจากปลั๊กอินอื่น) — ยังไม่ใช่ "รอนาย"
  // tool.check ยิงก่อนโหมดตัดสิน: โหมด auto ให้ classifier ปล่อยผ่านได้โดยไม่ถามใคร
  // ASK_TOOLS ขึ้น "asking" ที่ tool.call แล้ว — ไม่นับเป็น permission
  on('tool.check', async ($, e, next) => {
    const r = await next(e)
    if (r.decision === 'ask' && e.tool_use_id && !e.op && !ASK_TOOLS.includes(e.tool)) {
      asks.set(e.tool_use_id, { tool: e.tool, agentId: e.agentId, shown: false })
    }
    return r
  })

  // กล่องขออนุญาตขึ้นจริง (หลัง rules/โหมด/classifier · ของ subagent ก็นับ — รอผู้ใช้เหมือนกัน)
  // input ไม่มี tool_use_id → จับคู่กับที่จดไว้ด้วยชื่อ tool + agent
  on('classic.PermissionRequest', async ($, e, next) => {
    const hit = [...asks.values()].find(a => !a.shown && a.tool === e.tool_name && a.agentId === e.agent_id)
    if (hit) {
      hit.shown = true
      sync($)
    }
    return next(e)
  })

  // อนุญาตแล้ว tool กำลังจะรัน → ไม่ได้รอผู้ใช้แล้ว (ไม่ต้องรอ tool รันจบ) · เฉพาะ tool ที่ไม่ย้ายไปเบื้องหลัง/ไม่สตรีม
  // @ts-ignore TS2589 — ดูหมายเหตุที่ ToolEvent
  on('tool.run', { tool: NOT_STREAMING }, async ($: EngineInterface, e: ToolEvent, next: ToolNext) => {
    settle($, e.tool_use_id)
    return next(e)
  })
  // ที่เหลือ (Bash · Agent · MCP …) ปิดกล่องตอน tool จบ / ล้ม — hook classic แค่ฟัง ไม่ครอบการรัน
  on('classic.PostToolUse', async ($, e, next) => {
    settle($, e.tool_use_id)
    return next(e)
  })
  on('classic.PostToolUseFailure', async ($, e, next) => {
    settle($, e.tool_use_id)
    return next(e)
  })
  // ทั้งชุดของ loop นี้จบแล้ว (รวมตัวที่ผู้ใช้กดปฏิเสธ) ก่อนถามโมเดลรอบต่อไป → ไม่มีกล่องค้างใน loop นี้แล้ว
  on('classic.PostToolBatch', async ($, e, next) => {
    dropAsks(e.agent_id)
    sync($)
    return next(e)
  })

  // @ts-ignore TS2589 — ดูหมายเหตุที่ ToolEvent
  on('tool.call', { tool: ASK_TOOLS }, async ($: EngineInterface, e: ToolEvent, next: ToolNext) => {
    asking.push(e.tool)
    sync($)
    try {
      return await next(e)
    } finally {
      const i = asking.indexOf(e.tool)
      if (i >= 0) asking.splice(i, 1)
      sync($) // คำนวณใหม่: กล่องของ subagent อาจยังค้าง → ยัง permission ไม่ใช่ working
    }
  })

  // ลิมิตแพ็กเกจ (5 ชม. / สัปดาห์) จากคำตอบล่าสุดของ API → <status_dir>/_limits.json ให้หน้าเว็บ (mod/limits.py)
  // เป็นค่าของทั้งบัญชี: แชตไหนเขียนทีหลังก็คือค่าที่ใหม่กว่า · ยิงหลังจบทุกเทิร์นหลัก ค่าจึงมาจากคำตอบล่าสุดเสมอ
  on('session.measure', async ($, e, next) => {
    const r = await next(e)
    if (cwd && e.rateLimits.length) void writeLimits($, e.rateLimits, e.changed.includes('rateLimits'))
    return r
  })

  // ปิดแชต: ทั้ง chain มีเวลารวม ~1.5 วิ (next.budget) → เขียน "ended" ตรง ๆ ไม่ต่อคิว ไม่ spawn python
  // ยังไม่รู้ status_dir (python ยังไม่ตอบ) → ข้าม · collect.py ดูจาก transcript แทน
  on('session.end', async ($, e, next) => {
    epoch++ // งานเขียนที่ค้างคิวของ session นี้ทิ้งหมด — ไม่มีอะไรลงทับ "ended"
    const dir = statusDir
    if (cwd && dir && next.budget.remainingMs > 250) {
      try {
        await writing.catch(() => undefined) // ตัวที่กำลังลงไฟล์อยู่ให้ลงก่อน
        const body = { id: e.sessionId, cwd, state: 'ended', since: await $.clock.now(), endReason: e.reason }
        await $.fs.write(`${dir}/${e.sessionId}.json`, JSON.stringify(body))
      } catch {
        // กำลังปิด ไม่มีที่ให้โชว์ error
      }
    }
    // /clear หรือ resume: process ไปต่อด้วย session id ใหม่ → ถามใหม่ตอนเขียนครั้งหน้า
    sid = ''
    turnOpen = false
    asks.clear()
    asking.length = 0
    lastTurn = { answerTail: '' }
    lastKey = ''
    return next(e)
  })

  on('command.run', { command: 'agent-board' }, async $ => {
    await $.ui.open({ id: PANE, title: TITLE })
    await activate($)
    void refresh($, true)
    return { text: 'เปิดแผงคิวรอนายแล้ว' }
  })

  on('command.run', { command: 'agent-web' }, async $ => ({ text: await openWeb($) }))

  // แผงข้างแชต = คิวรอนายอย่างเดียว (ไม่นับแชตนี้) · กดแถว = เปิดแชตนั้น · ภาพรวมทั้งหมดอยู่ในหน้าเว็บ
  on('ui.render', { component: 'Pane', requestId: PANE }, async ($, e) => {
    const { Box, Text, Button } = $.ui.resolve(e)
    const snap = await read($, snapshot)
    const me = await read($, self)
    const time = snap.generated ? snap.generated.slice(11, 16) : '—'
    const queue = othersOf(snap)
    const urgent = queue.filter(r => r.urgent)
    const plain = queue.filter(r => !r.urgent)
    // ที่ว่างของแผง = bodyRows (ไม่ใช่ทั้งหน้าจอ) ลบส่วนคงที่: หัว 2 · error ละ 1 · ท้ายแผง 2 (เว้น + บรรทัดบอกวิธีกด)
    const fixed = 2 + (snap.error ? 1 : 0) + (me.error ? 1 : 0) + (queue.length ? 2 : 0)
    const [nUrgent = 0, nPlain = 0] = fitRows([urgent.length, plain.length], e.props.scroll.bodyRows - fixed)
    const row = (r: QueueRow) => (
      <Box key={r.id} flexDirection="column">
        <Button key={`q-${r.id}`} plain onPress={press => goTo($, r, press.surface)}>
          <Text wrap="truncate">
            <Text color={r.urgent ? 'error' : 'warning'}>{r.urgent ? '■' : '◆'}</Text> {r.title}
            <Text dimColor>
              {' '}
              · {r.project} · {ago(r.ageSec)}
            </Text>
          </Text>
        </Button>
        <Text dimColor wrap="truncate">
          {'  '}
          {r.urgent ? [r.reason, r.tail].filter(Boolean).join(' — ') : r.tail || r.reason}
        </Text>
      </Box>
    )
    // วาดเท่าที่ fitRows ให้ (แถวละ 2 บรรทัด) · ที่เหลือบอกเป็นตัวเลข หมวดละบรรทัด
    const section = (name: string, rows: QueueRow[], n: number) => {
      const rest = rows.length - n
      return [
        ...rows.slice(0, n).map(row),
        rest > 0 ? (
          <Text key={`more-${name}`} dimColor>
            {'  '}+ อีก {rest} แชต — ดูในหน้าเว็บ
          </Text>
        ) : null,
      ]
    }
    const loading = snap.generated === '' && snap.error === ''

    // ชิ้นเล็ก (widget ในแอป): อ่านแวบเดียว · แค่ตัวเลข + แชตที่ต้องตอบ/อนุญาต · ไม่โชว์กลุ่มจบเทิร์น
    // คลิกอาจไม่ถึงชิ้นเล็ก (types: Pane placement) — แถวยังเป็นปุ่ม ถ้าถึงก็เปิดแชตได้
    if (e.props.placement === 'widget') {
      const room = Math.max(0, e.props.scroll.bodyRows - 1 - (snap.error ? 1 : 0) - (me.error ? 1 : 0))
      const shown = urgent.slice(0, Math.min(3, room))
      return (
        <Box flexDirection="column">
          <Text bold wrap="truncate" color={urgent.length ? 'error' : 'success'}>
            {loading ? 'กำลังอ่านข้อมูล…' : urgent.length ? `ต้องตอบ ${urgent.length}` : 'ไม่มีแชตต้องตอบ'}
            <Text dimColor> · ทำงาน {othersWorking(snap)}</Text>
          </Text>
          {snap.error !== '' && (
            <Text color="error" wrap="truncate">
              {snap.error}
            </Text>
          )}
          {me.error !== '' && (
            <Text color="error" wrap="truncate">
              เขียนสถานะแชตนี้ไม่ได้
            </Text>
          )}
          {shown.map(r => (
            <Button key={`q-${r.id}`} plain onPress={press => goTo($, r, press.surface)}>
              <Text wrap="truncate">
                <Text color="error">■</Text> {r.title}
                <Text dimColor> · {r.project}</Text>
              </Text>
            </Button>
          ))}
          {urgent.length > shown.length && <Text dimColor>+ อีก {urgent.length - shown.length}</Text>}
        </Box>
      )
    }

    return (
      <Box flexDirection="column">
        <Box flexDirection="row" gap={1}>
          <Text bold color={urgent.length ? 'error' : queue.length ? 'warning' : 'success'}>
            {loading ? 'กำลังอ่านข้อมูล…' : queue.length ? `รอนาย ${queue.length}` : 'ไม่มีแชตรอนาย'}
          </Text>
          <Text dimColor>
            · ทำงาน {othersWorking(snap)} · {time}
          </Text>
        </Box>
        <Box flexDirection="row" gap={1}>
          <Button key="web" onPress={() => openWeb($).then(m => $.ui.toast(m))}>
            เปิดหน้าเว็บ
          </Button>
          <Button key="refresh" plain onPress={() => refresh($, true)}>
            รีเฟรช
          </Button>
        </Box>
        {snap.error !== '' && <Text color="error">{snap.error}</Text>}
        {me.error !== '' && (
          <Text color="error" wrap="truncate">
            เขียนสถานะแชตนี้ไม่ได้: {me.error}
          </Text>
        )}
        {urgent.length > 0 && (
          <Box key="urgent" flexDirection="column" marginTop={1}>
            <Text bold color="error">
              ต้องตอบ/อนุญาต ({urgent.length})
            </Text>
            {section('urgent', urgent, nUrgent)}
          </Box>
        )}
        {plain.length > 0 && (
          <Box key="plain" flexDirection="column" marginTop={1}>
            <Text bold color="warning">
              จบเทิร์น รอคำสั่ง ({plain.length})
            </Text>
            {section('plain', plain, nPlain)}
          </Box>
        )}
        {!loading && queue.length === 0 && (
          <Text dimColor>ทุกแชตกำลังทำงานหรือเงียบอยู่ — ภาพรวมดูในหน้าเว็บ</Text>
        )}
        {queue.length > 0 && (
          <Box marginTop={1}>
            <Text dimColor wrap="truncate">
              กดชื่อแชต = เปิดแชตนั้น{queue.some(r => !r.appId) ? ' (แชตใน terminal = คัดลอก resume)' : ''}
            </Text>
          </Box>
        )}
      </Box>
    )
  })
}
