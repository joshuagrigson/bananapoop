// Saint Link: open source Xbox Remote Play host for MARK-1.
//
//   node dist/bin/saint.js            serve + open the player in Edge + connect
//   node dist/bin/saint.js auth       one-time Microsoft sign-in (device code)
//   node dist/bin/saint.js status     print the running link's status (exit 0 = streaming)
//
// Control API (localhost only), for Saint's bridge:
//   GET  /saint/status                 state, console, ICE diagnostics
//   POST /saint/connect                connect (wakes the console if needed)
//   POST /saint/disconnect
//   POST /saint/press   {"button":"A","ms":80}
//   POST /saint/set     {"name":"RightTrigger","value":1}   held until set to 0
//   POST /saint/stick   {"side":"left","x":0,"y":-1}
//   POST /saint/release                let go of everything
//   GET  /saint/stats                  fps, loss, codec, network route
//   GET  /saint/frame                  JPEG of the current video frame
//   GET  /saint/grab?w=960&q=0.8        fast scaled JPEG for the perception agents (X-Frame-* headers)
//   GET  /saint/audio?since=0           game audio loudness + spectrum log (50 ms steps)

import fs from 'fs'
import path from 'path'
import crypto from 'crypto'
import express from 'express'
import { TokenStore, Msal } from 'xal-node'
import ApiClient from '../apiclient'

const ROOT = path.resolve(__dirname, '..', '..')
const CONFIG_FILE = process.env.SAINT_CONFIG || path.join(ROOT, 'saint.config.json')
const TOKEN_FILE = process.env.SAINT_TOKENS || path.join(ROOT, '.xbox.tokens.json')

interface SaintConfig {
    port: number;
    consoleName: string;
    consoleId: string;
    lanAddress: string;
    lanPorts: number[];
    publicFallback: boolean;
    autoConnect: boolean;
    autoReconnect: boolean;
    maxAttempts: number;
    browser: 'msedge' | 'chrome' | 'chromium' | 'none';
    headless: boolean;
    windowSize: { width: number; height: number };
}

const DEFAULTS: SaintConfig = {
    port: 8790,
    consoleName: '',
    consoleId: '',
    lanAddress: '',
    lanPorts: [9002],
    publicFallback: true,
    autoConnect: true,
    autoReconnect: true,
    maxAttempts: 4,
    browser: 'msedge',
    headless: false,
    windowSize: { width: 1280, height: 760 },
}

function loadConfig(): SaintConfig {
    let file = {}
    if(fs.existsSync(CONFIG_FILE)){
        file = JSON.parse(fs.readFileSync(CONFIG_FILE, 'utf8'))
    }
    return { ...DEFAULTS, ...file }
}

const log = (...a: any[]) => console.log(new Date().toISOString().slice(11, 19), '[saint-link]', ...a)

// ---- auth -------------------------------------------------------------------

class Tokens {
    store = new TokenStore()
    msal: Msal
    home: ApiClient | undefined
    expiresAt = 0

    constructor(){
        this.store.load(TOKEN_FILE, true)
        this.msal = new Msal(this.store)
    }

    // SAINT_XHOME_HOST points everything at a stand-in xHome API (tests/e2e).
    fake = process.env.SAINT_XHOME_HOST || ''

    hasLogin(){
        if(this.fake !== '') {return true}
        // A device-code (MSAL) login never makes a SISU token, so hasValidAuthTokens()
        // stays false. A saved user token with a refresh token is enough for us.
        const u: any = this.store.getUserToken()
        return this.store.hasValidAuthTokens() || !!(u && u.data && u.data.refresh_token)
    }

    async deviceCodeLogin(){
        const code = await this.msal.doDeviceCodeAuth()
        console.log('\n' + code.message + '\n')
        await this.msal.doPollForDeviceCodeAuth(code.device_code, code.expires_in * 1000)
        await this.msal.refreshUserToken()
        console.log('Signed in. Tokens saved to', TOKEN_FILE)
    }

    async homeClient(){
        if(this.fake !== ''){
            if(!this.home) {this.home = new ApiClient({ host: this.fake })}
            return this.home
        }
        if(this.home && Date.now() < this.expiresAt) {return this.home}
        const t = await this.msal.getStreamingTokens()
        this.home = new ApiClient({ host: t.xHomeToken.getDefaultRegion().baseUri, token: t.xHomeToken.data.gsToken })
        // refresh well before the token's own expiry
        this.expiresAt = Date.now() + Math.max(60, (t.xHomeToken.data.durationInSeconds || 3600) - 300) * 1000
        log('xHome token ready for', t.xHomeToken.getDefaultRegion().baseUri)
        return this.home
    }

    async msalUserToken(){
        if(this.fake !== '') {return 'fake-user-token'}
        const t: any = await this.msal.getMsalToken()
        return t.data.lpt
    }

    async webToken(){
        const t: any = await this.msal.getWebToken()
        return { uhs: t.data.DisplayClaims.xui[0].uhs, token: t.data.Token }
    }
}

// SmartGlass power-on through Xbox Live (same call the Xbox app makes).
async function wakeConsole(tokens: Tokens, liveId: string){
    if(tokens.fake !== ''){
        const r = await fetch(tokens.fake + '/fake/wake/' + liveId, { method: 'POST' })
        return r.text()
    }
    const web = await tokens.webToken()
    const body = {
        destination: 'Xbox',
        type: 'Power',
        command: 'WakeUp',
        sessionId: crypto.randomUUID(),
        sourceId: 'com.microsoft.smartglass',
        parameters: [{}],
        linkedXboxId: liveId,
    }
    const r = await fetch('https://xccs.xboxlive.com/commands', {
        method: 'POST',
        headers: {
            'Authorization': 'XBL3.0 x=' + web.uhs + ';' + web.token,
            'Content-Type': 'application/json',
            'x-xbl-contract-version': '4',
            'skillplatform': 'RemoteManagement',
        },
        body: JSON.stringify(body),
    })
    const text = await r.text()
    if(!r.ok) {throw new Error('xccs ' + r.status + ': ' + text.slice(0, 300))}
    return text
}

// ---- browser driver -----------------------------------------------------------

class Driver {
    page: any
    browser: any

    async launch(cfg: SaintConfig){
        if(cfg.browser === 'none') {return}
        // playwright-core drives the Edge already installed on Windows; nothing to download.
        const { chromium } = require('playwright-core')
        const opts: any = {
            headless: cfg.headless,
            args: [
                '--autoplay-policy=no-user-gesture-required',
                '--disable-background-timer-throttling',
                '--disable-renderer-backgrounding',
                '--disable-backgrounding-occluded-windows',
                '--app=http://127.0.0.1:' + cfg.port + '/saint.html',
                '--window-size=' + cfg.windowSize.width + ',' + cfg.windowSize.height,
            ],
        }
        if(process.env.SAINT_BROWSER_PATH) {opts.executablePath = process.env.SAINT_BROWSER_PATH}
        else if(cfg.browser !== 'chromium') {opts.channel = cfg.browser}
        const context = await chromium.launchPersistentContext(process.env.SAINT_PROFILE || path.join(ROOT, '.browser-profile'), { ...opts, viewport: null })
        this.browser = context
        this.page = context.pages()[0] || await context.newPage()
        if(!this.page.url().includes('/saint.html')){
            await this.page.goto('http://127.0.0.1:' + cfg.port + '/saint.html')
        }
        this.page.on('console', (m: any) => {
            const t = m.text()
            if(process.env.SAINT_DEBUG || t.startsWith('[Saint]') || t.startsWith('[ICE]')) {log('page', t.slice(0, 300))}
        })
        context.on('close', () => { log('browser closed'); this.page = undefined })
        log('player window open (' + (cfg.browser) + ')')
    }

    ready(){
        if(!this.page) {throw new Error('player window is not open')}
        return this.page
    }

    call(method: string, ...args: any[]){
        return this.ready().evaluate(([m, a]: [string, any[]]) => (window as any).saint[m](...a), [method, args])
    }

    async frame(){
        const video = this.ready().locator('#streamHolder video').first()
        return video.screenshot({ type: 'jpeg', quality: 80 })
    }
}

// ---- server -------------------------------------------------------------------

async function serve(){
    const cfg = loadConfig()
    const tokens = new Tokens()
    if(!tokens.hasLogin()){
        console.log('No Xbox sign-in yet. Run:  node dist/bin/saint.js auth')
        process.exit(2)
    }
    const driver = new Driver()
    const app = express()
    app.disable('x-powered-by')
    app.use(express.json())
    app.use(express.static(path.join(ROOT, 'www')))
    app.use('/dist', express.static(path.join(ROOT, 'dist')))

    const wrap = (fn: (req: any, res: any) => Promise<any>) => (req: any, res: any) => {
        fn(req, res).then((out) => {
            if(out !== undefined && !res.headersSent) {res.json(out)}
        }).catch((e) => {
            const msg = e && e.message ? e.message : (typeof e === 'object' ? JSON.stringify(e) : String(e))
            if(!res.headersSent) {res.status(500).json({ error: msg })}
        })
    }

    app.get('/api/config', (req, res) => {
        res.json({
            consoleName: cfg.consoleName, consoleId: cfg.consoleId, lanAddress: cfg.lanAddress, lanPorts: cfg.lanPorts,
            publicFallback: cfg.publicFallback, autoConnect: cfg.autoConnect, autoReconnect: cfg.autoReconnect, maxAttempts: cfg.maxAttempts,
        })
    })
    app.get('/api/msal', wrap(async (req, res) => { res.type('text').send(await tokens.msalUserToken()) }))
    app.post('/api/power/:id', wrap(async (req) => ({ ok: true, result: await wakeConsole(tokens, req.params.id) })))

    // Proxy the xHome API (the page can't call it directly because of CORS).
    app.get(['/v6/{*any}', '/v5/{*any}'], wrap(async (req) => (await tokens.homeClient()).get(req.path)))
    app.post('/v5/{*any}', wrap(async (req) => (await tokens.homeClient()).post(req.path, JSON.stringify(req.body || {}))))
    app.delete('/v5/{*any}', wrap(async (req) => (await tokens.homeClient()).delete(req.path)))

    app.get('/saint/status', wrap(async () => driver.call('status')))
    app.get('/saint/stats', wrap(async () => driver.call('stats')))
    app.post('/saint/connect', wrap(async () => driver.call('connect', {})))
    app.post('/saint/disconnect', wrap(async () => driver.call('disconnect')))
    app.post('/saint/press', wrap(async (req) => driver.call('press', req.body.button, req.body.ms || 80)))
    app.post('/saint/set', wrap(async (req) => driver.call('setInput', req.body.name, Number(req.body.value))))
    app.post('/saint/stick', wrap(async (req) => driver.call('stick', req.body.side || 'left', req.body.x, req.body.y)))
    app.post('/saint/release', wrap(async () => driver.call('releaseAll')))
    app.get('/saint/frame', wrap(async (req, res) => { res.type('jpeg').send(await driver.frame()) }))
    app.get('/saint/grab', wrap(async (req, res) => {
        const g: any = await driver.call('grab', Number(req.query.w) || 960, Number(req.query.q) || 0.8)
        if(!g) { res.status(503).json({ error: 'no video yet' }); return }
        res.set({ 'X-Frame-Time': String(g.t), 'X-Video-Time': String(g.videoTime), 'X-Source-Size': g.sourceWidth + 'x' + g.sourceHeight, 'Cache-Control': 'no-store' })
        res.type('jpeg').send(Buffer.from(g.jpeg, 'base64'))
    }))
    app.get('/saint/audio', wrap(async (req) => driver.call('audio', Number(req.query.since) || 0)))

    await tokens.homeClient()
    await new Promise<void>((resolve) => {
        const server = app.listen(cfg.port, '127.0.0.1', () => resolve())
        server.on('error', (e: any) => {
            // e.g. an older Saint Link still running: say so instead of hanging
            console.error('[saint-link] cannot listen on 127.0.0.1:' + cfg.port + ': ' + (e.code || e.message))
            process.exit(1)
        })
    })
    log('listening on http://127.0.0.1:' + cfg.port)
    // Playwright catches SIGTERM/SIGINT to close the browser but does not exit, which left
    // Saint Link holding its port after a plain kill. Close the browser and leave for real.
    let stopping = false
    const shutdown = (sig: string) => {
        if(stopping) {return}
        stopping = true
        log('stopping on ' + sig)
        const done = () => process.exit(0)
        setTimeout(done, 3000).unref()
        Promise.resolve(driver.browser && driver.browser.close()).catch(() => undefined).then(done)
    }
    process.on('SIGTERM', () => shutdown('SIGTERM'))
    process.on('SIGINT', () => shutdown('SIGINT'))
    await driver.launch(cfg)
}

async function main(){
    const cmd = process.argv[2] || 'serve'
    if(cmd === 'auth'){
        const t = new Tokens()
        if(t.hasLogin() && !process.argv.includes('--force')){
            console.log('Already signed in. Use "auth --force" to sign in again.')
            return
        }
        await t.deviceCodeLogin()
        await t.homeClient()
        const list: any = await t.home!.getConsoles()
        console.log('Consoles on this account:')
        for(const c of (list.results || [])) {console.log(' -', c.deviceName, c.consoleType, c.powerState, c.serverId)}
        return
    }
    if(cmd === 'status'){
        const cfg = loadConfig()
        try {
            const r = await fetch('http://127.0.0.1:' + cfg.port + '/saint/status')
            const s: any = await r.json()
            console.log(JSON.stringify(s, null, 2))
            process.exit(s.state === 'streaming' ? 0 : 1)
        } catch(e){
            console.log('Saint Link is not running.')
            process.exit(3)
        }
    }
    await serve()
}

main().catch((e) => { console.error(e); process.exit(1) })
