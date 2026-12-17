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
    await xbox.setContent('<canvas id="c" width="320" height="180"></canvas>')
    await xbox.evaluate(() => {
        const w = window
        w.inputMasks = []
        w.handshakes = 0
        w.sessions = 0
        const c = document.getElementById('c')
        const ctx = c.getContext('2d')
        let n = 0
        setInterval(() => { ctx.fillStyle = 'hsl(' + (n++ % 360) + ',80%,50%)'; ctx.fillRect(0, 0, 320, 180); ctx.fillStyle = '#fff'; ctx.font = '30px sans-serif'; ctx.fillText('FAKE XBOX ' + n, 20, 100) }, 33)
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
                                w.inputMasks.push({ mask, lx })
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
            const ans = await pc.createAnswer()
            await pc.setLocalDescription(ans)
            // Gathering never reports "complete" in some containers; a UDP host candidate is enough.
            for(let i = 0; i < 50 && !w.candidates.some(c => / udp /i.test(c)); i++) {await new Promise(r => setTimeout(r, 100))}
            return pc.localDescription.sdp.split('\r\n').filter(l => !l.startsWith('a=candidate') && !l.startsWith('a=end-of-candidates')).join('\r\n')
        }
        w.addRemote = async (list) => { for(const c of list){ try { await w.pc.addIceCandidate(c) } catch(e) {} } }
        w.drop = () => { if(w.pc) {w.pc.close()} }
    })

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

main().catch((e) => { console.error(e); process.exit(1) })
