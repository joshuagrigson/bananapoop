// Saint Sense, browser side: the two raw feeds the perception agents need.
//
//  - grab(width, quality): the current video frame, scaled down in the page
//    with a canvas. Far cheaper than a Playwright screenshot (no compositor
//    round trip), so the agents can run at 10-20 frames a second.
//  - audio(since): a rolling log of the game audio's loudness and a log-spaced
//    spectrum, sampled every 50 ms by an AnalyserNode. Nothing is routed to the
//    speakers from here; playback stays on the player's own <audio> element.

export const AUDIO_BANDS = 32
const AUDIO_PERIOD_MS = 50
const AUDIO_KEEP = 200            // 10 s of history

export interface AudioFrame {
    seq: number
    t: number                     // ms since epoch
    rms: number                   // 0..1 time-domain RMS
    peak: number                  // 0..1 time-domain peak
    bands: number[]               // AUDIO_BANDS values in dBFS, log-spaced 60 Hz..12 kHz
}

export class Senses {
    private _canvas: HTMLCanvasElement | undefined
    private _ctx: CanvasRenderingContext2D | null = null
    private _audioCtx: AudioContext | undefined
    private _analyser: AnalyserNode | undefined
    private _source: MediaStreamAudioSourceNode | undefined
    private _stream: MediaStream | undefined
    private _timer: any
    private _seq = 0
    private _frames: AudioFrame[] = []
    private _edges: number[] = []
    grabs = 0

    constructor(private getVideo: () => HTMLVideoElement | undefined, private getAudio: () => HTMLAudioElement | undefined){}

    // Returns base64 JPEG (no data: prefix) plus the source size, or null when no video is playing yet.
    grab(width = 960, quality = 0.8){
        const v = this.getVideo()
        if(!v || !v.videoWidth || v.readyState < 2) {return null}
        const w = Math.max(64, Math.min(v.videoWidth, Math.round(width) || v.videoWidth))
        const h = Math.round(v.videoHeight * w / v.videoWidth)
        if(!this._canvas){
            this._canvas = document.createElement('canvas')
            this._ctx = this._canvas.getContext('2d', { willReadFrequently: false })
        }
        const c = this._canvas
        if(c.width !== w || c.height !== h){ c.width = w; c.height = h }
        this._ctx!.drawImage(v, 0, 0, w, h)
        const url = c.toDataURL('image/jpeg', Math.max(0.3, Math.min(0.95, quality)))
        this.grabs++
        return { jpeg: url.slice(url.indexOf(',') + 1), width: w, height: h, sourceWidth: v.videoWidth, sourceHeight: v.videoHeight, t: Date.now(), videoTime: v.currentTime }
    }

    // Starts (or re-attaches) the meter on the current audio stream. Cheap to call often.
    private ensureAudio(){
        const el = this.getAudio()
        const stream = el && (el.srcObject as MediaStream | null)
        if(!stream || stream.getAudioTracks().length === 0) {return false}
        if(stream === this._stream && this._analyser) {return true}
        try {
            if(!this._audioCtx) {this._audioCtx = new AudioContext()}
            if(this._audioCtx.state === 'suspended') {this._audioCtx.resume().catch(() => { /* autoplay policy; retried next call */ })}
            if(this._source) {this._source.disconnect()}
            this._analyser = this._audioCtx.createAnalyser()
            this._analyser.fftSize = 2048
            this._analyser.smoothingTimeConstant = 0
            this._source = this._audioCtx.createMediaStreamSource(stream)
            this._source.connect(this._analyser)
            this._stream = stream
            this._edges = []
            const nyq = this._audioCtx.sampleRate / 2
            const bins = this._analyser.frequencyBinCount
            for(let i = 0; i <= AUDIO_BANDS; i++){
                const f = 60 * Math.pow(12000 / 60, i / AUDIO_BANDS)
                this._edges.push(Math.min(bins - 1, Math.max(1, Math.round(f / nyq * bins))))
            }
            if(!this._timer) {this._timer = setInterval(() => this.sample(), AUDIO_PERIOD_MS)}
            return true
        } catch(e){
            console.warn('[Saint] audio meter unavailable:', e)
            return false
        }
    }

    private sample(){
        const a = this._analyser
        if(!a) {return}
        const time = new Float32Array(a.fftSize)
        a.getFloatTimeDomainData(time)
        let sum = 0, peak = 0
        for(let i = 0; i < time.length; i++){ const s = time[i]; sum += s * s; const m = s < 0 ? -s : s; if(m > peak) {peak = m} }
        const freq = new Float32Array(a.frequencyBinCount)
        a.getFloatFrequencyData(freq)
        const bands: number[] = []
        for(let b = 0; b < AUDIO_BANDS; b++){
            const lo = this._edges[b], hi = Math.max(this._edges[b + 1], lo + 1)
            let e = 0
            for(let i = lo; i < hi; i++){ e += Math.pow(10, freq[i] / 10) }
            bands.push(Math.round(10 * Math.log10(e / (hi - lo) + 1e-12) * 10) / 10)
        }
        this._frames.push({ seq: ++this._seq, t: Date.now(), rms: Math.sqrt(sum / time.length), peak, bands })
        if(this._frames.length > AUDIO_KEEP) {this._frames.shift()}
    }

    // Frames newer than `since` (a seq number). The agent keeps the last seq it saw.
    audio(since = 0){
        const live = this.ensureAudio()
        return { live, periodMs: AUDIO_PERIOD_MS, bands: AUDIO_BANDS, sampleRate: this._audioCtx ? this._audioCtx.sampleRate : 0, frames: this._frames.filter(f => f.seq > since) }
    }
}
