/** Klient /ws/live (SPEC kap. 6): subscribe protokol, routing kanálů, auto-reconnect. */

export type ChannelData = Record<string, unknown>
export type ChannelHandler = (data: ChannelData) => void

interface WebSocketLike {
  send(payload: string): void
  close(): void
  onopen: (() => void) | null
  onmessage: ((event: { data: string }) => void) | null
  onclose: (() => void) | null
}

/** Perioda hlídky probuzení zařízení (#1784). */
export const WAKE_TICK_MS = 5_000
/** Mezera mezi tiky hlídky, nad kterou zařízení spalo (#1784). Chrome skrytému
panelu časovače dusí až na jeden za minutu — práh je nad tím, ať se běžné
škrcení nebere jako spánek. */
export const WAKE_GAP_MS = 90_000

export interface LiveSocketOptions {
  /** Testovatelnost: náhrada za window.WebSocket. */
  webSocketFactory?: (url: string) => WebSocketLike
  reconnectDelayMs?: number
}

export class LiveSocket {
  private handlers = new Map<string, Set<ChannelHandler>>()
  private reconnectHandlers = new Set<() => void>()
  /** Protokolové rámce serveru (chyba, odmítnuté kanály) — #948. */
  private noticeHandlers = new Set<(text: string) => void>()
  private ws: WebSocketLike | null = null
  private closedByUser = false
  private opened = false
  /** Socket je OPEN — `this.ws` existuje už během CONNECTING, kdy `send` vyhazuje (#146). */
  private isOpen = false
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null
  /** Probuzení zařízení (#1784): hlídka skoku nástěnných hodin mezi tiky. */
  private wakeHandlers = new Set<() => void>()
  private wakeTimer: ReturnType<typeof setInterval> | null = null
  private lastTickMs = 0

  constructor(
    private url: string,
    private options: LiveSocketOptions = {},
  ) {}

  connect(): void {
    this.closedByUser = false
    if (this.reconnectTimer !== null) {
      clearTimeout(this.reconnectTimer)
      this.reconnectTimer = null
    }
    this.watchWake()
    // Opakovaný connect (StrictMode remount) nesmí nechat starý socket žít.
    // Odkaz se pouští PŘED close(): onclose může dorazit synchronně i asynchronně
    // a identity guard níž ho pak v obou případech odfiltruje (#153)
    const previous = this.ws
    this.ws = null
    previous?.close()
    this.isOpen = false
    const factory =
      this.options.webSocketFactory ??
      ((url: string) => new WebSocket(url) as unknown as WebSocketLike)
    const ws = factory(this.url)
    this.ws = ws
    // Callbacky hlídají identitu socketu: prohlížeč doručuje onopen/onclose
    // asynchronně, takže po close()+connect() můžou dorazit od UŽ NAHRAZENÉHO
    // socketu — bez guardu rozjedou reconnect smyčku a duplicitní dispatch (#153)
    ws.onopen = () => {
      if (this.ws !== ws) return
      this.isOpen = true
      const channels = [...this.handlers.keys()]
      if (channels.length > 0) {
        ws.send(JSON.stringify({ action: 'subscribe', channels }))
      }
      // Re-connect (ne první open): konzumenti si dofetchnou, co mohli zmeškat
      if (this.opened) {
        for (const handler of this.reconnectHandlers) handler()
      }
      this.opened = true
    }
    ws.onmessage = (event) => {
      if (this.ws !== ws) return
      const message = JSON.parse(event.data) as {
        channel?: string
        data?: ChannelData
        type?: string
        detail?: string
        action?: string
        rejected?: string[]
      }
      if (!message.channel || message.data === undefined) {
        // Protokolový rámec (ack/error). Dřív se tiše zahodil, takže odmítnutá
        // subskripce nebyla nikde vidět a `alerts` 24 dní mlčely (#948).
        this.notice(message)
        return
      }
      for (const handler of this.handlers.get(message.channel) ?? []) {
        handler(message.data)
      }
      // Wildcard subskripce (`levels.*`)
      for (const [pattern, handlers] of this.handlers) {
        if (pattern.endsWith('.*') && message.channel.startsWith(pattern.slice(0, -1))) {
          for (const handler of handlers) handler(message.data)
        }
      }
    }
    ws.onclose = () => {
      if (this.ws !== ws) return
      this.isOpen = false
      if (this.closedByUser) return
      this.reconnectTimer = setTimeout(() => this.connect(), this.options.reconnectDelayMs ?? 2000)
    }
  }

  subscribe(channel: string, handler: ChannelHandler): void {
    const isNew = !this.handlers.has(channel)
    let set = this.handlers.get(channel)
    if (!set) {
      set = new Set()
      this.handlers.set(channel, set)
    }
    set.add(handler)
    // Jen nad otevřeným socketem — během CONNECTING by `send` vyhodil InvalidStateError
    // a shodil React strom (#146). Kanály zaregistrované dřív pošle hromadně `onopen`.
    if (isNew && this.ws && this.isOpen) {
      this.ws.send(JSON.stringify({ action: 'subscribe', channels: [channel] }))
    }
  }

  /** Odhlásí konkrétní handler; server subskripci nerušíme (jen lokální routing). */
  unsubscribe(channel: string, handler: ChannelHandler): void {
    const set = this.handlers.get(channel)
    if (!set) return
    set.delete(handler)
    if (set.size === 0) this.handlers.delete(channel)
  }

  /** Popíše protokolový rámec a rozešle ho odběratelům; ticho jen u čistého ack. */
  private notice(message: {
    type?: string
    detail?: string
    action?: string
    rejected?: string[]
  }): void {
    // prettier-ignore
    let text: string | null = null
    if (message.type === 'error') {
      text = `WS chyba: ${message.detail ?? 'bez detailu'}`
    } else if (message.rejected && message.rejected.length > 0) {
      text = `WS ${message.action ?? 'subscribe'}: server odmítl kanály ${message.rejected.join(', ')}`
    }
    if (text === null) return
    console.warn(`[ws #948] ${text}`)
    for (const handler of this.noticeHandlers) handler(text)
  }

  /** Registruje callback na protokolové rámce serveru (#948); vrací odhlášení. */
  onNotice(handler: (text: string) => void): () => void {
    this.noticeHandlers.add(handler)
    return () => this.noticeHandlers.delete(handler)
  }

  /** Registruje callback volaný po RE-connectu (ne prvním připojení); vrací odhlášení. */
  onReconnect(handler: () => void): () => void {
    this.reconnectHandlers.add(handler)
    return () => this.reconnectHandlers.delete(handler)
  }

  /** Registruje callback na probuzení zařízení (#1784); vrací odhlášení. Socket
  se po něm vymění sám a konzumenti `onReconnect` si po otevření dočtou data. */
  onWake(handler: () => void): () => void {
    this.wakeHandlers.add(handler)
    return () => this.wakeHandlers.delete(handler)
  }

  /** Hlídka probuzení zařízení (#1784): ve spánku časovače stojí, nástěnné
  hodiny ne, takže první tik po probuzení uvidí velkou mezeru. Socket z doby
  před spánkem může viset polootevřený a zprávy zmeškané ve spánku nepřijdou —
  proto nový socket a jeho otevření spustí dočtení (`onReconnect`). */
  private watchWake(): void {
    if (this.wakeTimer !== null) return
    this.lastTickMs = Date.now()
    this.wakeTimer = setInterval(() => {
      const now = Date.now()
      const gap = now - this.lastTickMs
      this.lastTickMs = now
      if (gap <= WAKE_GAP_MS) return
      for (const handler of this.wakeHandlers) handler()
      this.connect()
    }, WAKE_TICK_MS)
  }

  close(): void {
    this.closedByUser = true
    if (this.reconnectTimer !== null) clearTimeout(this.reconnectTimer)
    if (this.wakeTimer !== null) clearInterval(this.wakeTimer)
    this.wakeTimer = null
    this.ws?.close()
  }
}
