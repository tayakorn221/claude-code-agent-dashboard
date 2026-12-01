export type SessionState = 'working' | 'blocked' | 'waiting' | 'recent' | 'idle'

// แถวในคิวรอนาย (แผงข้างแชตโชว์แค่นี้ · รายละเอียดทั้งหมดอยู่ในหน้าเว็บ)
export type QueueRow = {
  id: string
  appId: string // local_… ของแอป Claude desktop · ว่าง = แชตใน terminal
  project: string
  title: string
  state: SessionState
  urgent: boolean // blocked หรือจบด้วยคำถาม
  ageSec: number
  reason: string
  tail: string // บรรทัดท้ายของคำตอบล่าสุด
  resume: string
}

export type Snapshot = {
  generated: string
  queue: QueueRow[] // ทั้งหมด เรียงด่วนก่อน — ตัดตามที่ว่างตอนวาด
  workingIds: string[] // แชตที่กำลังทำงาน (ไว้นับโดยไม่รวมแชตนี้)
  error: string
}

export type SelfStatus = { state: string; error: string }

declare module 'claude-code' {
  interface PluginState {
    'agent-dashboard': { snapshot: Shaped<Snapshot>; self: Shaped<SelfStatus> }
  }
}
