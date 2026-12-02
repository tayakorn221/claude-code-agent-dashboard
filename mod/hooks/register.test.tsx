import type { On } from 'claude-code'
import { expect, mock, test } from 'claude-code/testing'

const PANE = {
  plugin: 'agent-dashboard',
  component: 'Pane',
  requestId: 'agent-dashboard',
  props: {
    title: 'Agent · คิวรอนาย',
    isFocused: false,
    bodyColumns: 60,
    placement: 'dock',
    scroll: { offset: 0, bodyRows: 30 },
    view: {},
  },
} as const

const RUN_OK = (stdout: string) => ({
  value: { exitCode: 0, stdout, stderr: '', isStdoutTruncated: false, isStderrTruncated: false },
})
const PATHS = JSON.stringify({ status_dir: 'C:/st' })
// collect.py --paths ตอบ status_dir · ที่เหลือตอบ JSON ของแดชบอร์ด
const COLLECT = (raw: string) => (_: unknown, e: { argv: readonly string[] }) =>
  RUN_OK(e.argv.includes('--paths') ? PATHS : raw)

const RAW = {
  generated: '2026-12-01T09:41:00+07:00',
  projects: [
    {
      name: 'shop-web',
      sessions: [
        {
          id: 'c3',
          title: 'ย้ายตาราง orders',
          state: 'blocked',
          age_sec: 3,
          state_age_sec: 120,
          reason: 'รอนายกดอนุญาต · Bash',
          resume: 'cd "C:/x"; claude --resume c3',
        },
        { id: 'a1', title: 'หน้าสินค้า: แกลเลอรีรูป', state: 'working', age_sec: 5, resume: 'cd "C:/x"; claude --resume a1' },
        { id: 'b2', title: 'แก้เทสต์ cart', state: 'idle', age_sec: 7200 },
        {
          id: 'w4',
          title: 'สรุปยอดขายรายไตรมาส',
          state: 'waiting',
          age_sec: 60,
          state_age_sec: 60,
          reason: 'จบเทิร์นแล้ว',
          last_assistant: 'เสร็จแล้ว\n\nตารางอยู่ใน report.xlsx',
          app_id: 'local_w4',
          resume: 'cd "C:/x"; claude --resume w4',
        },
        // แชตที่เปิดแผงอยู่เอง — ไม่ต้องขึ้นคิวของตัวเอง และไม่นับใน "ทำงาน"
        { id: 'me', title: 'แชตนี้เอง', state: 'waiting', age_sec: 10, reason: 'จบเทิร์นแล้ว', app_id: 'local_me' },
      ],
    },
  ],
}

// งานที่ hook ปล่อยวิ่งเอง (void writeStatus) — รอให้ microtask ไหลจบก่อนตรวจ (สายยาว: id → --paths → now → write)
const settle = async () => {
  for (let i = 0; i < 300; i++) await Promise.resolve()
}

// ประตูที่เทสต์เปิดเอง — ค้างกล่องขออนุญาต / python ไว้ระหว่างตรวจ
const gate = () => {
  let open: () => void = () => undefined
  const shut = new Promise<void>(r => {
    open = () => r()
  })
  return { shut, open: () => open() }
}

type Written = Record<string, unknown> & { path: string; state: string }
// hook พื้นฐานของเทสต์สถานะ (ยกเว้น process.run) · คืนทุกอย่างที่ลงไฟล์สถานะ ตามลำดับ
const recordStatus = (on: On, id: string): Written[] => {
  const writes: Written[] = []
  on('command.register', () => ({ value: { command: 'agent-board' } }))
  on('ui.open', () => ({ value: { isPlaced: true } }))
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('clock.every', () => ({ value: undefined }))
  on('clock.now', () => ({ value: 1_000 }))
  on('ui.status', () => ({ value: undefined }))
  on('session.id', () => ({ value: id }))
  on('fs.write', (_, e) => {
    writes.push({ ...JSON.parse(e.text), path: e.path.split('\\').join('/') })
    return { value: undefined }
  })
  on('turn.start', (_, e) => ({ turnId: e.turnId }))
  on('turn.complete', () => ({ text: '' }))
  return writes
}

// แชตจบเทิร์น n แชต (ไม่ด่วน)
const waitingRows = (n: number, prefix = 'q') =>
  Array.from({ length: n }, (_, i) => ({
    id: `${prefix}${i}`,
    title: `แชตที่ ${i}`,
    state: 'waiting',
    age_sec: 100 + i,
    reason: 'จบเทิร์นแล้ว',
  }))
// แถวที่วาดจริง (ปุ่ม q-<id>) ที่ id ขึ้นต้นด้วย prefix
const rowsShown = async (ui: { findAll: (q: { type: string }) => Promise<{ key: string | undefined }[]> }, prefix = '') =>
  (await ui.findAll({ type: 'Button' })).filter(b => b.key?.startsWith(`q-${prefix}`)).length

test('the pane is only the queue: urgent first, then finished turns, never this chat or working chats', async ($, on) => {
  const status: (string | undefined)[] = []
  on('command.register', () => ({ value: { command: 'agent-board' } }))
  on('ui.open', () => ({ value: { isPlaced: true } }))
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('clock.every', () => ({ value: undefined }))
  on('clock.now', () => ({ value: 1_000 }))
  on('ui.status', (_, e) => {
    status.push(e.text)
    return { value: undefined }
  })
  on('session.id', () => ({ value: 'me' }))
  on('fs.write', () => ({ value: undefined }))
  on('process.run', COLLECT(JSON.stringify(RAW)))

  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
  await settle()
  await $.command.run({
    command: 'agent-board',
    args: '',
    origin: { kind: 'composer' },
    presentation: { isFullscreen: false, columns: 100 },
  })
  await settle()

  for (const surface of ['terminal', 'desktop'] as const) {
    const ui = await $.ui.mount({ ...PANE, surface })
    expect((await ui.find({ type: 'Text', text: /^รอนาย/ }))?.text).toBe('รอนาย 2')
    expect(await ui.find({ type: 'Text', text: /ต้องตอบ\/อนุญาต \(1\)/ })).toBeTruthy()
    expect(await ui.find({ type: 'Text', text: /รอนายกดอนุญาต · Bash/ })).toBeTruthy()
    expect(await ui.find({ type: 'Text', text: /จบเทิร์น รอคำสั่ง \(1\)/ })).toBeTruthy()
    expect(await ui.find({ type: 'Text', text: /ตารางอยู่ใน report\.xlsx/ })).toBeTruthy()
    // ทำงานอยู่ / เงียบ / แชตนี้เอง ไม่ขึ้นคิว
    expect(await ui.find({ type: 'Text', text: /แกลเลอรีรูป/ })).toBeFalsy()
    expect(await ui.find({ type: 'Text', text: /แก้เทสต์ cart/ })).toBeFalsy()
    expect(await ui.find({ type: 'Text', text: /แชตนี้เอง/ })).toBeFalsy()
    await ui.unmount()
  }
  expect(status.at(-1)).toBe('agent: รอนาย 2 · ทำงาน 1')
})

test('a chat that finished with nothing pending (settled) stays out of the queue and the count', async ($, on) => {
  const status: (string | undefined)[] = []
  const done = { id: 'd5', title: 'งานจบไม่มีอะไรรอ', state: 'waiting', age_sec: 30, reason: 'จบงานแล้ว ไม่มีอะไรรอ', settled: true }
  const raw = { ...RAW, projects: RAW.projects.map(p => ({ ...p, sessions: [...p.sessions, done] })) }
  on('command.register', () => ({ value: { command: 'agent-board' } }))
  on('ui.open', () => ({ value: { isPlaced: true } }))
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('clock.every', () => ({ value: undefined }))
  on('clock.now', () => ({ value: 1_000 }))
  on('ui.status', (_, e) => {
    status.push(e.text)
    return { value: undefined }
  })
  on('session.id', () => ({ value: 'me' }))
  on('fs.write', () => ({ value: undefined }))
  on('process.run', COLLECT(JSON.stringify(raw)))

  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
  await settle()
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  expect((await ui.find({ type: 'Text', text: /^รอนาย/ }))?.text).toBe('รอนาย 2')
  expect(await ui.find({ type: 'Text', text: /งานจบไม่มีอะไรรอ/ })).toBeFalsy()
  await ui.unmount()
  expect(status.at(-1)).toBe('agent: รอนาย 2 · ทำงาน 1')
})

test('pressing a queued chat opens it in the app, or copies resume for a terminal chat', async ($, on) => {
  const runs: (readonly string[])[] = []
  const copied: string[] = []
  const toasts: string[] = []
  let clipboard = true
  on('command.register', () => ({ value: { command: 'agent-board' } }))
  on('ui.open', () => ({ value: { isPlaced: true } }))
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('clock.every', () => ({ value: undefined }))
  on('clock.now', () => ({ value: 1_000 }))
  on('ui.status', () => ({ value: undefined }))
  on('ui.toast', (_, e) => {
    toasts.push(e.text)
    return { value: undefined }
  })
  on('ui.copy', (_, e) => {
    copied.push(e.text)
    return { value: clipboard ? { isCopied: true as const } : { isCopied: false as const, reason: 'no-clipboard' as const } }
  })
  on('session.id', () => ({ value: 'me' }))
  on('fs.write', () => ({ value: undefined }))
  on('process.run', (_, e) => {
    runs.push(e.argv)
    return COLLECT(JSON.stringify(RAW))(_, e)
  })

  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
  await settle()
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  expect(await ui.find({ type: 'Text', text: /สรุปยอดขายรายไตรมาส/ })).toBeTruthy()
  await ui.press({ key: 'q-w4' })
  await settle()
  // ตัวจับเวลารีเฟรชในเทสต์วิ่งแทรกได้ → หาจากทุกคำสั่ง ไม่ใช่แค่ตัวท้าย
  expect(runs.filter(a => a[0] === 'rundll32.exe')).toEqual([
    ['rundll32.exe', 'url.dll,FileProtocolHandler', 'claude://code/continue?session=local_w4'],
  ])
  // c3 ไม่มี app_id (แชตใน terminal) → คัดลอกคำสั่ง resume
  await ui.press({ key: 'q-c3' })
  await settle()
  expect(copied.at(-1)).toBe('cd "C:/x"; claude --resume c3')
  expect(toasts.at(-1)).toContain('คัดลอกคำสั่ง resume แล้ว')
  // ไม่มี clipboard → โชว์คำสั่งเต็มใน toast ให้ก๊อปเอง (ไม่บอกว่าคัดลอกแล้วทั้งที่ไม่ได้คัดลอก)
  clipboard = false
  await ui.press({ key: 'q-c3' })
  await settle()
  expect(toasts.at(-1)).toBe('cd "C:/x"; claude --resume c3')
  await ui.unmount()
})

test('this chat writes its real state: start → working → permission → working → waiting → ended', async ($, on) => {
  const writes: { path: string; state: string; tool?: string; answerTail?: string }[] = []
  on('command.register', () => ({ value: { command: 'agent-board' } }))
  on('ui.open', () => ({ value: { isPlaced: true } }))
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('clock.every', () => ({ value: undefined }))
  on('clock.now', () => ({ value: 1_000 }))
  on('ui.status', () => ({ value: undefined }))
  on('session.id', () => ({ value: 'sess-1' }))
  on('process.run', COLLECT(JSON.stringify(RAW)))
  on('fs.write', (_, e) => {
    writes.push({ path: e.path, ...JSON.parse(e.text) })
    return { value: undefined }
  })
  on('turn.start', (_, e) => ({ turnId: e.turnId }))
  on('turn.complete', () => ({ text: '' }))
  // ทุก tool ต้องขออนุญาต · กล่องขออนุญาต (PermissionRequest) จดสถานะตอนเด้ง แล้วตอบตาม verdict
  let verdict: 'allow' | 'deny' = 'allow'
  let atPrompt = ''
  let whileRunning = ''
  let lastId = ''
  on('tool.check', (_, e) => {
    lastId = e.tool_use_id ?? ''
    return { decision: 'ask' }
  })
  on('classic.PermissionRequest', async () => {
    await settle()
    atPrompt = writes.at(-1)?.state ?? ''
    return { decision: verdict === 'allow' ? { behavior: 'allow' as const } : { behavior: 'deny' as const, message: 'no' } }
  })
  on('tool.run', async () => {
    await settle()
    whileRunning = writes.at(-1)?.state ?? ''
    return { result: {} }
  })
  on('tool.call', () => ({ result: {} }))
  on('classic.PostToolUse', () => ({}))
  on('classic.PostToolBatch', () => ({}))
  on('session.end', (_, e) => ({ sessionId: e.sessionId }))

  await $.session.start({ cwd: 'C:/proj', surface: 'desktop', isInteractive: true })
  await settle()
  expect(writes.at(-1)?.state).toBe('waiting')
  expect(writes.at(-1)?.path.split('\\').join('/')).toBe('C:/st/sess-1.json')

  await $.turn.start({ text: 'ทำต่อ', turnId: 't1' })
  await settle()
  expect(writes.at(-1)?.state).toBe('working')

  // subagent turn: ไม่แตะสถานะของแชต
  const before = writes.length
  await $.turn.start({ text: 'sub', turnId: 't2', agentId: 'a1' })
  await settle()
  expect(writes.length).toBe(before)

  // อนุญาต tool ธรรมดา: ตอนกล่องเด้ง = permission · tool เริ่มรัน = ทำงานแล้ว
  await $.tool.call({ tool: 'Write', file_path: 'b.txt', content: 'x' })
  await settle()
  expect(atPrompt).toBe('permission')
  expect(writes.findLast(w => w.state === 'permission')?.tool).toBe('Write')
  expect(whileRunning).toBe('working')
  expect(writes.at(-1)?.state).toBe('working')

  // Bash ไม่ถูก hook ตอนรัน (จะได้ย้ายไปเบื้องหลัง/สตรีม output ได้) → ยัง permission จน tool จบ
  atPrompt = ''
  await $.tool.call({ tool: 'Bash', command: 'git push' })
  await settle()
  expect(atPrompt).toBe('permission')
  expect(whileRunning).toBe('permission')
  await $.classic.PostToolUse({ tool_name: 'Bash', tool_input: {}, tool_response: {}, tool_use_id: lastId })
  await settle()
  expect(writes.at(-1)?.state).toBe('working')

  // ปฏิเสธ: tool ไม่ได้รัน · ชุด tool ของ loop นี้จบ (PostToolBatch) → กลับเป็นทำงาน
  verdict = 'deny'
  atPrompt = ''
  await $.tool.call({ tool: 'Bash', command: 'rm -rf x' })
  await settle()
  expect(atPrompt).toBe('permission')
  expect(writes.at(-1)?.state).toBe('permission')
  // batch ของ subagent ไม่ปิดกล่องของ loop หลัก
  await $.classic.PostToolBatch({ tool_calls: [], agent_id: 'a1' })
  await settle()
  expect(writes.at(-1)?.state).toBe('permission')
  await $.classic.PostToolBatch({ tool_calls: [{ tool_name: 'Bash', tool_input: {}, tool_use_id: lastId }] })
  await settle()
  expect(writes.at(-1)?.state).toBe('working')
  verdict = 'allow'

  // subagent ขออนุญาต = แชตนี้ก็รอผู้ใช้เหมือนกัน
  atPrompt = ''
  await $.tool.call({ tool: 'Write', file_path: 'a.txt', content: 'x', agentId: 'sub-1' })
  await settle()
  expect(atPrompt).toBe('permission')
  expect(writes.at(-1)?.state).toBe('working')

  // คำถาม (AskUserQuestion) ก็ผ่านการขออนุญาต — ต้องขึ้น "asking" ไม่ใช่ permission
  atPrompt = ''
  await $.tool.call({ tool: 'AskUserQuestion', questions: [] } as never)
  await settle()
  expect(atPrompt).toBe('asking')
  expect(writes.at(-1)?.state).toBe('working')

  // คำถามของปลั๊กอินอื่น ($.tool.check ไม่มี tool_use_id) ไม่ใช่คำขออนุญาตจริง
  const n = writes.length
  await $.tool.check({ tool: 'Bash', input: { command: 'ls' } })
  await settle()
  expect(writes.length).toBe(n)

  await $.turn.complete({
    reason: 'answer',
    answer: 'เสร็จแล้ว จะให้ push เลยไหม',
    durationMs: 900,
    isAborted: false,
    turnId: 't1',
  })
  await settle()
  expect(writes.at(-1)?.state).toBe('waiting')
  expect(writes.at(-1)?.answerTail).toContain('push เลยไหม')

  await $.session.end({ reason: 'other', sessionId: 'sess-1', resume: {} as never })
  await settle()
  expect(writes.at(-1)?.state).toBe('ended')
})

test('/clear goes on under a new session id: the old file ends, the new one gets the next state', async ($, on) => {
  const writes: { path: string; state: string }[] = []
  let id = 'old'
  on('command.register', () => ({ value: { command: 'agent-board' } }))
  on('ui.open', () => ({ value: { isPlaced: true } }))
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('clock.every', () => ({ value: undefined }))
  on('clock.now', () => ({ value: 1_000 }))
  on('ui.status', () => ({ value: undefined }))
  on('session.id', () => ({ value: id }))
  on('process.run', COLLECT(JSON.stringify(RAW)))
  on('fs.write', (_, e) => {
    writes.push({ path: e.path.split('\\').join('/'), state: JSON.parse(e.text).state })
    return { value: undefined }
  })
  on('turn.start', (_, e) => ({ turnId: e.turnId }))
  on('session.end', (_, e) => ({ sessionId: e.sessionId }))

  await $.session.start({ cwd: 'C:/proj', surface: 'desktop', isInteractive: true })
  await settle()
  await $.session.end({ reason: 'clear', sessionId: 'old', resume: {} as never })
  await settle()
  id = 'new'
  await $.turn.start({ text: 'งานใหม่', turnId: 't1' })
  await settle()
  expect(writes.filter(w => w.path.endsWith('/old.json')).at(-1)?.state).toBe('ended')
  expect(writes.at(-1)).toEqual({ path: 'C:/st/new.json', state: 'working' })
})

test('an app that attaches mid-turn marks the chat working, not waiting', async ($, on) => {
  const states: string[] = []
  on('command.register', () => ({ value: { command: 'agent-board' } }))
  on('ui.open', () => ({ value: { isPlaced: true } }))
  on('session.surfaces', () => ({ value: [] }))
  on('session.attach', (_, e) => ({ clientId: e.clientId }))
  on('session.id', () => ({ value: 'mid' }))
  on('process.run', COLLECT(JSON.stringify(RAW)))
  on('fs.write', (_, e) => {
    states.push(JSON.parse(e.text).state)
    return { value: undefined }
  })
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('clock.every', () => ({ value: undefined }))
  on('clock.now', () => ({ value: 1_000 }))
  on('ui.status', () => ({ value: undefined }))
  on('turn.start', (_, e) => ({ turnId: e.turnId }))

  await $.session.start({ cwd: 'C:/proj', surface: null, isInteractive: false })
  await $.turn.start({ text: 'ทำงาน', turnId: 't1' })
  await settle()
  expect(states).toEqual([])
  await $.session.attach({ surface: 'desktop', clientId: 'desktop:default' })
  await settle()
  expect(states.at(-1)).toBe('working')
})

test('a long queue keeps its true count and says how many rows did not fit', async ($, on) => {
  const many = Array.from({ length: 30 }, (_, i) => ({
    id: `q${i}`,
    title: `แชตที่ ${i}`,
    state: 'waiting',
    age_sec: 100 + i,
    reason: 'จบเทิร์นแล้ว',
  }))
  const raw = { generated: RAW.generated, projects: [{ name: 'big', sessions: many }] }
  const status: (string | undefined)[] = []
  on('command.register', () => ({ value: { command: 'agent-board' } }))
  on('ui.open', () => ({ value: { isPlaced: true } }))
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('clock.every', () => ({ value: undefined }))
  on('clock.now', () => ({ value: 1_000 }))
  on('ui.status', (_, e) => {
    status.push(e.text)
    return { value: undefined }
  })
  on('session.id', () => ({ value: 'me' }))
  on('fs.write', () => ({ value: undefined }))
  on('process.run', COLLECT(JSON.stringify(raw)))

  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
  await settle()
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  expect((await ui.find({ type: 'Text', text: /^รอนาย/ }))?.text).toBe('รอนาย 30')
  expect(await ui.find({ type: 'Text', text: /\+ อีก \d+ แชต/ })).toBeTruthy()
  await ui.unmount()
  expect(status.at(-1)).toBe('agent: รอนาย 30')
})

test('refresh asked for while a scan runs is not lost: a fresh scan follows', async ($, on) => {
  const scans: string[] = []
  on('command.register', () => ({ value: { command: 'agent-board' } }))
  on('ui.open', () => ({ value: { isPlaced: true } }))
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('clock.every', () => ({ value: undefined }))
  on('clock.now', () => ({ value: 1_000 }))
  on('ui.status', () => ({ value: undefined }))
  on('session.id', () => ({ value: 'me' }))
  on('fs.write', () => ({ value: undefined }))
  const ask = () =>
    $.command.run({ command: 'agent-board', args: '', origin: { kind: 'composer' } } as never)
  on('process.run', async (_, e) => {
    if (e.argv.includes('--paths')) return RUN_OK(PATHS)
    scans.push(e.argv[e.argv.indexOf('--max-age') + 1] ?? '')
    // ระหว่างสแกนรอบที่ 2 ยังไม่จบ มีคนสั่งรีเฟรชอีก → ต้องได้รอบที่ 3 ตามมา
    if (scans.length === 2) await ask()
    return RUN_OK(JSON.stringify(RAW))
  })

  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
  await settle()
  expect(scans.length).toBe(1)
  await ask()
  await settle()
  expect(scans).toEqual([scans[0], '0', '0'])
})

test('AskUserQuestion marks the chat as asking until it is answered', async ($, on) => {
  const states: string[] = []
  on('command.register', () => ({ value: { command: 'agent-board' } }))
  on('ui.open', () => ({ value: { isPlaced: true } }))
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('clock.every', () => ({ value: undefined }))
  on('clock.now', () => ({ value: 1_000 }))
  on('ui.status', () => ({ value: undefined }))
  on('session.id', () => ({ value: 'sess-2' }))
  on('process.run', COLLECT(JSON.stringify(RAW)))
  on('fs.write', (_, e) => {
    states.push(JSON.parse(e.text).state)
    return { value: undefined }
  })
  on('turn.start', (_, e) => ({ turnId: e.turnId }))
  let seenWhileAsking = ''
  on('tool.call', async () => {
    await settle()
    seenWhileAsking = states.at(-1) ?? ''
    return { result: {} }
  })

  await $.session.start({ cwd: 'C:/proj', surface: 'desktop', isInteractive: true })
  // โมเดลถามได้เฉพาะกลางเทิร์น — ตอบแล้วกลับเป็นทำงาน (ไม่มีเทิร์นเปิด = รอนาย ไม่ใช่ทำงาน)
  await $.turn.start({ text: 'ถามก่อนทำ', turnId: 't1' })
  await $.tool.call({ tool: 'AskUserQuestion', questions: [] } as never)
  await settle()
  expect(seenWhileAsking).toBe('asking')
  expect(states.at(-1)).toBe('working')
})

test('claude -p (no surface ever attaches) runs no scan, timer or status file', async ($, on) => {
  let ran = 0
  let wrote = 0
  let timers = 0
  on('command.register', () => ({ value: { command: 'agent-board' } }))
  on('ui.open', () => ({ value: { isPlaced: false, reason: 'no surface' } }))
  on('session.surfaces', () => ({ value: [] }))
  on('process.run', () => {
    ran++
    return RUN_OK('{}')
  })
  on('fs.write', () => {
    wrote++
    return { value: undefined }
  })
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('clock.every', () => {
    timers++
    return { value: undefined }
  })
  on('clock.now', () => ({ value: 1_000 }))
  on('ui.status', () => ({ value: undefined }))
  on('turn.start', (_, e) => ({ turnId: e.turnId }))

  await $.session.start({ cwd: '/', surface: null, isInteractive: false })
  await $.turn.start({ text: 'สรุป', turnId: 't9' })
  await settle()
  expect(ran).toBe(0)
  expect(wrote).toBe(0)
  expect(timers).toBe(0)
})

test('desktop app chat (SDK, isInteractive false) starts once the app attaches', async ($, on) => {
  const writes: { path: string; text: string }[] = []
  let timers = 0
  on('command.register', () => ({ value: { command: 'agent-board' } }))
  on('ui.open', () => ({ value: { isPlaced: true } }))
  on('session.surfaces', () => ({ value: [] }))
  on('session.attach', (_, e) => ({ clientId: e.clientId }))
  on('session.id', () => ({ value: 'desk-1' }))
  on('process.run', COLLECT(JSON.stringify(RAW)))
  on('fs.write', (_, e) => {
    writes.push({ path: e.path, text: e.text })
    return { value: undefined }
  })
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('clock.every', () => {
    timers++
    return { value: undefined }
  })
  on('clock.now', () => ({ value: 1_000 }))
  on('ui.status', () => ({ value: undefined }))
  on('turn.start', (_, e) => ({ turnId: e.turnId }))

  await $.session.start({ cwd: 'C:/proj', surface: null, isInteractive: false })
  await settle()
  expect(writes.length).toBe(0)

  await $.session.attach({ surface: 'desktop', clientId: 'desktop:default' })
  await settle()
  expect(timers).toBe(1)
  expect(writes.at(-1)?.path.split('\\').join('/')).toBe('C:/st/desk-1.json')
  expect(JSON.parse(writes.at(-1)?.text ?? '{}')).toMatchObject({ cwd: 'C:/proj', state: 'waiting' })

  // เกาะซ้ำ (เช่นเปิดอีกหน้าต่าง) ไม่ตั้ง timer ซ้อน
  await $.session.attach({ surface: 'mobile', clientId: 'phone' })
  await $.turn.start({ text: 'ทำต่อ', turnId: 't1' })
  await settle()
  expect(timers).toBe(1)
  expect(JSON.parse(writes.at(-1)?.text ?? '{}').state).toBe('working')
})

test('by default no pane opens, and a desktop app chat starts writing its state at once (CLAUDE_CODE_ENTRYPOINT)', async ($, on) => {
  const writes: { path: string; state: string }[] = []
  const opens: unknown[] = []
  on('command.register', () => ({ value: { command: 'agent-board' } }))
  on('ui.open', (_, e) => {
    opens.push(e)
    return { value: { isPlaced: true } }
  })
  on('session.surfaces', () => ({ value: [] }))
  on('env.get', (_, e) => ({ value: e.name === 'CLAUDE_CODE_ENTRYPOINT' ? 'claude-desktop' : undefined }))
  on('session.id', () => ({ value: 'desk-2' }))
  on('process.run', COLLECT(JSON.stringify(RAW)))
  on('fs.write', (_, e) => {
    writes.push({ path: e.path.split('\\').join('/'), ...JSON.parse(e.text) })
    return { value: undefined }
  })
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('clock.every', () => ({ value: undefined }))
  on('clock.now', () => ({ value: 1_000 }))
  on('ui.status', () => ({ value: undefined }))

  await $.session.start({ cwd: 'C:/proj', surface: null, isInteractive: false })
  await settle()
  expect(opens.length).toBe(0)
  expect(writes.at(-1)).toMatchObject({ path: 'C:/st/desk-2.json', state: 'waiting' })
})

test('-p / Agent SDK (another entrypoint, nothing attached) still writes nothing', async ($, on) => {
  let writes = 0
  on('command.register', () => ({ value: { command: 'agent-board' } }))
  on('ui.open', () => ({ value: { isPlaced: false, reason: 'no surface' } }))
  on('session.surfaces', () => ({ value: [] }))
  on('env.get', () => ({ value: 'sdk-cli' }))
  on('session.id', () => ({ value: 'p-1' }))
  on('process.run', COLLECT(JSON.stringify(RAW)))
  on('fs.write', () => {
    writes++
    return { value: undefined }
  })
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('clock.every', () => ({ value: undefined }))
  on('clock.now', () => ({ value: 1_000 }))
  on('ui.status', () => ({ value: undefined }))

  await $.session.start({ cwd: 'C:/proj', surface: null, isInteractive: false })
  await settle()
  expect(writes).toBe(0)
})

test('pane "widget" opens small and shows only the chats that need an answer', { options: { pane: 'widget' } }, async ($, on) => {
  const opens: { placement?: string }[] = []
  on('command.register', () => ({ value: { command: 'agent-board' } }))
  on('ui.open', (_, e) => {
    opens.push(e)
    return { value: { isPlaced: true } }
  })
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('clock.every', () => ({ value: undefined }))
  on('clock.now', () => ({ value: 1_000 }))
  on('ui.status', () => ({ value: undefined }))
  on('session.id', () => ({ value: 'me' }))
  on('fs.write', () => ({ value: undefined }))
  on('process.run', COLLECT(JSON.stringify(RAW)))

  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
  await settle()
  expect(opens.length).toBe(1)
  expect(opens[0]?.placement).toBe('widget')

  const ui = await $.ui.mount({
    ...PANE,
    props: { ...PANE.props, placement: 'widget', scroll: { offset: 0, bodyRows: 4 } },
    surface: 'desktop',
  })
  expect(await ui.find({ type: 'Text', text: /^ต้องตอบ 1/ })).toBeTruthy()
  expect(await rowsShown(ui)).toBe(1)
  expect(await ui.find({ type: 'Text', text: /จบเทิร์น/ })).toBeFalsy()
  expect(await ui.find({ type: 'Text', text: /ตารางอยู่ใน report\.xlsx/ })).toBeFalsy()
  await ui.unmount()
})

test('a hot reload mid-chat in the app starts at once (surface already attached)', async ($, on) => {
  const writes: string[] = []
  on('command.register', () => ({ value: { command: 'agent-board' } }))
  on('ui.open', () => ({ value: { isPlaced: true } }))
  on('session.surfaces', () => ({ value: ['desktop'] }))
  on('session.id', () => ({ value: 'desk-2' }))
  on('process.run', COLLECT(JSON.stringify(RAW)))
  on('fs.write', (_, e) => {
    writes.push(e.path)
    return { value: undefined }
  })
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('clock.every', () => ({ value: undefined }))
  on('clock.now', () => ({ value: 1_000 }))
  on('ui.status', () => ({ value: undefined }))

  await $.session.start({ cwd: 'C:/proj', surface: null, isInteractive: false })
  await settle()
  expect(writes.map(p => p.split('\\').join('/'))).toContain('C:/st/desk-2.json')
})

test('a failing collect.py shows its error', async ($, on) => {
  on('command.register', () => ({ value: { command: 'agent-board' } }))
  on('ui.open', () => ({ value: { isPlaced: true } }))
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('clock.every', () => ({ value: undefined }))
  on('clock.now', () => ({ value: 1_000 }))
  on('ui.status', () => ({ value: undefined }))
  on('session.id', () => ({ value: 'me' }))
  on('fs.write', () => ({ value: undefined }))
  on('process.run', () => ({
    value: { exitCode: 1, stdout: '', stderr: 'boom', isStdoutTruncated: false, isStderrTruncated: false },
  }))

  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
  await $.command.run({
    command: 'agent-board',
    args: '',
    origin: { kind: 'composer' },
    presentation: { isFullscreen: false, columns: 100 },
  })

  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  expect((await ui.find({ type: 'Text', text: /collect.py exit 1/ }))?.text).toContain('boom')
  await ui.unmount()
})

test('paths come from userConfig: python, collectPath and root reach the command line', { options: { python: 'py', collectPath: 'D:/tools/collect.py', root: 'D:/work', refreshSeconds: 60 } }, async ($, on) => {
  const calls: (readonly string[])[] = []
  on('command.register', () => ({ value: { command: 'agent-board' } }))
  on('ui.open', () => ({ value: { isPlaced: true } }))
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('clock.every', () => ({ value: undefined }))
  on('clock.now', () => ({ value: 1_000 }))
  on('ui.status', () => ({ value: undefined }))
  on('session.id', () => ({ value: 's' }))
  on('fs.write', () => ({ value: undefined }))
  on('process.run', (_, e) => {
    calls.push(e.argv)
    return COLLECT(JSON.stringify(RAW))(_, e)
  })

  await $.session.start({ cwd: 'D:/work/x', surface: 'desktop', isInteractive: true })
  await settle()
  expect(calls.length).toBeGreaterThan(0)
  for (const argv of calls) {
    expect(argv[0]).toBe('py')
    expect(argv[1]).toBe('D:/tools/collect.py')
    expect(argv.slice(2, 4)).toEqual(['--root', 'D:/work'])
  }
  // refreshSeconds 60 → ใช้แคชอายุไม่เกิน 55 วิ
  const scan = calls.find(a => a.includes('--max-age'))
  expect(scan?.[scan.indexOf('--max-age') + 1]).toBe('55')
})

test('with no collectPath it runs the collect.py shipped inside the mod', async ($, on) => {
  const calls: (readonly string[])[] = []
  on('command.register', () => ({ value: { command: 'agent-board' } }))
  on('ui.open', () => ({ value: { isPlaced: true } }))
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('clock.every', () => ({ value: undefined }))
  on('clock.now', () => ({ value: 1_000 }))
  on('ui.status', () => ({ value: undefined }))
  on('session.id', () => ({ value: 's' }))
  on('fs.write', () => ({ value: undefined }))
  on('process.run', (_, e) => {
    calls.push(e.argv)
    return COLLECT(JSON.stringify(RAW))(_, e)
  })

  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
  await settle()
  expect(calls[0]?.[0]).toBe('python')
  // collect.py ไปกับปลั๊กอิน (ใน mod/) จึงใช้ได้แม้ติดตั้งแล้วถูกก๊อปไป cache
  const script = (calls[0]?.[1] ?? '').split('\\').join('/')
  expect(script).toMatch(/\/collect\.py$/)
  expect(script).not.toContain('/../')
  expect(calls[0]?.includes('--root')).toBe(false)
})

test('a failed status write shows in the pane instead of breaking the chat', async ($, on) => {
  on('command.register', () => ({ value: { command: 'agent-board' } }))
  on('ui.open', () => ({ value: { isPlaced: true } }))
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('clock.every', () => ({ value: undefined }))
  on('clock.now', () => ({ value: 1_000 }))
  on('ui.status', () => ({ value: undefined }))
  on('session.id', () => ({ value: 's' }))
  on('fs.write', () => {
    throw new Error('EACCES: permission denied')
  })
  on('process.run', COLLECT(JSON.stringify(RAW)))
  on('turn.start', (_, e) => ({ turnId: e.turnId }))

  await $.session.start({ cwd: 'C:/proj', surface: 'desktop', isInteractive: true })
  await $.turn.start({ text: 'ทำต่อ', turnId: 't1' })
  await settle()
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  // hook ที่โยน error ถูกข้าม → fs.write ล้ม · แผงต้องบอก ไม่ใช่เงียบ
  expect((await ui.find({ type: 'Text', text: /เขียนสถานะแชตนี้ไม่ได้/ }))?.text).toContain('fs.write')
  await ui.unmount()
})

test('/agent-web runs open_web.py from the mod and shows its message', { options: { python: 'py', root: 'D:/work' } }, async ($, on) => {
  const calls: (readonly string[])[] = []
  on('command.register', () => ({ value: { command: 'agent-board' } }))
  on('ui.open', () => ({ value: { isPlaced: true } }))
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('clock.every', () => ({ value: undefined }))
  on('clock.now', () => ({ value: 1_000 }))
  on('ui.status', () => ({ value: undefined }))
  on('session.id', () => ({ value: 's' }))
  on('fs.write', () => ({ value: undefined }))
  on('process.run', (_, e) => {
    calls.push(e.argv)
    if (e.argv[1]?.endsWith('open_web.py')) {
      return RUN_OK('noise\n{"ok": true, "message": "เปิด server แล้ว (AI สรุปเฉพาะตอนกดปุ่ม) · เปิดหน้าต่าง msedge"}\n')
    }
    return COLLECT(JSON.stringify(RAW))(_, e)
  })

  await $.session.start({ cwd: 'D:/work/x', surface: 'desktop', isInteractive: true })
  const r = await $.command.run({
    command: 'agent-web',
    args: '',
    origin: { kind: 'composer' },
    presentation: { isFullscreen: false, columns: 100 },
  })
  expect(JSON.stringify(r)).toContain('เปิดหน้าต่าง msedge')
  const web = calls.find(a => a[1]?.endsWith('open_web.py'))
  expect(web?.[0]).toBe('py')
  expect(web?.slice(2)).toEqual(['--root', 'D:/work'])
})

// ---------- สถานะคำนวณจากข้อเท็จจริงชุดเดียว (คำถาม · กล่องขออนุญาต · เทิร์นเปิด) ----------

test('a question answered while a subagent still waits for permission leaves the chat on permission, not working', async ($, on) => {
  const writes = recordStatus(on, 'q1')
  on('process.run', COLLECT(JSON.stringify(RAW)))
  const box = gate()
  on('tool.check', () => ({ decision: 'ask' }))
  on('classic.PermissionRequest', async (_, e) => {
    if (e.tool_name === 'Write') await box.shut // กล่องของ subagent ยังไม่มีใครกด
    return { decision: { behavior: 'allow' as const } }
  })
  on('tool.run', () => ({ result: {} }))
  on('tool.call', () => ({ result: {} }))

  await $.session.start({ cwd: 'C:/proj', surface: 'desktop', isInteractive: true })
  await $.turn.start({ text: 'ทำต่อ', turnId: 't1' })
  const write = $.tool.call({ tool: 'Write', file_path: 'a.txt', content: 'x', agentId: 'sub-1' })
  await settle()
  expect(writes.at(-1)?.state).toBe('permission')

  await $.tool.call({ tool: 'AskUserQuestion', questions: [] } as never)
  await settle()
  expect(writes.some(w => w.state === 'asking')).toBe(true)
  expect(writes.at(-1)).toMatchObject({ state: 'permission', tool: 'Write' })

  box.open()
  await write
  await settle()
  expect(writes.at(-1)?.state).toBe('working')
})

test('a background subagent box outlives the main turn: permission while it is up, then waiting (never working with no turn open)', async ($, on) => {
  const writes = recordStatus(on, 'bg')
  on('process.run', COLLECT(JSON.stringify(RAW)))
  let box = gate()
  on('tool.check', () => ({ decision: 'ask' }))
  on('classic.PermissionRequest', async () => {
    await box.shut
    return { decision: { behavior: 'allow' as const } }
  })
  on('tool.run', () => ({ result: {} }))
  on('tool.call', () => ({ result: {} }))

  await $.session.start({ cwd: 'C:/proj', surface: 'desktop', isInteractive: true })
  await $.turn.start({ text: 'สั่งงานเบื้องหลัง', turnId: 't1' })
  // กล่องของ subagent ขึ้นกลางเทิร์น แล้วเทิร์นหลักจบทั้งที่กล่องยังค้าง
  const first = $.tool.call({ tool: 'Write', file_path: 'a.txt', content: 'x', agentId: 'bg-1' })
  await settle()
  const answer = 'สั่งงานเบื้องหลังแล้ว รอผลได้เลย'
  await $.turn.complete({ reason: 'answer', answer, durationMs: 500, isAborted: false, turnId: 't1' })
  await settle()
  expect(writes.at(-1)?.state).toBe('permission')
  box.open()
  await first
  await settle()
  // กดแล้ว: ไม่มีเทิร์นเปิด → รอนาย พร้อมคำตอบท้ายของเทิร์นที่จบไป
  expect(writes.at(-1)).toMatchObject({ state: 'waiting', answerTail: answer })

  // กล่องใหม่ของ subagent หลังเทิร์นหลักจบ → กดแล้วกลับเป็นรอนาย ไม่ใช่ทำงาน
  box = gate()
  const second = $.tool.call({ tool: 'Edit', file_path: 'a.txt', old_string: 'x', new_string: 'y', agentId: 'bg-1' })
  await settle()
  expect(writes.at(-1)).toMatchObject({ state: 'permission', tool: 'Edit' })
  box.open()
  await second
  await settle()
  expect(writes.at(-1)).toMatchObject({ state: 'waiting', answerTail: answer })
})

test('a rate-limit reading that moved goes to _limits.json for the web page; one that did not writes nothing', async ($, on) => {
  const writes = recordStatus(on, 'm1')
  on('process.run', COLLECT(JSON.stringify(RAW)))
  on('session.measure', (_, e) => ({ changed: e.changed }))
  on('fs.exists', () => ({ value: true })) // มีไฟล์ลิมิตอยู่แล้ว — กรณีไม่มีอยู่ในเทสต์ถัดไป
  await $.session.start({ cwd: 'C:/proj', surface: 'desktop', isInteractive: true })
  await settle()
  const rateLimits = [
    { kind: 'five_hour' as const, percentUsed: 23, resetsAt: '2026-12-01T07:10:00Z' },
    { kind: 'seven_day' as const, percentUsed: 55, resetsAt: '2026-12-05T05:00:00Z' },
  ]
  const limitsFile = () => writes.filter(w => w.path === 'C:/st/_limits.json')

  await $.session.measure({ context: { window: 200_000 } as never, rateLimits, changed: ['context'] })
  await settle()
  expect(limitsFile().length).toBe(0)

  await $.session.measure({ context: { window: 200_000 } as never, rateLimits, changed: ['context', 'rateLimits'] })
  await settle()
  expect(limitsFile().length).toBe(1)
  expect(limitsFile()[0]).toMatchObject({ at: 1_000, rateLimits })

  // นอกแพ็กเกจ (ไม่มีหน้าต่างลิมิต) → ไม่เขียนทับของเดิมด้วยค่าว่าง
  await $.session.measure({ context: { window: 200_000 } as never, rateLimits: [], changed: ['rateLimits'] })
  await settle()
  expect(limitsFile().length).toBe(1)
})

// ติดตั้งบนเครื่องใหม่ (เครื่องที่สอง 1 ธ.ค. 69): แชตที่เปิดค้างได้ค่าลิมิตไปก่อนปลั๊กอินโหลด → ไม่มี event ที่ค่า "ขยับ"
// หน้าเว็บเลยไม่มี % จนกว่าจะมีหน้าต่างไหนขยับเต็มจุด · ยังไม่มีไฟล์ = เขียนค่าที่เห็นเลย ไม่ต้องรอให้ขยับ
test('with no _limits.json yet, the first reading is written even if it did not move; after that only moves write', async ($, on) => {
  const writes = recordStatus(on, 'm2')
  on('process.run', COLLECT(JSON.stringify(RAW)))
  on('session.measure', (_, e) => ({ changed: e.changed }))
  const asked: string[] = []
  on('fs.exists', (_, e) => {
    asked.push(e.path.split('\\').join('/'))
    return { value: writes.some(w => w.path === 'C:/st/_limits.json') }
  })
  await $.session.start({ cwd: 'C:/proj', surface: 'desktop', isInteractive: true })
  await settle()
  const rateLimits = [{ kind: 'five_hour' as const, percentUsed: 4, resetsAt: '2026-12-01T11:20:00Z' }]
  const limitsFile = () => writes.filter(w => w.path === 'C:/st/_limits.json')

  await $.session.measure({ context: { window: 200_000 } as never, rateLimits, changed: ['context'] })
  await settle()
  expect(limitsFile().length).toBe(1)
  expect(limitsFile()[0]).toMatchObject({ at: 1_000, rateLimits })
  expect(asked).toEqual(['C:/st/_limits.json'])

  // มีไฟล์แล้ว: เทิร์นต่อไปที่ค่าไม่ขยับ ไม่เขียนซ้ำ และไม่ถามดิสก์ซ้ำทุกเทิร์น
  await $.session.measure({ context: { window: 200_000 } as never, rateLimits, changed: ['context'] })
  await settle()
  expect(limitsFile().length).toBe(1)
  expect(asked.length).toBe(1)
})

test('off a subscription (no rate-limit windows) nothing is written even with no _limits.json', async ($, on) => {
  const writes = recordStatus(on, 'm3')
  on('process.run', COLLECT(JSON.stringify(RAW)))
  on('session.measure', (_, e) => ({ changed: e.changed }))
  on('fs.exists', () => ({ value: false }))
  await $.session.start({ cwd: 'C:/proj', surface: 'desktop', isInteractive: true })
  await settle()
  await $.session.measure({ context: { window: 200_000 } as never, rateLimits: [], changed: ['context'] })
  await settle()
  expect(writes.filter(w => w.path === 'C:/st/_limits.json').length).toBe(0)
})

// ---------- ปิดแชต: เวลารวมทั้ง chain สั้น ห้ามรอ python ----------

test('session.end writes "ended" at once from the status_dir an earlier load kept, never waiting on python', async ($, on) => {
  mock.store(on, { statusDir: 'C:/kept' })
  const writes = recordStatus(on, 's5')
  const python = gate()
  on('process.run', async (_, e) => {
    if (!e.argv.includes('--paths')) return RUN_OK(JSON.stringify(RAW))
    await python.shut // python ช้า (วัดจริง ~2 วิ)
    return RUN_OK(JSON.stringify({ status_dir: 'C:/kept' }))
  })
  on('session.end', (_, e) => ({ sessionId: e.sessionId }))

  await $.session.start({ cwd: 'C:/proj', surface: 'desktop', isInteractive: true })
  await settle()
  // --paths ยังไม่ตอบ แต่เขียนได้แล้วจากค่าที่จำไว้
  expect(writes.at(-1)).toMatchObject({ path: 'C:/kept/s5.json', state: 'waiting' })
  await $.session.end({ reason: 'other', sessionId: 's5', resume: {} as never })
  expect(writes.at(-1)).toMatchObject({ path: 'C:/kept/s5.json', state: 'ended', endReason: 'other' })
  python.open()
  await settle()
  expect(writes.at(-1)?.state).toBe('ended')
})

test('session.end before status_dir is known skips the write and returns at once; nothing queued lands after', async ($, on) => {
  const writes = recordStatus(on, 's6')
  const python = gate()
  let asked = 0
  on('process.run', async (_, e) => {
    if (!e.argv.includes('--paths')) return RUN_OK(JSON.stringify(RAW))
    asked++
    await python.shut
    return RUN_OK(PATHS)
  })
  on('session.end', (_, e) => ({ sessionId: e.sessionId }))

  await $.session.start({ cwd: 'C:/proj', surface: 'desktop', isInteractive: true })
  await settle()
  const t0 = Date.now()
  await $.session.end({ reason: 'other', sessionId: 's6', resume: {} as never })
  expect(Date.now() - t0).toBeLessThan(1_000)
  expect(asked).toBe(1) // แค่ตัวที่ถามตอนโหลด · ขาออกไม่ spawn python เพิ่ม
  python.open()
  await settle()
  expect(writes).toEqual([])
})

// ---------- แผง: ที่ว่าง · ตัวเลข ----------

test('overflowing urgent rows never push out the finished-turn section: each keeps its heading and its own "+N", counts add up', async ($, on) => {
  const urgent = Array.from({ length: 20 }, (_, i) => ({
    id: `u${i}`,
    title: `ด่วน ${i}`,
    state: 'blocked',
    age_sec: 10 + i,
    reason: 'รอนายกดอนุญาต · Bash',
  }))
  const raw = { generated: RAW.generated, projects: [{ name: 'big', sessions: [...urgent, ...waitingRows(10, 'p')] }] }
  recordStatus(on, 'me')
  on('process.run', COLLECT(JSON.stringify(raw)))

  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
  await settle()
  const ui = await $.ui.mount({
    ...PANE,
    surface: 'desktop',
    props: { ...PANE.props, scroll: { offset: 0, bodyRows: 40 } },
    viewport: { columns: 60, rows: 40 },
  })
  expect((await ui.find({ type: 'Text', text: /^รอนาย/ }))?.text).toBe('รอนาย 30')
  expect(await ui.find({ type: 'Text', text: /ต้องตอบ\/อนุญาต \(20\)/ })).toBeTruthy()
  expect(await ui.find({ type: 'Text', text: /จบเทิร์น รอคำสั่ง \(10\)/ })).toBeTruthy()
  // บรรทัด "+ อีก N แชต" หมวดละบรรทัด ตามลำดับหมวด (ด่วนก่อน)
  const more = (await ui.findAll({ type: 'Text', text: /อีก \d+ แชต/ })).map(t => Number(/อีก (\d+) แชต/.exec(t.text)?.[1]))
  expect(more).toHaveLength(2)
  const [moreUrgent = 0, morePlain = 0] = more
  const [u, p] = [await rowsShown(ui, 'u'), await rowsShown(ui, 'p')]
  expect(u).toBeGreaterThan(0)
  expect(p).toBeGreaterThan(0)
  expect(u + moreUrgent).toBe(20)
  expect(p + morePlain).toBe(10)
  await ui.unmount()
})

test('the pane sizes its list by its own body (scroll.bodyRows), not by the whole window', async ($, on) => {
  const raw = { generated: RAW.generated, projects: [{ name: 'big', sessions: waitingRows(30) }] }
  recordStatus(on, 'me')
  on('process.run', COLLECT(JSON.stringify(raw)))

  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
  await settle()
  const mount = (bodyRows: number, windowRows: number) =>
    $.ui.mount({
      ...PANE,
      surface: 'desktop',
      props: { ...PANE.props, scroll: { offset: 0, bodyRows } },
      viewport: { columns: 60, rows: windowRows },
    })
  // บรรทัดคงที่: หัว 2 + ท้าย 2 + หัวหมวด 2 + "+N" 1 = 7 · ที่เหลือแถวละ 2
  const short = await mount(14, 80) // แผงเตี้ยในหน้าต่างสูง: (14 − 7) / 2 → 3 แถว
  expect(await rowsShown(short)).toBe(3)
  expect((await short.find({ type: 'Text', text: /อีก \d+ แชต/ }))?.text).toContain('+ อีก 27 แชต')
  await short.unmount()
  const tall = await mount(60, 10) // แผงสูงในหน้าต่างเตี้ย: (60 − 7) / 2 → 26 แถว
  expect(await rowsShown(tall)).toBe(26)
  expect((await tall.find({ type: 'Text', text: /อีก \d+ แชต/ }))?.text).toContain('+ อีก 4 แชต')
  await tall.unmount()
})

test('when collect.py starts failing the status line says so instead of keeping the old count', async ($, on) => {
  const status: (string | undefined)[] = []
  let broken = false
  on('command.register', () => ({ value: { command: 'agent-board' } }))
  on('ui.open', () => ({ value: { isPlaced: true } }))
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('clock.every', () => ({ value: undefined }))
  on('clock.now', () => ({ value: 1_000 }))
  on('ui.status', (_, e) => {
    status.push(e.text)
    return { value: undefined }
  })
  on('session.id', () => ({ value: 'me' }))
  on('fs.write', () => ({ value: undefined }))
  on('process.run', (_, e) =>
    broken && !e.argv.includes('--paths')
      ? { value: { exitCode: 1, stdout: '', stderr: 'boom', isStdoutTruncated: false, isStderrTruncated: false } }
      : COLLECT(JSON.stringify(RAW))(_, e),
  )

  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
  await settle()
  expect(status.at(-1)).toBe('agent: รอนาย 2 · ทำงาน 1')
  broken = true
  await $.command.run({
    command: 'agent-board',
    args: '',
    origin: { kind: 'composer' },
    presentation: { isFullscreen: false, columns: 100 },
  })
  await settle()
  expect(status.at(-1)).toBe('agent: อ่านคิวไม่ได้ (ดูในแผง)')
})

test('a press from the phone copies to the phone and never opens the chat on the PC', async ($, on) => {
  const runs: (readonly string[])[] = []
  const copies: { text: string; surface?: string }[] = []
  recordStatus(on, 'me')
  on('ui.toast', () => ({ value: undefined }))
  on('ui.copy', (_, e) => {
    copies.push({ text: e.text, surface: e.surface })
    return { value: { isCopied: true as const } }
  })
  on('process.run', (_, e) => {
    runs.push(e.argv)
    return COLLECT(JSON.stringify(RAW))(_, e)
  })

  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
  await settle()
  const ui = await $.ui.mount({ ...PANE, surface: 'mobile' })
  await ui.press({ key: 'q-w4' }) // แชตในแอป desktop
  expect(runs.filter(a => a[0] === 'rundll32.exe')).toEqual([])
  expect(copies.at(-1)).toEqual({ text: 'cd "C:/x"; claude --resume w4', surface: 'mobile' })
  await ui.unmount()
})
