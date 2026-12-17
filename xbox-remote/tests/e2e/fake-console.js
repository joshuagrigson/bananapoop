// End-to-end check of Saint Link against a stand-in console.
//
// A second browser plays the Xbox: it answers the WebRTC offer, streams a
// test video, acks the message handshake and decodes controller packets.
// The stand-in xHome API hands back ONLY an unreachable Teredo candidate, the
// way a console behind a broken Teredo path does. The stream can therefore only
// come up through Saint Link's injected LAN candidate.
//
//   npm run build && node tests/e2e/fake-console.js
//
// Needs a Chromium binary: SAINT_BROWSER_PATH (default /opt/pw-browsers/chromium-1243/chrome-linux64/chrome).
//
// SAINT_SENSE=1 adds the perception stage: the fake console streams synthetic
// GTA-style HUD frames (1280x720) plus a police-siren tone, and Saint Sense
// (sense/, Python) reads them back through Saint Link's /saint/grab and /saint/audio.

const fs = require('fs')
const os = require('os')
const path = require('path')
const { spawn } = require('child_process')
const express = require('express')
const { chromium } = require('playwright-core')

const ROOT = path.resolve(__dirname, '..', '..')
const BROWSER = process.env.SAINT_BROWSER_PATH || '/opt/pw-browsers/chromium-1243/chrome-linux64/chrome'
const API_PORT = 8799
const SAINT_PORT = 8791
const sleep = (ms) => new Promise(r => setTimeout(r, ms))
const SENSE = !!process.env.SAINT_SENSE
const SENSE_PORT = 8793
// SAINT_REFLEX=1 (with SAINT_SENSE=1) adds the reflex stage: Saint Reflex runs inside Saint Sense, armed,
// and its commands have to reach the stand-in console's controller channel.
const REFLEX = !!process.env.SAINT_REFLEX
const REFLEX_SENSE_PORT = 8795
const REFLEX_PORT = 8794
const PY = process.env.PYTHON || 'python3'

function lanIp(){
    for(const list of Object.values(os.networkInterfaces())){
        for(const a of list){ if(a.family === 'IPv4' && !a.internal) {return a.address} }
    }
    return '127.0.0.1'
}

// Encode an IPv4:port as a Teredo address (bits inverted, RFC 4380).
function teredoFor(ip, port){
    const b = ip.split('.').map(n => (~Number(n)) & 0xff)
    const p = (~port) & 0xffff
    const h = (n) => n.toString(16).padStart(2, '0')
    return '2001:0:4137:9e76:0:' + p.toString(16).padStart(4, '0') + ':' + h(b[0]) + h(b[1]) + ':' + h(b[2]) + h(b[3])
}

const results = []
function check(name, ok, info = ''){
    results.push({ name, ok })
    console.log((ok ? 'PASS ' : 'FAIL ') + name + (info ? '  ' + info : ''))
}

async function main(){
    const ip = lanIp()
    console.log('LAN ip for the fake console:', ip)

    // ---- the "console" browser ----------------------------------------------------
    const consoleBrowser = await chromium.launch({
        executablePath: BROWSER,
        args: ['--disable-features=WebRtcHideLocalIpsWithMdns', '--use-fake-device-for-media-stream'],
    })
    const xbox = await consoleBrowser.newPage()
    xbox.on('console', m => { if(process.env.VERBOSE) {console.log('xbox:', m.text().slice(0, 200))} })
    xbox.on('pageerror', e => console.log('xbox error:', e.message))
    let hud = null
    if(SENSE){
        // Two synthetic HUD frames with known truth: calm, then under attack.
        const { spawnSync } = require('child_process')
        const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'saint-hud-'))
        const render = (name, truth) => {
            const out = path.join(dir, name + '.png')
            const r = spawnSync(PY, ['-m', 'saint_sense', 'render', out, JSON.stringify(truth)], { cwd: path.join(ROOT, 'sense'), encoding: 'utf8' })
            if(r.status !== 0) {throw new Error('saint_sense render failed: ' + r.stderr)}
            return 'data:image/png;base64,' + fs.readFileSync(out).toString('base64')
        }
        hud = {
            calm: render('calm', { health: 0.8, armor: 0.5, wanted: 0, route: 30 }),
            attack: render('attack', { health: 0.45, armor: 0.1, wanted: 3, route: -45, help: 'Press Y to enter the vehicle', blips: [['enemy', -50, 0.55], ['enemy', 40, 0.7]] }),
        }
    }
    await xbox.setContent(SENSE ? '<canvas id="c" width="1280" height="720"></canvas>' : '<canvas id="c" width="320" height="180"></canvas>')
    if(SENSE){
        await xbox.evaluate(async (h) => {
            const load = (src) => new Promise((res) => { const i = new Image(); i.onload = () => res(i); i.src = src })
            window.hudImgs = { calm: await load(h.calm), attack: await load(h.attack) }
            window.hudShow = 'calm'
            const c = document.getElementById('c')
            const ctx = c.getContext('2d')
            let n = 0
            // redraw every frame (canvas capture only sends changed frames); a tiny moving tick keeps the encoder busy
            setInterval(() => { ctx.drawImage(window.hudImgs[window.hudShow], 0, 0); ctx.fillStyle = '#000'; ctx.fillRect(640 + (n++ % 40), 360, 2, 2) }, 33)
            // a siren: one loud tone sweeping 550-1350 Hz, 0.8 Hz
            const ac = new AudioContext()
            const osc = ac.createOscillator()
            const lfo = ac.createOscillator()
            const depth = ac.createGain()
            osc.frequency.value = 950
            lfo.frequency.value = 0.8
            depth.gain.value = 400
            lfo.connect(depth).connect(osc.frequency)
            const vol = ac.createGain()
            vol.gain.value = 0.0
            window.sirenOn = (on) => { vol.gain.value = on ? 0.3 : 0.0 }
            const dest = ac.createMediaStreamDestination()
            osc.connect(vol).connect(dest)
            osc.start(); lfo.start()
            window.audioTrack = dest.stream.getAudioTracks()[0]
        }, hud)
    }
    await xbox.evaluate((sense) => {
        const w = window
        w.inputMasks = []
        w.handshakes = 0
        w.sessions = 0
        const c = document.getElementById('c')
        const ctx = c.getContext('2d')
        let n = 0
        if(!sense) {setInterval(() => { ctx.fillStyle = 'hsl(' + (n++ % 360) + ',80%,50%)'; ctx.fillRect(0, 0, 320, 180); ctx.fillStyle = '#fff'; ctx.font = '30px sans-serif'; ctx.fillText('FAKE XBOX ' + n, 20, 100) }, 33)}
        w.answer = async (offerSdp) => {
            if(w.pc) {w.pc.close()}
            w.sessions++
            const pc = new RTCPeerConnection({})
            w.pc = pc
            w.candidates = []
            pc.onicecandidate = (e) => { if(e.candidate) {w.candidates.push(e.candidate.candidate)} }
            pc.ondatachannel = (e) => {
                const ch = e.channel
                ch.binaryType = 'arraybuffer'
                console.log('datachannel', ch.label)
                ch.onmessage = (m) => {
                    const text = (typeof m.data === 'string') ? m.data : new TextDecoder().decode(m.data)
                    if(ch.label !== 'input') {console.log('msg on', ch.label, text.slice(0, 80))}
                    if(ch.label === 'message'){
                        const d = JSON.parse(text)
                        if(d.type === 'Handshake'){ w.handshakes++; ch.send(JSON.stringify({ type: 'HandshakeAck', version: 'messageV1', id: d.id, cv: '0' })) }
                    } else if(ch.label === 'input' && m.data instanceof ArrayBuffer){
                        const v = new DataView(m.data)
                        const rt = v.getUint16(0, true)
                        let o = 14
                        if(rt & 1){ const k = v.getUint8(o); o += 1 + 28 * k }
                        if(rt & 2){
                            const k = v.getUint8(o); o += 1
                            for(let i = 0; i < k; i++){
                                const mask = v.getUint16(o + 1, true)
                                const lx = v.getInt16(o + 3, true)
                                w.inputMasks.push({ mask, lx, t: Date.now() })
                                o += 23
                            }
                        }
                    }
                }
            }
            const stream = c.captureStream(30)
            pc.ontrack = () => {}
            await pc.setRemoteDescription({ type: 'offer', sdp: offerSdp })
            const videoTx = pc.getTransceivers().find(t => t.receiver.track.kind === 'video')
            videoTx.direction = 'sendonly'
            await videoTx.sender.replaceTrack(stream.getVideoTracks()[0])
            const audioTx = pc.getTransceivers().find(t => t.receiver.track.kind === 'audio')
            if(audioTx && w.audioTrack){ audioTx.direction = 'sendonly'; await audioTx.sender.replaceTrack(w.audioTrack) }
            const ans = await pc.createAnswer()
            await pc.setLocalDescription(ans)
            // Gathering never reports "complete" in some containers; a UDP host candidate is enough.
            for(let i = 0; i < 50 && !w.candidates.some(c => / udp /i.test(c)); i++) {await new Promise(r => setTimeout(r, 100))}
            return pc.localDescription.sdp.split('\r\n').filter(l => !l.startsWith('a=candidate') && !l.startsWith('a=end-of-candidates')).join('\r\n')
        }
        w.addRemote = async (list) => { for(const c of list){ try { await w.pc.addIceCandidate(c) } catch(e) {} } }
        w.drop = () => { if(w.pc) {w.pc.close()} }
    }, SENSE)

    // ---- stand-in xHome API -----------------------------------------------------------
    const api = express()
    api.use(express.json())
    let power = 'ConnectedStandby'
    let sessionN = 0
    const sessions = {}
    api.get('/v6/servers/home', (req, res) => res.json({ totalItems: 1, continuationToken: null, results: [{ deviceName: 'Living room Xbox', serverId: 'F4000000TEST', powerState: power, consoleType: 'XboxSeriesS', playPath: '', outOfHomeWarning: false, wirelessWarning: true, isDevKit: false }] }))
    api.post('/fake/wake/:id', (req, res) => { setTimeout(() => { power = 'On' }, 3000); res.send('woken') })
    api.post('/v5/sessions/home/play', (req, res) => {
        const id = 'S' + (++sessionN)
        sessions[id] = { state: 'Provisioning', t: Date.now() }
        res.json({ sessionId: id, sessionPath: 'v5/sessions/home/' + id, state: 'Provisioning' })
    })
    api.get('/v5/sessions/home/:id/state', (req, res) => {
        const s = sessions[req.params.id]
        if(!s) {return res.status(404).json({ code: 'SessionNotFound' })}
        if(s.state === 'Provisioning' && Date.now() - s.t > 1000) {s.state = 'ReadyToConnect'}
        res.json({ state: s.state })
    })
    api.post('/v5/sessions/home/:id/connect', (req, res) => { sessions[req.params.id].state = 'Provisioned'; res.status(202).end() })
    api.post('/v5/sessions/home/:id/sdp', async (req, res) => {
        const sdp = await xbox.evaluate((o) => window.answer(o), req.body.sdp)
        sessions[req.params.id].sdp = sdp
        res.status(202).end()
    })
    api.get('/v5/sessions/home/:id/sdp', (req, res) => {
        const s = sessions[req.params.id]
        if(!s.sdp) {return res.status(204).end()}
        res.json({ exchangeResponse: JSON.stringify({ messageType: 'answer', sdp: s.sdp, status: 'success' }), errorDetails: null })
    })
    api.post('/v5/sessions/home/:id/ice', async (req, res) => {
        const list = (req.body.candidates || []).map(s => JSON.parse(s))
        await xbox.evaluate((l) => window.addRemote(l), list)
        res.status(202).end()
    })
    api.get('/v5/sessions/home/:id/ice', async (req, res) => {
        const real = await xbox.evaluate(() => window.candidates)
        const udp = real.map(c => c.split(' ')).find(p => p[2].toLowerCase() === 'udp' && p[4] === ip)
        if(!udp) {return res.status(500).json({ error: 'console has no LAN udp candidate', real })}
        const port = Number(udp[5])
        // Only a Teredo address that encodes an unreachable public IP (TEST-NET-3) and the real port.
        const t = teredoFor('203.0.113.9', port)
        res.json({ exchangeResponse: JSON.stringify([
            { candidate: 'a=candidate:1 1 UDP 2130706431 ' + t + ' ' + port + ' typ host ', messageType: 'iceCandidate', sdpMLineIndex: '0', sdpMid: '0' },
            { candidate: 'a=end-of-candidates', messageType: 'iceCandidate', sdpMLineIndex: '0', sdpMid: '0' },
        ]), errorDetails: null })
    })
    api.post('/v5/sessions/home/:id/keepalive', (req, res) => res.json({ alertSeconds: 1800 }))
    api.delete('/v5/sessions/home/:id', (req, res) => { delete sessions[req.params.id]; res.status(200).json({}) })
    const apiServer = api.listen(API_PORT, '127.0.0.1')

    // ---- Saint Link -----------------------------------------------------------------------
    const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'saint-e2e-'))
    const cfgFile = path.join(tmp, 'saint.config.json')
    fs.writeFileSync(cfgFile, JSON.stringify({ port: SAINT_PORT, lanAddress: ip, browser: 'chromium', headless: true, autoConnect: true, maxAttempts: 3 }))
    const child = spawn(process.execPath, [path.join(ROOT, 'dist/bin/saint.js')], {
        env: { ...process.env, SAINT_CONFIG: cfgFile, SAINT_XHOME_HOST: 'http://127.0.0.1:' + API_PORT, SAINT_BROWSER_PATH: BROWSER, SAINT_PROFILE: path.join(tmp, 'profile') },
        stdio: ['ignore', 'pipe', 'pipe'],
    })
    const logLines = []
    child.stdout.on('data', d => { const s = d.toString(); logLines.push(s); if(process.env.VERBOSE) {process.stdout.write(s)} })
    child.stderr.on('data', d => { const s = d.toString(); logLines.push(s); process.stderr.write(s) })

    const base = 'http://127.0.0.1:' + SAINT_PORT
    const get = async (p) => (await fetch(base + p)).json()
    const post = async (p, body = {}) => (await fetch(base + p, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })).json()
    const waitState = async (want, ms) => {
        const until = Date.now() + ms
        let s = null
        while(Date.now() < until){
            try { s = await get('/saint/status'); if(s.state === want) {return s} } catch(e) { /* not up yet */ }
            await sleep(500)
        }
        return s
    }

    try {
        const t0 = Date.now()
        let s = await waitState('streaming', 90000)
        check('wakes the console and reaches streaming with no clicks', s && s.state === 'streaming', s ? s.state + ' ' + (s.lastError || '') + ' in ' + Math.round((Date.now() - t0) / 1000) + ' s' : 'no status')
        check('woke the console from standby', s && s.events && s.events.some(e => e.state === 'waking'))
        check('console offered only an unreachable Teredo candidate', s && s.ice && s.ice.offered.length === 2 && s.ice.offered[0].includes('2001:0:'))
        check('LAN candidate was applied first', s && s.ice && s.ice.applied[0].includes(' ' + ip + ' '), s && s.ice ? s.ice.applied[0] : '')

        const before = (await xbox.evaluate(() => window.inputMasks.length))
        await post('/saint/press', { button: 'A', ms: 150 })
        await sleep(300)
        const masks = await xbox.evaluate(() => window.inputMasks)
        const sawA = masks.slice(before).some(m => (m.mask & 16) !== 0)
        const releasedA = masks.length > 0 && (masks[masks.length - 1].mask & 16) === 0
        check('A press reached the console', sawA, (masks.length - before) + ' gamepad frames')
        check('A was released afterwards', releasedA)

        await post('/saint/stick', { side: 'left', x: 1, y: 0 })
        await sleep(200)
        const held = await xbox.evaluate(() => window.inputMasks[window.inputMasks.length - 1])
        await post('/saint/release')
        await sleep(200)
        const after = await xbox.evaluate(() => window.inputMasks[window.inputMasks.length - 1])
        check('left stick held right, then released', held.lx > 30000 && after.lx === 0, 'lx ' + held.lx + ' -> ' + after.lx)

        await sleep(1500)
        if(process.env.VERBOSE){
            const st = await xbox.evaluate(async () => { const out = []; (await window.pc.getStats()).forEach(r => { if(r.type === 'outbound-rtp' || r.type === 'codec') {out.push(r.type + ' ' + (r.kind || r.mimeType) + ' enc=' + r.framesEncoded + ' sent=' + r.bytesSent + ' lim=' + r.qualityLimitationReason)} }); return out })
            console.log('xbox stats:', st)
        }
        const stats = await get('/saint/stats')
        if(process.env.VERBOSE) {console.log('saint stats:', JSON.stringify(stats))}
        check('stream route is the LAN address', stats.route && stats.route.remote.startsWith(ip + ':'), stats.route ? stats.route.remote : 'no route')
        const vs = stats.video
        check('video is playing', vs && vs.width > 0 && vs.time > 0, JSON.stringify(vs))
        const frame = await fetch(base + '/saint/frame')
        const buf = Buffer.from(await frame.arrayBuffer())
        fs.writeFileSync(path.join(tmp, 'frame.jpg'), buf)
        check('frame grab returns a JPEG', frame.ok && buf[0] === 0xff && buf[1] === 0xd8, buf.length + ' bytes, ' + path.join(tmp, 'frame.jpg'))

        if(SENSE) {await senseStage(base, xbox, tmp)}
        if(SENSE && REFLEX) {await reflexStage(base, xbox)}

        // Drop the stream from the console side: Saint Link must come back by itself.
        await xbox.evaluate(() => window.drop())
        const r0 = Date.now()
        const until = Date.now() + 20000
        while(Date.now() < until && (await get('/saint/status')).state === 'streaming') {await sleep(250)}
        const noticed = Math.round((Date.now() - r0) / 100) / 10
        s = await waitState('streaming', 60000)
        const sessionsNow = await xbox.evaluate(() => window.sessions)
        check('reconnects by itself after the console drops', s && s.state === 'streaming' && sessionsNow >= 2, 'noticed in ' + noticed + ' s, back in ' + Math.round((Date.now() - r0) / 1000) + ' s, sessions ' + sessionsNow)

        const b2 = (await xbox.evaluate(() => window.inputMasks.length))
        await post('/saint/press', { button: 'Y', ms: 120 })
        await sleep(300)
        const m2 = await xbox.evaluate(() => window.inputMasks)
        check('input works after the reconnect', m2.slice(b2).some(m => (m.mask & 128) !== 0))

        s = await post('/saint/disconnect')
        check('disconnect stops cleanly', s.state === 'stopped')
    } finally {
        child.kill()
        apiServer.close()
        await consoleBrowser.close()
    }

    const failed = results.filter(r => !r.ok)
    console.log('\n' + (results.length - failed.length) + '/' + results.length + ' checks passed')
    if(failed.length && !process.env.VERBOSE){ console.log('--- saint-link log ---\n' + logLines.join('').split('\n').slice(-60).join('\n')) }
    process.exit(failed.length ? 1 : 0)
}

// ---- perception stage (SAINT_SENSE=1) --------------------------------------------------
async function senseStage(base, xbox, tmp){
    // WebRTC starts low and ramps the resolution up, so give it a few seconds to reach 720p
    let g, gb
    for(let i = 0; i < 12; i++) {
        g = await fetch(base + '/saint/grab?w=960')
        gb = Buffer.from(await g.arrayBuffer())
        if(g.headers.get('x-source-size') === '1280x720') {break}
        await new Promise(r => setTimeout(r, 500))
    }
    fs.writeFileSync(path.join(tmp, 'grab.jpg'), gb)
    const srcW = parseInt((g.headers.get('x-source-size') || '0').split('x')[0], 10)
    check('fast grab returns a JPEG (960 px or the stream size if smaller)', g.ok && gb[0] === 0xff && srcW >= 640, gb.length + ' bytes, source ' + g.headers.get('x-source-size'))
    const tg = Date.now()
    for(let i = 0; i < 10; i++) {await (await fetch(base + '/saint/grab?w=960')).arrayBuffer()}
    check('grab is fast enough for 10+ Hz', (Date.now() - tg) / 10 < 90, Math.round((Date.now() - tg) / 10) + ' ms per grab')

    const py = spawn(PY, ['-m', 'saint_sense', '--profile', 'synthetic', 'run', '--source', 'saintlink:' + base, '--port', String(SENSE_PORT), '--quiet'], { cwd: path.join(ROOT, 'sense'), stdio: ['ignore', 'pipe', 'pipe'] })
    const pyLog = []
    py.stdout.on('data', d => pyLog.push(d.toString()))
    py.stderr.on('data', d => pyLog.push(d.toString()))
    const sense = 'http://127.0.0.1:' + SENSE_PORT
    const sget = async (p) => (await fetch(sense + p)).json()
    try {
        let st = null
        const until = Date.now() + 20000
        while(Date.now() < until){
            try { st = await sget('/sense/state'); if(st.hud && st.health != null && st.route) {break} } catch(e) { /* starting */ }
            await sleep(300)
        }
        await sleep(1500)
        st = await sget('/sense/state')
        console.log('     calm state:', JSON.stringify({ mode: st.mode, health: st.health, armor: st.armor, wanted: st.wanted, route: st.route && st.route.bearing, enemies: st.enemies }))
        check('reads the calm HUD through the stream', st.mode === 'gameplay' && Math.abs(st.health - 0.8) < 0.06 && Math.abs(st.armor - 0.5) < 0.06 && st.wanted === 0 && st.route && Math.abs(st.route.bearing - 30) < 15,
            'health ' + st.health + ' armor ' + st.armor + ' wanted ' + st.wanted + ' route ' + (st.route && st.route.bearing))

        // Trouble starts on the console: hit, 3 stars, enemies, a prompt, a siren.
        const ev0 = (await sget('/sense/events?since=0')).last
        await xbox.evaluate(() => { window.hudShow = 'attack'; window.sirenOn(true) })
        const t0 = Date.now()
        const w = await sget('/sense/wait?since=' + ev0 + '&types=wanted_up&timeout=10')
        const lat = Date.now() - t0
        check('wanted level change arrives through the stream fast', w.events.length > 0 && w.events[0].level === 3 && lat < 1500, lat + ' ms from console to event')
        await sleep(3500)
        st = await sget('/sense/state')
        const evs = (await sget('/sense/events?since=' + ev0)).events.map(e => e.type)
        console.log('     attack state:', JSON.stringify({ health: st.health, armor: st.armor, wanted: st.wanted, enemies: st.enemies, route: st.route && st.route.bearing, text: st.text, audio: st.audio, threat: st.threat }))
        console.log('     events:', evs.join(', '))
        check('reads the attack HUD', Math.abs(st.health - 0.45) < 0.06 && st.wanted === 3 && st.enemies === 2 && st.route && Math.abs(st.route.bearing + 45) < 15, 'health ' + st.health + ' wanted ' + st.wanted + ' enemies ' + st.enemies)
        check('damage and enemy events fired', evs.includes('damage') && evs.includes('enemies_near'))
        const ocr = (await sget('/sense/full')).text
        if(ocr && ocr.data && ocr.data.ocr !== 'none'){ check('read the button prompt', evs.includes('prompt') && /press/i.test(st.text.help || '') && /enter the/i.test(st.text.help || ''), st.text && st.text.help) }
        else { check('saw the help box (no OCR installed)', evs.includes('help') || evs.includes('prompt')) }
        const au = await (await fetch(base + '/saint/audio?since=0')).json()
        check('game audio meter is live', au.live && au.frames.length > 20, (au.frames || []).length + ' frames')
        check('heard the siren', evs.includes('siren'), JSON.stringify(st.audio))
        check('threat level rose', st.threat && st.threat.level >= 0.5, JSON.stringify(st.threat))
        const ag = await sget('/sense/agents')
        check('no agent errors', Object.keys(ag.errors).length === 0, JSON.stringify(ag.errors))
    } finally {
        py.kill()
        await xbox.evaluate(() => { window.hudShow = 'calm'; window.sirenOn(false) })
        if(process.env.VERBOSE) {console.log(pyLog.join(''))}
    }
}

// ---- reflex stage (SAINT_SENSE=1 SAINT_REFLEX=1) ----------------------------------------
async function reflexStage(base, xbox){
    const args = ['-m', 'saint_sense', '--profile', 'synthetic', 'run', '--source', 'saintlink:' + base, '--port', String(REFLEX_SENSE_PORT),
        '--reflex', '--arm', '--reflex-port', String(REFLEX_PORT), '--goal', '{"combat": "never"}', '--quiet']
    const py = spawn(PY, args, { cwd: path.join(ROOT, 'sense'), stdio: ['ignore', 'pipe', 'pipe'] })
    const pyLog = []
    py.stdout.on('data', d => pyLog.push(d.toString()))
    py.stderr.on('data', d => pyLog.push(d.toString()))
    const reflex = 'http://127.0.0.1:' + REFLEX_PORT
    const rget = async (p) => (await fetch(reflex + p)).json()
    const masks = async () => xbox.evaluate(() => window.inputMasks)
    try {
        let st = null
        const until = Date.now() + 20000
        while(Date.now() < until){
            try { st = await rget('/reflex/state'); if(st.channels && st.channels.LeftThumbXAxis) {break} } catch(e) { /* starting */ }
            await sleep(300)
        }
        await sleep(1000)
        st = await rget('/reflex/state')
        const m0 = await masks()
        const steer = m0.slice(-20).filter(m => m.lx > 3000)
        check('reflexes armed and walking toward the route (route 30 deg right)', st.armed && st.channels.LeftThumbXAxis && st.channels.LeftThumbXAxis.by === 'navigate',
            st.channels.LeftThumbXAxis ? st.channels.LeftThumbXAxis.why : JSON.stringify(st.channels))
        check('route steering reached the console controller', steer.length > 0, steer.length ? 'lx ' + steer[steer.length - 1].lx : 'no lx > 0 in the last 20 gamepad frames')

        // The console shows a hit: the flinch reflex must press cover (RB) by itself.
        const n0 = (await masks()).length
        const t0 = Date.now()
        await xbox.evaluate(() => { window.hudShow = 'attack' })
        let rb = null
        const until2 = Date.now() + 5000
        while(Date.now() < until2 && !rb){
            rb = (await masks()).slice(n0).find(m => m.mask & 8192)
            if(!rb) {await sleep(20)}
        }
        check('hit on the console -> reflex takes cover (RB) with no model call', !!rb, rb ? (rb.t - t0) + ' ms from the console showing the hit to RB arriving back at it' : 'no RB seen')
        await sleep(2500)
        st = await rget('/reflex/state')
        console.log('     reflex state:', JSON.stringify({ channels: Object.fromEntries(Object.entries(st.channels).map(([k, v]) => [k, v.by + ': ' + v.why])), reaction_ms: st.reaction_ms, step_ms: st.step_ms, prompts: st.prompts }))
        check('no pad errors', st.pad_errors === 0, st.pad_error)
        if(st.prompts && st.prompts.length) {check('answered "Press Y to enter the vehicle" (Y reached the console)', (await masks()).slice(n0).some(m => m.mask & 128))}

        // Disarm: everything is let go at the console.
        await fetch(reflex + '/reflex/arm', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{"on": false}' })
        await sleep(500)
        const last = (await masks()).slice(-1)[0]
        check('disarm lets go of the whole pad at the console', last && last.mask === 0 && last.lx === 0, JSON.stringify(last))
    } finally {
        py.kill()
        await xbox.evaluate(() => { window.hudShow = 'calm' })
        if(process.env.VERBOSE) {console.log(pyLog.join(''))}
    }
}

main().catch((e) => { console.error(e); process.exit(1) })
