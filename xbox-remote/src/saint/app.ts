// Saint Link browser app: connects to the home console without any clicks,
// routes the stream over the LAN, reconnects on its own, and exposes a small
// control API on window.saint for the Node driver (and for a person at the
// keyboard, through the on-page buttons).

import xCloudPlayer from '../player'
import xCloudApiClient from '../apiclient'
import Gamepad from '../input/gamepad'
import { Senses } from './senses'

export type LinkState = 'idle' | 'finding' | 'waking' | 'provisioning' | 'connecting' | 'streaming' | 'reconnecting' | 'failed' | 'stopped'

export interface LinkConfig {
    consoleName?: string;      // matches deviceName, e.g. "Living room Xbox"
    consoleId?: string;        // serverId; wins over the name
    lanAddress?: string;       // console LAN IP, e.g. 192.168.254.15
    lanPorts?: number[];
    publicFallback?: boolean;
    autoReconnect?: boolean;
    maxAttempts?: number;      // per connect() call; 0 = keep trying
    wakeTimeoutMs?: number;
    connectTimeoutMs?: number;
}

const BUTTONS = ['A', 'B', 'X', 'Y', 'DPadUp', 'DPadDown', 'DPadLeft', 'DPadRight', 'LeftShoulder', 'RightShoulder',
    'LeftThumb', 'RightThumb', 'LeftTrigger', 'RightTrigger', 'Menu', 'View', 'Nexus',
    'LeftThumbXAxis', 'LeftThumbYAxis', 'RightThumbXAxis', 'RightThumbYAxis']

// Xbox streams are H.264. Edge and Chrome decode it; plain Chromium builds don't.
function canDecodeH264(){
    const caps = RTCRtpReceiver.getCapabilities('video')
    return !!(caps && caps.codecs.some((c) => /H264/i.test(c.mimeType)))
}

const sleep = (ms: number) => new Promise(r => setTimeout(r, ms))

function withTimeout<T>(p: Promise<T>, ms: number, what: string): Promise<T> {
    return new Promise<T>((resolve, reject) => {
        const t = setTimeout(() => reject(new Error(what + ' timed out after ' + Math.round(ms / 1000) + ' s')), ms)
        p.then((v) => { clearTimeout(t); resolve(v) }, (e) => { clearTimeout(t); reject(e) })
    })
}

export class SaintLink {
    state: LinkState = 'idle'
    detail = ''
    lastError = ''
    attempts = 0
    connectedAt = 0
    console: any = null
    events: Array<{ t: number; state: string; detail: string }> = []

    private _config: LinkConfig = { autoReconnect: true, maxAttempts: 4, wakeTimeoutMs: 90000, connectTimeoutMs: 60000, publicFallback: true }
    private _api: xCloudApiClient
    private _player: xCloudPlayer | undefined
    private _gamepad: Gamepad | undefined
    private _stream: any
    private _keepalive: any
    private _wanted = false
    private _generation = 0
    private _held: Record<string, any> = {}
    private _senses: Senses

    constructor(){
        this._api = new xCloudApiClient({ host: window.location.protocol + '//' + window.location.host })
        this._senses = new Senses(() => this._player ? this._player.getVideoElement() : undefined, () => this._player ? this._player.getAudioElement() : undefined)
    }

    // Raw feeds for the Saint Sense perception agents (see sense/).
    grab(width = 960, quality = 0.8){
        return this._senses.grab(width, quality)
    }

    audio(since = 0){
        return this._senses.audio(since)
    }

    configure(config: LinkConfig){
        this._config = { ...this._config, ...config }
        return this._config
    }

    private set(state: LinkState, detail = ''){
        this.state = state
        this.detail = detail
        this.events.push({ t: Date.now(), state, detail })
        if(this.events.length > 200) {this.events.shift()}
        console.log('[Saint] ' + state + (detail ? ': ' + detail : ''))
        const el = document.getElementById('linkState')
        if(el) {el.innerText = state + (detail ? ' (' + detail + ')' : '')}
    }

    status(){
        return {
            state: this.state,
            detail: this.detail,
            lastError: this.lastError,
            attempts: this.attempts,
            console: this.console ? { name: this.console.deviceName, id: this.console.serverId, power: this.console.powerState, type: this.console.consoleType } : null,
            streamingSeconds: this.state === 'streaming' ? Math.round((Date.now() - this.connectedAt) / 1000) : 0,
            ice: this._player ? this._player.getIceDiagnostics() : null,
            video: this.videoInfo(),
            h264: canDecodeH264(),
            events: this.events.slice(-15),
        }
    }

    // Stream health: fps, loss, jitter, codec, chosen network route.
    async stats(){
        if(!this._player) {return { state: this.state }}
        const pc = this._player._peerConnection
        const report: any = await pc.getStats()
        const out: any = { state: this.state, video: this.videoInfo() }
        const codecs: Record<string, string> = {}
        report.forEach((r: any) => { if(r.type === 'codec') {codecs[r.id] = r.mimeType} })
        report.forEach((r: any) => {
            if(r.type === 'inbound-rtp' && r.kind === 'video'){
                out.inbound = { codec: codecs[r.codecId], fps: r.framesPerSecond, framesReceived: r.framesReceived, framesDecoded: r.framesDecoded, framesDropped: r.framesDropped, packetsLost: r.packetsLost, jitter: r.jitter, bytes: r.bytesReceived, width: r.frameWidth, height: r.frameHeight }
            }
            if(r.type === 'candidate-pair' && r.nominated && r.state === 'succeeded'){
                const local = report.get(r.localCandidateId) as any
                const remote = report.get(r.remoteCandidateId) as any
                out.route = { local: local ? local.address + ':' + local.port : '', remote: remote ? remote.address + ':' + remote.port : '', rttMs: r.currentRoundTripTime ? Math.round(r.currentRoundTripTime * 1000) : null }
            }
        })
        return out
    }

    videoInfo(){
        const v = this._player ? this._player.getVideoElement() : undefined
        if(!v) {return null}
        return { width: v.videoWidth, height: v.videoHeight, readyState: v.readyState, time: Math.round(v.currentTime * 10) / 10, paused: v.paused }
    }

    // ---- connect / reconnect ------------------------------------------------

    async connect(config: LinkConfig = {}){
        this.configure(config)
        this._wanted = true
        const gen = ++this._generation
        const max = this._config.maxAttempts || 0
        this.attempts = 0

        while(this._wanted && gen === this._generation){
            this.attempts++
            try {
                await this.attemptOnce(gen)
                return this.status()
            } catch(error: any){
                this.lastError = (error && error.message) ? error.message : String(error)
                console.warn('[Saint] attempt ' + this.attempts + ' failed:', this.lastError)
                this.teardown()
                if(max > 0 && this.attempts >= max){
                    this.set('failed', this.lastError)
                    this._wanted = false
                    return this.status()
                }
                this.set('reconnecting', 'attempt ' + (this.attempts + 1) + ' after: ' + this.lastError)
                await sleep(Math.min(2000 * this.attempts, 10000))
            }
        }
        return this.status()
    }

    async disconnect(){
        this._wanted = false
        this._generation++
        await this.stopSession()
        this.teardown()
        this.set('stopped')
        return this.status()
    }

    private async findConsole(){
        this.set('finding')
        if(!canDecodeH264()) {console.warn('[Saint] this browser cannot decode H.264: video will stay black. Use Edge or Chrome.')}
        const res: any = await withTimeout(this._api.getConsoles(), 20000, 'Console list')
        const list = (res && res.results) ? res.results : []
        if(list.length === 0){
            throw new Error('No consoles on this account. Turn on Remote features on the Xbox (Settings > Devices & connections > Remote features).')
        }
        let found = list[0]
        if(this._config.consoleId){
            found = list.find((c: any) => c.serverId === this._config.consoleId)
        } else if(this._config.consoleName){
            const want = this._config.consoleName.toLowerCase()
            found = list.find((c: any) => (c.deviceName || '').toLowerCase() === want) || list.find((c: any) => (c.deviceName || '').toLowerCase().includes(want))
        }
        if(!found){
            throw new Error('Console not found. Seen: ' + list.map((c: any) => c.deviceName + ' (' + c.serverId + ')').join(', '))
        }
        this.console = found
        return found
    }

    private async wake(found: any){
        if(found.powerState === 'On') {return found}
        this.set('waking', found.deviceName + ' is ' + found.powerState)
        const r = await fetch('/api/power/' + encodeURIComponent(found.serverId), { method: 'POST' })
        if(!r.ok){
            throw new Error('Wake failed (' + r.status + '): ' + (await r.text()).slice(0, 200))
        }
        const until = Date.now() + (this._config.wakeTimeoutMs || 90000)
        while(Date.now() < until){
            await sleep(4000)
            const again = await this.findConsole()
            if(again.powerState === 'On') {return again}
            this.set('waking', 'console reports ' + again.powerState)
        }
        throw new Error('Console did not turn on. Check Settings > General > Power options is set to Sleep, not Shutdown.')
    }

    private async attemptOnce(gen: number){
        const found = await this.wake(await this.findConsole())
        if(gen !== this._generation) {throw new Error('cancelled')}

        this.set('provisioning', found.deviceName)
        this._stream = await withTimeout(this._api.startStream('home', found.serverId), 20000, 'Session start')
        const stream = this._stream
        if(!stream || !stream.getSessionPath() || stream.getSessionPath() === '/undefined'){
            throw new Error('Session start refused by Xbox servers')
        }

        // Poll the session until Provisioned. ReadyToConnect means the console
        // wants our MSAL token first.
        const until = Date.now() + 45000
        let sentAuth = false
        for(;;){
            if(gen !== this._generation) {throw new Error('cancelled')}
            if(Date.now() > until) {throw new Error('Console never finished provisioning')}
            const st: any = await withTimeout(this._api.get(stream.getSessionPath() + '/state'), 15000, 'Session state')
            if(st && st.state === 'ReadyToConnect' && !sentAuth){
                const token = await (await fetch('/api/msal')).text()
                await stream.sendMSALAuth(token)
                sentAuth = true
            } else if(st && st.state === 'Provisioned'){
                break
            } else if(st && st.state === 'Failed'){
                const d = st.errorDetails || {}
                throw new Error('Console refused the session: ' + (d.code || '') + ' ' + (d.message || JSON.stringify(st)))
            }
            await sleep(700)
        }

        this.set('connecting', 'WebRTC to ' + (this._config.lanAddress || 'console'))
        await this.startPlayer(gen)

        this._keepalive = setInterval(() => {
            stream.sendKeepalive().then((r: any) => {
                if(r && (r.code === 'SessionNotActive' || r.code === 'SessionNotFound')){
                    console.warn('[Saint] keepalive says session ended:', r.code)
                    this.onDropped('session ended (' + r.code + ')')
                }
            }).catch(() => { /* transient */ })
        }, 30000)
    }

    private startPlayer(gen: number){
        return new Promise<void>((resolve, reject) => {
            const player = new xCloudPlayer('streamHolder')
            this._player = player
            player.setCandidateOptions({
                lanAddress: this._config.lanAddress,
                lanPorts: this._config.lanPorts,
                publicFallback: this._config.publicFallback,
            })

            let settled = false
            const timer = setTimeout(() => {
                if(settled) {return}
                settled = true
                const diag = player.getIceDiagnostics()
                reject(new Error('Stream did not connect within ' + Math.round((this._config.connectTimeoutMs || 60000) / 1000) + ' s (ice ' + diag.iceConnectionState + ', console offered ' + diag.offered.length + ' candidates)'))
            }, this._config.connectTimeoutMs || 60000)

            player.onConnectionStateChange((state) => {
                if(gen !== this._generation) {return}
                if(state === 'connected'){
                    if(!settled){
                        // The pad must attach after the message handshake: the
                        // handshake's authorization step unregisters pad 0, which
                        // would silently drop every input sent before it.
                        this.set('connecting', 'transport up, waiting for console handshake')
                        const handshakeBy = Date.now() + 15000
                        const waitHandshake = () => {
                            if(settled || gen !== this._generation) {return}
                            if(player._channels.message._handshakeCompleted){
                                settled = true
                                clearTimeout(timer)
                                this.connectedAt = Date.now()
                                // A closed message channel is the fastest sign the console
                                // went away; ICE alone can take 30 s to call it failed.
                                const mc = (player._channels.message as any)._dataChannel as RTCDataChannel
                                mc.addEventListener('close', () => {
                                    if(this._player === player) {this.onDropped('console closed the channel')}
                                })
                                this.attachPad()
                                this.set('streaming', this.console ? this.console.deviceName : '')
                                resolve()
                            } else if(Date.now() > handshakeBy){
                                settled = true
                                clearTimeout(timer)
                                reject(new Error('Connected, but the console never answered the handshake'))
                            } else {
                                setTimeout(waitHandshake, 100)
                            }
                        }
                        waitHandshake()
                    }
                } else if(state === 'failed' || state === 'closed' || state === 'disconnected'){
                    if(!settled){
                        if(state === 'failed'){
                            settled = true
                            clearTimeout(timer)
                            reject(new Error('WebRTC ' + state))
                        }
                    } else if(this.state === 'streaming'){
                        // give 'disconnected' a few seconds to recover by itself
                        const wait = state === 'disconnected' ? 5000 : 0
                        setTimeout(() => {
                            if(this._player === player && player._peerConnection.connectionState !== 'connected'){
                                this.onDropped('WebRTC ' + player._peerConnection.connectionState)
                            }
                        }, wait)
                    }
                }
            })

            player.setChatSdpHandler((offer) => {
                this._stream.sendChatSDPOffer(offer).then((r: any) => {
                    player.setRemoteOffer(JSON.parse(r.exchangeResponse).sdp)
                }).catch(() => { /* chat is optional */ })
            })

            player.createOffer().then((offer) => this._stream.sendSDPOffer(offer)).then((r: any) => {
                const answer = JSON.parse(r.exchangeResponse)
                if(answer.status && answer.status !== 'success' && !answer.sdp){
                    throw new Error('Console rejected SDP: ' + r.exchangeResponse)
                }
                player.setRemoteOffer(answer.sdp)
                return this.waitLocalCandidates(player)
            }).then(() => {
                const local = player.getIceCandidates().map((c) => JSON.stringify({ candidate: c.candidate, sdpMid: c.sdpMid, sdpMLineIndex: c.sdpMLineIndex, usernameFragment: c.usernameFragment }))
                return this._stream.sendIceCandidates(local)
            }).then((r: any) => {
                player.setRemoteIceCandidates(JSON.parse(r.exchangeResponse))
            }).catch((error) => {
                if(!settled){
                    settled = true
                    clearTimeout(timer)
                    reject(error instanceof Error ? error : new Error(JSON.stringify(error)))
                }
            })
        })
    }

    // Our own ICE candidates must exist before we send them; gathering does not
    // always report "complete", so wait for the first ones and a short settle.
    private async waitLocalCandidates(player: xCloudPlayer){
        const until = Date.now() + 3000
        while(Date.now() < until && player.getIceCandidates().length === 0 && player._peerConnection.iceGatheringState !== 'complete'){
            await sleep(50)
        }
        if(player._peerConnection.iceGatheringState !== 'complete') {await sleep(400)}
        if(player.getIceCandidates().length === 0) {throw new Error('No local network candidates (is the network adapter up?)')}
    }

    private onDropped(reason: string){
        if(!this._wanted || this.state !== 'streaming') {return}
        this.lastError = reason
        this.teardown()
        if(this._config.autoReconnect){
            this.set('reconnecting', reason)
            this.connect()
        } else {
            this.set('failed', reason)
        }
    }

    private async stopSession(){
        if(this._stream){
            try { await withTimeout(this._stream.stop(), 5000, 'stop') } catch(e) { /* ignore */ }
        }
    }

    private teardown(){
        clearInterval(this._keepalive)
        this.releaseAll()
        if(this._gamepad){ try { this._gamepad.detach() } catch(e) { /* ignore */ } }
        this._gamepad = undefined
        if(this._player){ try { this._player.destroy() } catch(e) { /* ignore */ } }
        this._player = undefined
        const holder = document.getElementById('streamHolder')
        if(holder) {holder.innerHTML = ''}
    }

    // ---- controller -----------------------------------------------------------

    private attachPad(){
        if(!this._player) {return}
        // No physical pad and no keyboard capture: input only comes from this API,
        // and it keeps working when the window is in the background.
        this._gamepad = new Gamepad(0, { enable_keyboard: false, enable_gamepad: false, gamepad_force_capture: true })
        this._gamepad.attach(this._player)
    }

    private requirePad(){
        if(!this._gamepad || this.state !== 'streaming') {throw new Error('not streaming (state: ' + this.state + ')')}
        return this._gamepad
    }

    // value 0..1 for buttons/triggers, -1..1 for axes. Held until set back to 0.
    setInput(name: string, value: number){
        if(!BUTTONS.includes(name)) {throw new Error('unknown input ' + name + '; use one of ' + BUTTONS.join(', '))}
        const pad = this.requirePad()
        // The input frame drops a key once it reads 0, so a tiny non-zero value
        // keeps an axis "held" at centre only when asked for explicitly.
        pad.sendButtonState(name, value)
        if(value === 0) {delete this._held[name]} else {this._held[name] = value}
        return { ok: true, held: { ...this._held } }
    }

    async press(name: string, ms = 80){
        this.setInput(name, 1)
        await sleep(Math.max(30, ms))
        this.setInput(name, 0)
        return { ok: true }
    }

    stick(side: 'left' | 'right', x: number, y: number){
        const clamp = (v: number) => Math.max(-1, Math.min(1, Number(v) || 0))
        const p = side === 'right' ? 'RightThumb' : 'LeftThumb'
        this.setInput(p + 'XAxis', clamp(x))
        this.setInput(p + 'YAxis', clamp(y))
        return { ok: true, held: { ...this._held } }
    }

    // Many inputs in one call (one page round trip per reflex tick instead of one per input).
    applyInputs(set: Record<string, number>){
        const pad = this.requirePad()
        for(const name of Object.keys(set || {})){
            if(!BUTTONS.includes(name)) {throw new Error('unknown input ' + name + '; use one of ' + BUTTONS.join(', '))}
        }
        for(const [name, raw] of Object.entries(set || {})){
            const axis = name.endsWith('Axis')
            const value = Math.max(axis ? -1 : 0, Math.min(1, Number(raw) || 0))
            pad.sendButtonState(name, value)
            if(value === 0) {delete this._held[name]} else {this._held[name] = value}
        }
        return { ok: true, held: { ...this._held } }
    }

    releaseAll(){
        if(this._gamepad){
            for(const name of Object.keys(this._held)){
                try { this._gamepad.sendButtonState(name, 0) } catch(e) { /* ignore */ }
            }
        }
        this._held = {}
        return { ok: true }
    }
}

const link = new SaintLink()
;(window as any).saint = link

window.addEventListener('load', async () => {
    try {
        const cfg = await (await fetch('/api/config')).json()
        link.configure(cfg)
        const label = document.getElementById('linkTarget')
        if(label) {label.innerText = (cfg.consoleName || cfg.consoleId || 'first console') + (cfg.lanAddress ? ' via LAN ' + cfg.lanAddress : '')}
        if(cfg.autoConnect) {link.connect()}
    } catch(e){
        console.warn('[Saint] no /api/config:', e)
    }
})

export { link }
